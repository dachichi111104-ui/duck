"""
Sync Service for Offline-First Data Synchronization.

Runs on a background QThread to push local SQLite PENDING mutations to the
FastAPI web backend and pull remote Postgres updates seamlessly.

Backoff Strategy:
Exponential delay on network error (30s, 60s, 120s..., max 10 minutes).

Conflict Resolution:
Last Write Wins with CONFLICT flag fallback and UI choice dialog.
"""
from __future__ import annotations

import logging
import secrets
import threading
import datetime as dt
from contextlib import contextmanager

from PyQt6.QtCore import QThread, pyqtSignal

from app.config.settings import SYNC_ENABLED, SYNC_INTERVAL_SECONDS
from app.database.connection import session_scope
from app.database.models import (
    User, Role, Barn, Camera, Flock, FlockEvent, ProductionRecord, InventoryCategory,
    InventoryItem, InventoryTransaction, Disease, VeterinaryRecord,
    Vaccination, AIAnalysisSession, AIDetectionResult, AIAlert, Notification, SyncDeletion
)
from app.repositories.base_repository import BaseRepository
from app.services.auth_service import DEMO_SEED_PASSWORDS, DEMO_WEB_PASSWORD
from app.sync.api_client import APIClient, AuthRequiredError
from app.sync.schema_mapper import serialize_model, ENDPOINT_MAP, apply_remote_to_local

logger = logging.getLogger("wdf.sync.service")

# Skip User model from auto-sync (managed via Auth API)
SYNC_MODELS = [
    Barn, Camera, Flock, FlockEvent, ProductionRecord,
    InventoryCategory, InventoryItem, InventoryTransaction,
    Disease, VeterinaryRecord, Vaccination,
    AIAnalysisSession, AIDetectionResult, AIAlert, Notification
]

MAX_BACKOFF_SECONDS = 600


def _is_duplicate_error(resp) -> bool:
    """Server từ chối tạo mới vì bản ghi đã có sẵn (không tính lỗi "không tồn tại")."""
    try:
        body = resp.json()
        detail = str(body.get("detail", "")) if isinstance(body, dict) else resp.text
    except ValueError:
        detail = resp.text
    detail = detail.lower()
    if any(k in detail for k in ("không tồn tại", "khong ton tai", "chưa tồn tại", "not exist")):
        return False
    return any(k in detail for k in ("tồn tại", "ton tai", "exists", "already", "duplicate"))


@contextmanager
def sync_session():
    """Phiên DB của bộ đồng bộ: thay đổi áp từ server không bị đánh dấu PENDING trở lại."""
    with session_scope() as session:
        session.info["sync_apply"] = True
        yield session
        session.flush()


class SyncWorker(QThread):
    # Signals: state (str), message (str), pending_count (int), conflict_count (int)
    sync_status_changed = pyqtSignal(str, str, int, int)
    conflict_occurred = pyqtSignal(str, int)  # entity_name, local_id
    auth_failed = pyqtSignal()

    def __init__(self, interval: int = SYNC_INTERVAL_SECONDS, parent=None):
        super().__init__(parent)
        self.interval = interval
        self.enabled = SYNC_ENABLED
        self.api_client = APIClient()
        self._running = True
        self._backoff_delay = interval
        self._failures = 0
        self.current_state = "IDLE"
        self._last_pull_time: dict[str, str] = {}
        self._wake = threading.Event()

    def stop(self):
        self._running = False
        self._wake.set()

    def wake(self):
        """Bỏ qua thời gian chờ còn lại và đồng bộ ngay."""
        self._failures = 0
        self._backoff_delay = self.interval
        self._wake.set()

    def retry_delay(self, failures: int) -> int:
        """Thời gian chờ sau ``failures`` lần lỗi mạng liên tiếp: 30, 60, 120... tối đa 10 phút."""
        if failures <= 1:
            return self.interval
        return min(self.interval * 2 ** min(failures - 1, 10), max(MAX_BACKOFF_SECONDS, self.interval))

    def run(self):
        logger.info("SyncWorker started (interval=%ss, enabled=%s)", self.interval, self.enabled)

        # Startup health check log
        health = self.api_client.check_health()
        if not health["online"]:
            self.current_state = "OFFLINE"
            self.sync_status_changed.emit("OFFLINE", "Mất kết nối API", 0, 0)

        while self._running:
            if not self.enabled:
                self.msleep(5000)
                continue

            try:
                self._record_cycle(self.perform_sync_cycle())
            except AuthRequiredError:
                logger.warning("Sync paused: Authentication required.")
                self.current_state = "AUTH_ERROR"
                self.sync_status_changed.emit("AUTH_ERROR", "Cần đăng nhập lại", 0, 0)
                self.auth_failed.emit()
                self.msleep(10000)
            except Exception as e:
                self._record_cycle(False)
                logger.warning("Sync iteration error: %s. Applying backoff %ss", e, self._backoff_delay)
                self.current_state = "OFFLINE"
                pending, conflicts = self.count_pending_and_conflicts()
                self.sync_status_changed.emit("OFFLINE", str(e), pending, conflicts)

            # Chờ tới chu kỳ kế tiếp; wake()/stop() đánh thức ngay
            if self._running:
                self._wake.wait(self._backoff_delay)
                self._wake.clear()

    def _record_cycle(self, reached_server: bool) -> None:
        self._failures = 0 if reached_server else self._failures + 1
        self._backoff_delay = self.retry_delay(self._failures)

    def count_pending_and_conflicts(self) -> tuple[int, int]:
        total_pending = 0
        total_conflicts = 0
        with session_scope() as session:
            for model_cls in SYNC_MODELS:
                if model_cls in (User, Notification):
                    continue
                repo = BaseRepository()
                repo.model = model_cls
                total_pending += len(repo.get_pending(session))
                total_conflicts += len(repo.get_conflicts(session))
        return total_pending, total_conflicts

    def _ensure_authenticated(self, force_login: bool = False) -> bool:
        if force_login or not self.api_client.token_manager.get_access_token():
            u, p = self.api_client.token_manager.get_credentials()
            if u and p:
                try:
                    self.api_client.login(u, p)
                    logger.info("Auto-authenticated sync session for user=%s", u)
                    return True
                except Exception as ex:
                    # Tài khoản demo (đúng mật khẩu seed) dùng mật khẩu riêng trên server web
                    if p == DEMO_SEED_PASSWORDS.get(u.lower()):
                        try:
                            self.api_client.login(u, DEMO_WEB_PASSWORD)
                            self.api_client.token_manager.save_credentials(u, DEMO_WEB_PASSWORD)
                            logger.info("Auto-authenticated sync session with fallback web credentials for user=%s", u)
                            return True
                        except Exception:
                            pass
                    logger.warning("Auto-authentication attempt failed for user=%s: %s", u, ex)
            return False
        return True

    def perform_sync_cycle(self) -> bool:
        """Chạy một chu kỳ đẩy/kéo. Trả về False khi không liên lạc được server."""
        health = self.api_client.check_health()
        if not health["online"]:
            pending, conflicts = self.count_pending_and_conflicts()
            self.sync_status_changed.emit("OFFLINE", "Mất kết nối API", pending, conflicts)
            return False

        if not self._ensure_authenticated():
            pending, conflicts = self.count_pending_and_conflicts()
            self.sync_status_changed.emit("AUTH_ERROR", "Cần đăng nhập lại", pending, conflicts)
            raise AuthRequiredError("Phiên làm việc đã hết hạn. Vui lòng đăng nhập lại.")

        pending, conflicts = self.count_pending_and_conflicts()
        if pending > 0 or conflicts > 0:
            self.sync_status_changed.emit("SYNCING", "Đang đồng bộ...", pending, conflicts)

        try:
            # 1. PUSH local PENDING changes to remote API
            self.push_pending_records()
            # 2. PULL remote updates to local SQLite
            self.pull_remote_updates()
        except AuthRequiredError:
            # Attempt auto-login retry once with saved credentials
            logger.info("Token expired or rejected during sync. Attempting re-authentication with saved credentials...")
            if self._ensure_authenticated(force_login=True):
                self.push_pending_records()
                self.pull_remote_updates()
            else:
                raise

        # 3. Final state check
        pending_after, conflicts_after = self.count_pending_and_conflicts()
        if conflicts_after > 0:
            self.sync_status_changed.emit("CONFLICT", f"Có {conflicts_after} xung đột", pending_after, conflicts_after)
        elif pending_after > 0:
            self.sync_status_changed.emit("SYNCING", f"{pending_after} thay đổi chờ đồng bộ", pending_after, 0)
        else:
            self.sync_status_changed.emit("SYNCED", "Đã đồng bộ với server", 0, 0)
        return True

    def _call_endpoint_candidates(self, method: str, candidates: list[str], payload: dict | None = None,
                                  remote_id: int | None = None, params: dict | None = None):
        """Try candidate endpoint paths until non-404 response is received."""
        last_resp = None
        for cand in candidates:
            cand_path = cand.rstrip("/")
            if payload:
                try:
                    cand_path = cand_path.format(**payload)
                except KeyError:
                    pass

            if remote_id is not None:
                url_path = f"{cand_path}/{remote_id}"
            else:
                url_path = cand_path

            try:
                if method == "POST":
                    resp = self.api_client.request("POST", url_path, json=payload, params=params, timeout=30)
                elif method == "PUT":
                    resp = self.api_client.request("PUT", url_path, json=payload, params=params, timeout=30)
                elif method == "GET":
                    resp = self.api_client.request("GET", url_path, params=params, timeout=30)
                else:
                    resp = self.api_client.request(method, url_path, params=params, timeout=30)

                last_resp = resp
                if resp is not None and resp.status_code != 404:
                    return resp, cand_path
            except AuthRequiredError:
                raise
            except Exception as ex:
                logger.warning("HTTP request exception on %s %s: %s", method, url_path, ex)
        return last_resp, candidates[0] if candidates else ""

    def push_deletions(self):
        """Đẩy lệnh xóa cho các bản ghi đã bị xóa ở máy trạm."""
        model_by_table = {m.__tablename__: m for m in SYNC_MODELS}
        with sync_session() as session:
            waiting = [
                (d.id, d.table_name, d.remote_id)
                for d in session.query(SyncDeletion).filter(SyncDeletion.pushed.is_(False)).all()
            ]
        for deletion_id, table_name, remote_id in waiting:
            candidates = ENDPOINT_MAP.get(model_by_table.get(table_name))
            if not candidates:
                continue
            try:
                resp = self.api_client.request("DELETE", f"{candidates[0]}/{remote_id}", timeout=30)
            except AuthRequiredError:
                raise
            except Exception as exc:
                logger.warning("Error pushing deletion %s remote_id=%s: %s", table_name, remote_id, exc)
                continue
            if resp is not None and resp.status_code in (200, 202, 204, 404):
                with sync_session() as session:
                    record = session.get(SyncDeletion, deletion_id)
                    if record:
                        record.pushed = True
                logger.info("Pushed DELETE %s remote_id=%s", table_name, remote_id)

    def push_pending_records(self):
        self.push_deletions()
        for model_cls in SYNC_MODELS:
            if model_cls in (User, Notification):
                continue
            candidates = ENDPOINT_MAP.get(model_cls, [])
            if isinstance(candidates, str):
                candidates = [candidates]
            if not candidates:
                continue

            # Read pending items and serialize them inside a quick session
            pending_items = []
            sessions_map: dict[int, list[dict]] = {}
            target_sess_map: dict[int, int] = {}

            with sync_session() as session:
                repo = BaseRepository()
                repo.model = model_cls
                pending_records = repo.get_pending(session)
                if not pending_records:
                    continue

                if model_cls == AIDetectionResult:
                    for record in pending_records:
                        parent = session.get(AIAnalysisSession, record.session_id)
                        if parent is None or parent.remote_id is None:
                            continue  # phiên cha chưa lên server: chờ, tránh gắn nhầm phiên khác
                        payload = serialize_model(record, session=session)
                        payload["_local_id"] = record.id
                        sessions_map.setdefault(record.session_id, []).append(payload)
                        target_sess_map[record.session_id] = parent.remote_id
                else:
                    for record in pending_records:
                        payload = serialize_model(record, session=session)
                        pending_items.append((record.id, record.remote_id, payload))

            # Database session is CLOSED! Perform network requests safely.
            if model_cls == AIDetectionResult:
                for sess_id, rec_payloads in sessions_map.items():
                    target_sess_id = target_sess_map.get(sess_id, sess_id)
                    local_ids = [p.pop("_local_id") for p in rec_payloads]
                    for p in rec_payloads:
                        p["session_id"] = target_sess_id
                    try:
                        resp = self.api_client.request("POST", f"ai/sessions/{target_sess_id}/detections", json=rec_payloads, timeout=30)
                        if resp is not None and resp.status_code in (200, 201):
                            with sync_session() as session:
                                r_repo = BaseRepository()
                                r_repo.model = AIDetectionResult
                                for lid in local_ids:
                                    rec = session.get(AIDetectionResult, lid)
                                    if rec:
                                        r_repo.mark_synced(session, rec)
                            logger.info("Pushed %s AIDetectionResults batch for session_id=%s", len(local_ids), target_sess_id)
                        elif resp is not None:
                            logger.warning("Server rejected AIDetectionResult batch session=%s (HTTP %s), kept PENDING",
                                           sess_id, resp.status_code)
                    except AuthRequiredError:
                        raise
                    except Exception as e:
                        logger.warning("Error pushing AIDetectionResult batch session=%s: %s", sess_id, e)
                continue

            if model_cls == AIAlert:
                for lid, rem_id, payload in pending_items:
                    try:
                        if rem_id is None:
                            with sync_session() as session:
                                r_repo = BaseRepository()
                                r_repo.model = AIAlert
                                rec = session.get(AIAlert, lid)
                                if rec:
                                    r_repo.mark_synced(session, rec)
                        else:
                            resp = self.api_client.request("PUT", f"ai/alerts/{rem_id}/status", json=payload, timeout=30)
                            if resp is not None and resp.status_code in (200, 204):
                                with sync_session() as session:
                                    r_repo = BaseRepository()
                                    r_repo.model = AIAlert
                                    rec = session.get(AIAlert, lid)
                                    if rec:
                                        r_repo.mark_synced(session, rec)
                    except AuthRequiredError:
                        raise
                    except Exception as e:
                        logger.warning("Error syncing AIAlert local_id=%s: %s", lid, e)
                continue

            for lid, rem_id, payload in pending_items:
                try:
                    if rem_id is None:
                        self._push_new(model_cls, lid, candidates, payload)
                    else:
                        self._push_update(model_cls, lid, rem_id, candidates, payload)
                except AuthRequiredError:
                    raise
                except Exception as e:
                    logger.warning("Error pushing record %s id=%s: %s", model_cls.__name__, lid, e)

    def _set_sync_state(self, model_cls, local_id: int, conflict: bool = False,
                        remote_id: int | None = None) -> None:
        with sync_session() as session:
            repo = BaseRepository()
            repo.model = model_cls
            record = session.get(model_cls, local_id)
            if record is None:
                return
            if conflict:
                repo.mark_conflict(session, record)
            else:
                repo.mark_synced(session, record, remote_id=remote_id)
        if conflict:
            self.conflict_occurred.emit(model_cls.__name__, local_id)

    def _push_new(self, model_cls, local_id: int, candidates: list[str], payload: dict) -> None:
        resp, _ = self._call_endpoint_candidates("POST", candidates, payload=payload)
        if resp is None:
            return  # lỗi mạng: giữ PENDING, chu kỳ sau đẩy lại
        name = model_cls.__name__
        if resp.status_code in (200, 201):
            body = resp.json()
            remote_id = body.get("id") or body.get("remote_id")
            self._set_sync_state(model_cls, local_id, remote_id=remote_id)
            logger.info("Pushed NEW %s (local_id=%s -> remote_id=%s)", name, local_id, remote_id)
        elif resp.status_code in (400, 409, 422) and _is_duplicate_error(resp):
            self._set_sync_state(model_cls, local_id)
            logger.info("Record %s local_id=%s already exists on server, marked SYNCED", name, local_id)
        elif resp.status_code == 409:
            self._set_sync_state(model_cls, local_id, conflict=True)
        else:
            # Không đánh dấu SYNCED khi server từ chối, nếu không dữ liệu sẽ mất lặng lẽ
            logger.warning("Server rejected new %s local_id=%s (HTTP %s), kept PENDING: %s",
                           name, local_id, resp.status_code, resp.text[:200])

    def _push_update(self, model_cls, local_id: int, remote_id: int,
                     candidates: list[str], payload: dict) -> None:
        resp, _ = self._call_endpoint_candidates("PUT", candidates, payload=payload, remote_id=remote_id)
        if resp is None:
            return
        if resp.status_code in (200, 204):
            self._set_sync_state(model_cls, local_id)
            logger.info("Pushed UPDATE %s (remote_id=%s)", model_cls.__name__, remote_id)
        elif resp.status_code == 409:
            self._set_sync_state(model_cls, local_id, conflict=True)
        else:
            logger.warning("Server rejected update %s remote_id=%s (HTTP %s), kept PENDING: %s",
                           model_cls.__name__, remote_id, resp.status_code, resp.text[:200])

    def pull_remote_updates(self):
        for model_cls in SYNC_MODELS:
            candidates = ENDPOINT_MAP.get(model_cls, [])
            if isinstance(candidates, str):
                candidates = [candidates]
            if not candidates:
                continue

            model_name = model_cls.__name__
            params = {}
            last_time = self._last_pull_time.get(model_name)
            if last_time:
                params["updated_since"] = last_time

            pull_start_time = dt.datetime.utcnow().isoformat()

            try:
                # Network request happens OUTSIDE any database session!
                resp, _ = self._call_endpoint_candidates("GET", candidates, params=params)
                if not resp or resp.status_code != 200:
                    continue

                remote_items = resp.json()
                if isinstance(remote_items, dict):
                    if "data" in remote_items and isinstance(remote_items["data"], list):
                        remote_items = remote_items["data"]
                    elif "items" in remote_items and isinstance(remote_items["items"], list):
                        remote_items = remote_items["items"]
                    elif "results" in remote_items and isinstance(remote_items["results"], list):
                        remote_items = remote_items["results"]
                if not isinstance(remote_items, list):
                    continue

                # Quick session to apply items into SQLite
                with sync_session() as session:
                    repo = BaseRepository()
                    repo.model = model_cls
                    deleted_ids = {
                        d.remote_id for d in session.query(SyncDeletion)
                        .filter(SyncDeletion.table_name == model_cls.__tablename__).all()
                    }
                    for item in remote_items:
                        r_id = item.get("id")
                        if not r_id or r_id in deleted_ids:
                            continue
                        try:
                            local_record = repo.get_by_remote_id(session, r_id)
                            if local_record is None:
                                code_val = item.get("code") or item.get("flock_code")
                                if not code_val:
                                    if model_cls == Camera:
                                        code_val = f"CAM-{r_id:02d}"
                                    elif model_cls == Barn:
                                        code_val = f"C-{r_id:03d}"
                                    elif model_cls == InventoryItem:
                                        code_val = f"VT-{r_id:03d}"

                                name_val = item.get("name")
                                if code_val and hasattr(model_cls, "code"):
                                    local_record = session.query(model_cls).filter(model_cls.code == code_val).first()
                                elif code_val and hasattr(model_cls, "flock_code"):
                                    local_record = session.query(model_cls).filter(model_cls.flock_code == code_val).first()

                                if local_record is None and name_val and hasattr(model_cls, "name"):
                                    local_record = session.query(model_cls).filter(model_cls.name == name_val).first()

                            if local_record is None:
                                new_instance = model_cls()
                                apply_remote_to_local(new_instance, item, session=session)
                                new_instance.sync_status = "SYNCED"
                                new_instance.remote_id = r_id
                                session.add(new_instance)
                                session.flush()
                                logger.info("Pulled NEW %s remote_id=%s", model_name, r_id)
                            elif local_record.sync_status in ("PENDING", "CONFLICT"):
                                # Còn sửa đổi chưa đẩy được: không để dữ liệu server ghi đè
                                local_record.remote_id = r_id
                            else:
                                local_record.remote_id = r_id
                                apply_remote_to_local(local_record, item, session=session)
                                local_record.sync_status = "SYNCED"
                                session.flush()
                        except Exception as item_err:
                            err_msg = str(item_err).encode("ascii", "replace").decode("ascii")
                            logger.warning("Error pulling item %s r_id=%s: %s", model_name, r_id, err_msg)

                self._last_pull_time[model_name] = pull_start_time

            except AuthRequiredError:
                raise
            except Exception as e:
                err_msg = str(e).encode("ascii", "replace").decode("ascii")
                logger.warning("Error pulling updates for %s: %s", model_name, err_msg)

        try:
            from app.services.barn_service import recount_barns
            with sync_session() as session:
                recount_barns(session)
        except Exception as e:
            logger.warning("Could not recount barns after pull: %s", e)

        # Sync user accounts (e.g. veterinarians) from backend if available
        try:
            resp = self.api_client.request("GET", "users", timeout=10)
            if resp and resp.status_code == 200:
                remote_users = resp.json()
                if isinstance(remote_users, list):
                    with sync_session() as session:
                        role_cache = {r.name: r.id for r in session.query(Role).all()}
                        for u_data in remote_users:
                            u_name = u_data.get("username")
                            if not u_name:
                                continue
                            local_u = session.query(User).filter(User.username == u_name).first()
                            r_role = u_data.get("role")
                            r_role_id = role_cache.get(r_role)
                            if local_u:
                                if u_data.get("full_name"):
                                    local_u.full_name = u_data["full_name"]
                                if u_data.get("email"):
                                    local_u.email = u_data["email"]
                                if r_role_id:
                                    local_u.role_id = r_role_id
                            else:
                                from app.utils.security import hash_password
                                if not r_role_id:
                                    continue
                                new_u = User(
                                    username=u_name,
                                    full_name=u_data.get("full_name") or u_name,
                                    email=u_data.get("email"),
                                    # Mật khẩu ngẫu nhiên: chỉ đăng nhập được sau khi server xác thực
                                    password_hash=hash_password(secrets.token_urlsafe(24)),
                                    role_id=r_role_id,
                                    status="ACTIVE" if u_data.get("is_active", True) else "INACTIVE",
                                )
                                session.add(new_u)
        except Exception as e:
            logger.debug("Optional user sync skipped: %s", e)


class SyncService:
    """Manager class to interface SyncWorker QThread with PyQt Application."""
    _instance: SyncService | None = None
    _retired: list[SyncWorker] = []

    def __init__(self, parent=None):
        # Background worker thread must run unparented to avoid being destroyed with a window
        self.worker = SyncWorker(parent=None)

    def _is_worker_alive(self) -> bool:
        if not hasattr(self, "worker") or self.worker is None:
            return False
        try:
            self.worker.isRunning()
            return True
        except RuntimeError:
            return False

    @classmethod
    def get_instance(cls, parent=None) -> SyncService:
        if cls._instance is None or not cls._instance._is_worker_alive():
            cls._instance = SyncService(parent=None)
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        if cls._instance is not None:
            try:
                cls._instance.stop()
            except Exception:
                pass
            cls._instance = None

    def start(self):
        try:
            if not self._is_worker_alive():
                self.worker = SyncWorker(parent=None)
            if not self.worker.isRunning():
                self.worker.start()
        except Exception as e:
            logger.warning(f"Error starting sync worker: {e}")

    def stop(self):
        try:
            if self._is_worker_alive() and self.worker.isRunning():
                worker = self.worker
                worker.stop()
                if not worker.wait(3000):
                    # Đang chờ mạng: giữ tham chiếu tới khi chạy xong để Qt không hủy luồng đang chạy
                    SyncService._retired.append(worker)
        except Exception as e:
            logger.warning(f"Error stopping sync worker: {e}")

    def trigger_sync_now(self):
        try:
            if self._is_worker_alive() and self.worker.isRunning():
                self.worker.wake()
        except Exception:
            pass
