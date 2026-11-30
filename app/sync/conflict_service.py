"""Xử lý các bản ghi đang ở trạng thái CONFLICT: giữ bản máy trạm hoặc lấy bản server."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from app.repositories.base_repository import BaseRepository
from app.sync.api_client import APIClient
from app.sync.schema_mapper import ENDPOINT_MAP, apply_remote_to_local, serialize_model
from app.sync.sync_service import SYNC_MODELS, sync_session


@dataclass
class ConflictItem:
    model: type
    local_id: int
    remote_id: int | None
    title: str
    local_info: str


def _describe(data: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in data.items() if v not in (None, ""))


class ConflictService:
    def __init__(self, api_client: APIClient | None = None) -> None:
        self._api = api_client or APIClient()

    def list_conflicts(self) -> list[ConflictItem]:
        items: list[ConflictItem] = []
        with sync_session() as session:
            for model in SYNC_MODELS:
                repo = BaseRepository()
                repo.model = model
                for record in repo.get_conflicts(session):
                    name = getattr(record, "name", None) or getattr(record, "flock_code", None) or ""
                    items.append(ConflictItem(
                        model, record.id, record.remote_id,
                        f"{model.__tablename__} #{record.id} {name}".strip(),
                        _describe(serialize_model(record, session=session)),
                    ))
        return items

    def fetch_remote(self, item: ConflictItem) -> dict | None:
        """Lấy bản ghi tương ứng trên server (None nếu không lấy được)."""
        candidates = ENDPOINT_MAP.get(item.model)
        if not candidates or item.remote_id is None:
            return None
        try:
            resp = self._api.request("GET", candidates[0], timeout=15)
            if resp.status_code != 200:
                return None
            data = resp.json()
            if isinstance(data, dict):
                data = data.get("data") or data.get("items") or data.get("results") or []
            return next((row for row in data if row.get("id") == item.remote_id), None)
        except Exception:
            return None

    def keep_local(self, item: ConflictItem) -> None:
        with sync_session() as session:
            record = session.get(item.model, item.local_id)
            if record:
                record.sync_status = "PENDING"
                record.last_modified_at = dt.datetime.utcnow()

    def use_remote(self, item: ConflictItem, remote: dict) -> None:
        with sync_session() as session:
            record = session.get(item.model, item.local_id)
            if record:
                apply_remote_to_local(record, remote, session=session)
                record.sync_status = "SYNCED"

    @staticmethod
    def describe_remote(remote: dict | None) -> str:
        if remote is None:
            return "Không tải được bản ghi từ server (kiểm tra kết nối mạng)."
        return _describe({k: v for k, v in remote.items() if not isinstance(v, (dict, list))})
