"""Kiểm thử hồi quy cho các lỗi đã sửa và các chức năng bổ sung."""
from __future__ import annotations

import datetime as dt
from unittest.mock import MagicMock

import cv2
import numpy as np
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from app.config.constants import AISessionStatus, FlockEventType, InventoryTransactionType
from app.database.connection import init_database, session_scope
from app.database.models import (
    AIAnalysisSession, AIDetectionResult, Barn, Flock, FlockEvent, InventoryCategory, InventoryItem,
    Notification, SyncDeletion, User, VeterinaryRecord,
)
from app.database.seed import seed_database
from app.services.alert_service import AlertService
from app.services.auth_service import AuthError, AuthService
from app.services.barn_service import BarnService
from app.services.flock_service import FlockService
from app.services.inventory_service import InventoryService
from app.services.user_management_service import UserManagementService
from app.services.veterinary_service import VeterinaryService
from app.sync.schema_mapper import apply_remote_to_local, serialize_model
from app.sync.sync_service import SyncWorker
from app.utils.security import hash_password
from app.utils.validators import ValidationError


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _barn(code: str, capacity: int = 100):
    return BarnService().create_barn("tester", code=code, name=code, location="", capacity=capacity)


def _flock(code: str, barn_id: int | None, count: int = 50):
    return FlockService().create_flock(
        "tester", flock_code=code, name=code, barn_id=barn_id, breed="",
        start_date=dt.date.today(), initial_count=count)


# --------------------------------------------------------------------------- Đăng nhập
def test_offline_wrong_password_raises_auth_error_not_crash():
    seed_database()
    with pytest.raises(AuthError):
        AuthService().login("admin", "sai-mat-khau")


def test_shared_web_password_is_not_a_backdoor():
    seed_database()
    for username in ("admin", "staff"):
        with pytest.raises(AuthError):
            AuthService().login(username, "password123")


def test_demo_account_with_legacy_web_hash_still_logs_in_offline():
    seed_database()
    with session_scope() as session:
        session.query(User).filter_by(username="admin").one().password_hash = hash_password("password123")
    assert AuthService().login("admin", "admin123").username == "admin"


def test_api_login_creates_missing_local_user(monkeypatch):
    seed_database()
    from app.sync.api_client import APIClient
    monkeypatch.setattr(APIClient, "login", lambda self, u, p: {"user": {"full_name": "Người Web"}})
    user = AuthService().login("web_only", "secret-123")
    assert (user.full_name, user.role_name) == ("Người Web", "STAFF")


def test_change_password_requires_current_password():
    seed_database()
    user = AuthService().login("staff", "staff123")
    service = UserManagementService()
    with pytest.raises(ValidationError):
        service.change_password(user.id, "sai", "matkhaumoi")
    service.change_password(user.id, "staff123", "matkhaumoi")
    assert AuthService().login("staff", "matkhaumoi").id == user.id


# --------------------------------------------------------------------------- Nghiệp vụ
def test_inventory_adjustment_can_decrease_stock():
    with session_scope() as session:
        category = InventoryCategory(name="Kiểm kê")
        session.add(category)
        session.flush()
        category_id = category.id
    service = InventoryService()
    item = service.create_item("tester", category_id, "ADJ-1", "Cám", "kg", 1, 1)
    service.record_transaction("tester", item.id, InventoryTransactionType.IMPORT, 20, dt.date.today())
    service.record_transaction("tester", item.id, InventoryTransactionType.ADJUSTMENT, -5, dt.date.today())
    assert next(i for i in service.list_items() if i.id == item.id).quantity == 15
    with pytest.raises(ValidationError):
        service.record_transaction("tester", item.id, InventoryTransactionType.ADJUSTMENT, -100, dt.date.today())


def test_transfer_moves_flock_and_respects_capacity():
    source, small, target = _barn("S1"), _barn("S2", 10), _barn("S3")
    flock = _flock("TR-1", source.id, 40)
    service = FlockService()
    with pytest.raises(ValidationError):
        service.record_event("tester", flock.id, FlockEventType.TRANSFER, 1, dt.date.today(),
                             target_barn_id=small.id)
    service.record_event("tester", flock.id, FlockEventType.TRANSFER, 1, dt.date.today(),
                         target_barn_id=target.id)
    barns = {b.id: b.current_count for b in BarnService().list_barns()}
    assert (barns[source.id], barns[target.id]) == (0, 40)


def test_completed_flock_releases_barn_space():
    barn = _barn("R1")
    flock = _flock("RL-1", barn.id, 60)
    FlockService().update_flock("tester", flock.id, status="COMPLETED")
    assert BarnService().get_barn(barn.id).current_count == 0


def test_new_vaccination_with_next_date_is_reminded_until_superseded():
    flock = _flock("VAC-1", None)
    service = VeterinaryService()
    today = dt.date.today()
    service.schedule_vaccination("tester", flock.id, "Dịch tả", today - dt.timedelta(days=40),
                                 next_date=today - dt.timedelta(days=1))
    assert len(service.get_upcoming_vaccinations()) == 1
    assert AlertService().run_full_scan() == 1
    service.schedule_vaccination("tester", flock.id, "Dịch tả", today, next_date=today + dt.timedelta(days=60))
    assert service.get_upcoming_vaccinations() == []


def test_user_with_history_cannot_be_deleted():
    seed_database()
    with session_scope() as session:
        user_id = session.query(User).filter_by(username="staff").one().id
    flock = FlockService().list_flocks()[0]
    FlockService().record_event("staff", flock.id, FlockEventType.DEATH, 1, dt.date.today(), created_by=user_id)
    with pytest.raises(ValidationError):
        UserManagementService().delete_user("admin", user_id)


def test_table_rows_stay_aligned_when_sorting_enabled(qapp):
    from app.ui.components.table_helpers import build_table, set_row
    table = build_table(["Tên", "Giá trị"])
    table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
    for round_data in ([("b", 2), ("c", 3), ("a", 1)], [("z", 26), ("m", 13), ("a", 1)]):
        table.setRowCount(len(round_data))
        for row, values in enumerate(round_data):
            set_row(table, row, list(values))
        pairs = {table.item(r, 0).text(): table.item(r, 1).text() for r in range(table.rowCount())}
        assert pairs == {name: str(value) for name, value in round_data}
    assert table.isSortingEnabled()


# --------------------------------------------------------------------------- Đồng bộ
def _synced_barn(remote_id: int = 70) -> int:
    with session_scope() as session:
        barn = Barn(code="SY-1", name="Chuồng", capacity=10, remote_id=remote_id, sync_status="SYNCED")
        session.add(barn)
        session.flush()
        return barn.id


def test_editing_synced_record_marks_it_pending_and_delete_leaves_tombstone():
    barn_id = _synced_barn()
    BarnService().update_barn("tester", barn_id, name="Tên mới")
    assert BarnService().get_barn(barn_id).sync_status == "PENDING"
    BarnService().delete_barn("tester", barn_id)
    with session_scope() as session:
        assert [(d.table_name, d.remote_id) for d in session.query(SyncDeletion)] == [("barns", 70)]


def test_startup_migration_does_not_requeue_synced_rows():
    with session_scope() as session:
        ai = AIAnalysisSession(video_path="a.mp4", file_name="a.mp4", sync_status="SYNCED")
        session.add(ai)
        session.flush()
        session.add(AIDetectionResult(session_id=ai.id, sync_status="SYNCED"))
    init_database()
    with session_scope() as session:
        assert session.query(AIDetectionResult).one().sync_status == "SYNCED"


def _worker_returning(items_by_path: dict) -> SyncWorker:
    worker = SyncWorker(interval=10)

    def request(method, path, **_kwargs):
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = items_by_path.get(path, [])
        return response

    worker.api_client.request = request
    return worker


def test_pull_keeps_unsent_local_edits_and_does_not_resurrect_deleted_rows():
    barn_id = _synced_barn()
    BarnService().update_barn("tester", barn_id, name="Sửa khi offline")
    remote = [{"id": 70, "code": "SY-1", "name": "Tên cũ trên server", "capacity": 10}]
    _worker_returning({"barns": remote}).pull_remote_updates()
    assert BarnService().get_barn(barn_id).name == "Sửa khi offline"

    BarnService().delete_barn("tester", barn_id)
    _worker_returning({"barns": remote}).pull_remote_updates()
    assert BarnService().list_barns() == []


def test_pulled_changes_are_not_pushed_back():
    barn_id = _synced_barn()
    remote = [{"id": 70, "code": "SY-1", "name": "Tên từ web", "capacity": 20}]
    _worker_returning({"barns": remote}).pull_remote_updates()
    barn = BarnService().get_barn(barn_id)
    assert (barn.name, barn.sync_status) == ("Tên từ web", "SYNCED")


def test_remote_field_names_are_mapped_both_ways():
    flock = _flock("MAP-1", None)
    with session_scope() as session:
        event = session.query(FlockEvent).filter_by(flock_id=flock.id).one()
        assert serialize_model(event, session=session)["quantity_affected"] == 50
        apply_remote_to_local(event, {"id": 1, "quantity_affected": 7}, session=session)
        assert event.quantity == 7
        apply_remote_to_local(event, {"id": 1, "quantity_affected": 0}, session=session)
        assert event.quantity == 7  # server chưa có số liệu không được xóa số liệu thật

        item = InventoryItem()
        apply_remote_to_local(item, {"id": 3, "current_quantity": 12, "min_quantity": 4})
        assert (item.quantity, item.minimum_quantity) == (12, 4)


def test_pull_does_not_overwrite_local_video_path():
    session_row = AIAnalysisSession(video_path=r"C:\v\that.mp4", file_name="that.mp4")
    apply_remote_to_local(session_row, {"id": 9, "video_filename": "that.mp4", "duration_seconds": 3.5})
    assert (session_row.video_path, session_row.duration) == (r"C:\v\that.mp4", 3.5)


# --------------------------------------------------------------------------- AI & xuất tệp
def _video(path, frames: int = 20) -> str:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 120))
    for index in range(frames):
        writer.write(np.full((120, 160, 3), index * 10 % 255, dtype=np.uint8))
    writer.release()
    return str(path)


def test_real_ai_failure_is_reported_never_replaced_by_simulation(tmp_path, monkeypatch):
    import duckai_package.duck_detector as detector
    from app.ai.ai_service import RealAIService

    def boom(**_kwargs):
        raise RuntimeError("model hỏng")

    monkeypatch.setattr(detector, "analyze_video", boom)
    result = RealAIService().analyze_video(_video(tmp_path / "a.mp4"))
    assert result.status == AISessionStatus.FAILED
    assert result.detections == [] and result.alerts == []
    with pytest.raises(FileNotFoundError):
        RealAIService().analyze_video(str(tmp_path / "khong-co.mp4"))


def _analyse_with_alert(tmp_path, monkeypatch, flock_id):
    import duckai_package.duck_detector as detector
    from app.ai.video_processor import extract_metadata
    from app.services import ai_analysis_service

    raw = {
        "alerts": [{"track_id": 4, "individual_index": 1, "start_time_sec": 0.5, "end_time_sec": 1.5,
                    "duration_sec": 1.0, "start_frame": 5, "end_frame": 15, "confidence": 0.81}],
        "total_frames": 20, "duration_sec": 2.0, "max_ducks_in_frame": 6, "mean_confidence": 0.7,
    }
    monkeypatch.setattr(detector, "analyze_video", lambda **_kwargs: raw)
    path = _video(tmp_path / "clip.mp4")
    service = ai_analysis_service.AIAnalysisService()
    return service, service.run_analysis("tester", path, extract_metadata(path), flock_id=flock_id)


def test_ai_alert_creates_vet_draft_linked_to_flock(tmp_path, monkeypatch):
    seed_database()
    flock = FlockService().list_flocks()[0]
    service, saved = _analyse_with_alert(tmp_path, monkeypatch, flock.id)
    draft = service.find_vet_draft(saved.id)
    assert draft is not None and draft.source == "AI_ANALYSIS" and draft.flock_id == flock.id
    assert [s.id for s in service.list_sessions_for_flock(flock.id)] == [saved.id]
    with session_scope() as session:
        assert session.query(AIDetectionResult).one().confidence == pytest.approx(0.81)


def test_ai_settings_can_disable_draft_and_alert(tmp_path, monkeypatch):
    from app.services.settings_service import SettingsService
    seed_database()
    SettingsService().save("tester", ai_auto_alert=False, ai_auto_vet_draft=False)
    with session_scope() as session:
        before = session.query(VeterinaryRecord).count()
    flock = FlockService().list_flocks()[0]
    _analyse_with_alert(tmp_path, monkeypatch, flock.id)
    with session_scope() as session:
        assert session.query(VeterinaryRecord).count() == before
        assert session.query(Notification).filter_by(reference_type="ai_session").count() == 0


def test_pdf_diagnosis_and_density_report(tmp_path, monkeypatch):
    from app.services.pdf_report_service import PdfReportService
    from app.services.report_service import ReportFilter, ReportService
    seed_database()
    flock = FlockService().list_flocks()[0]
    _service, saved = _analyse_with_alert(tmp_path, monkeypatch, flock.id)

    pdf = PdfReportService(output_dir=tmp_path)
    path = pdf.export_ai_diagnosis("tester", saved.id)
    content = open(path, "rb").read()
    assert content.startswith(b"%PDF") and b"/Image" in content  # có ảnh bằng chứng
    table = pdf.export_table("tester", "Báo cáo thử", [{"Đàn": "VD-001", "Số lượng": 3}])
    assert open(table, "rb").read().startswith(b"%PDF")
    with pytest.raises(ValidationError):
        pdf.export_ai_diagnosis("tester", 99999)

    rows = ReportService().density_accuracy_report_data(ReportFilter())
    six = rows[0]
    assert (six["Số phiên phân tích"], six["Độ tin cậy TB (cá thể bất thường)"]) == (1, "81.0%")


def test_live_alert_requires_consecutive_frames_and_cooldown():
    from app.ai.stream_monitor import ConsecutiveAlertFilter
    alerts = ConsecutiveAlertFilter(min_consecutive=5, cooldown_sec=60)
    assert [alerts.update(True, now) for now in range(7)] == [False] * 4 + [True, False, False]
    assert alerts.update(False, 8) is False and not alerts.active
    assert [alerts.update(True, 100 + i) for i in range(5)][-1] is True


def test_live_alert_notification_keeps_evidence_name():
    AlertService().raise_live_alert("CAM-01", "x" * 600, "live_CAM-01.jpg")
    note = AlertService().list_notifications()[0]
    assert note.message.endswith("[ảnh: live_CAM-01.jpg]") and len(note.message) <= 500


# --------------------------------------------------------------------------- Bảo trì
def test_database_backup_is_a_readable_copy(tmp_path):
    import sqlite3
    from app.services.maintenance_service import backup_database
    seed_database()
    copy = backup_database("tester", target_dir=tmp_path / "backup")
    with sqlite3.connect(copy) as connection:
        assert connection.execute("select count(*) from users").fetchone()[0] >= 4


def test_audit_log_parsing(tmp_path):
    from app.services.maintenance_service import read_audit_log
    (tmp_path / "wild_duck_farm.log").write_text(
        "2026-11-29 10:00:00 | INFO     | wdf.audit | user=admin action=LOGIN detail=ok\n"
        "2026-11-29 10:00:01 | INFO     | wdf.sync | khác\n"
        "2026-11-29 10:00:02 | INFO     | wdf.audit | user=vet action=CREATE_VET_RECORD detail=flock=1\n",
        encoding="utf-8")
    entries = read_audit_log(log_dir=tmp_path)
    assert [e.user for e in entries] == ["vet", "admin"]
    assert entries[0].action_label == "Tạo bệnh án"
