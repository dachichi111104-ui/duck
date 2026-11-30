"""
Theo dõi thay đổi cục bộ cho đồng bộ Offline-First.

* Bản ghi đã SYNCED mà bị sửa -> tự chuyển lại PENDING để được đẩy lên server.
* Bản ghi đã có trên server mà bị xóa -> ghi "bia mộ" (SyncDeletion) để đẩy lệnh DELETE
  và không bị lần pull sau tạo lại.

Phiên làm việc của bộ đồng bộ đặt ``session.info["sync_apply"] = True`` để bỏ qua các luật này.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.database.models.sync import SyncDeletion

# Cột nội bộ của đồng bộ: đổi các cột này không tính là "người dùng sửa dữ liệu"
_META_COLUMNS = {"sync_status", "last_modified_at", "remote_id", "is_synced", "updated_at"}

# Số lượng suy ra từ giao dịch/biến động: server nhận qua chính giao dịch đó, đẩy lại sẽ tính hai lần
_DERIVED_COLUMNS = {
    "inventory_items": {"quantity"},
    "flocks": {"current_count", "dead_count"},
    "barns": {"current_count"},
}

# Bảng không đẩy lên server (tài khoản đi qua Auth API, thông báo là dữ liệu cục bộ)
_UNTRACKED_TABLES = {"users", "roles", "notifications", "sync_deletions"}

# Bảng mà API web có endpoint DELETE
_DELETABLE_TABLES = {
    "barns", "cameras", "flocks", "inventory_categories", "inventory_items",
    "diseases", "veterinary_records", "vaccinations",
}


@event.listens_for(Session, "before_flush")
def _track_local_changes(session: Session, _flush_context, _instances) -> None:
    if session.info.get("sync_apply"):
        return

    for obj in list(session.dirty):
        table = getattr(obj, "__tablename__", None)
        if table is None or table in _UNTRACKED_TABLES or not hasattr(obj, "sync_status"):
            continue
        state = inspect(obj)
        if state.attrs.sync_status.history.has_changes():
            continue  # code đã chủ động đặt trạng thái
        ignored = _META_COLUMNS | _DERIVED_COLUMNS.get(table, set())
        edited = any(
            state.attrs[col.key].history.has_changes()
            for col in state.mapper.column_attrs
            if col.key not in ignored
        )
        if not edited:
            continue
        if obj.sync_status != "CONFLICT":
            obj.sync_status = "PENDING"
        obj.last_modified_at = dt.datetime.utcnow()

    for obj in list(session.deleted):
        table = getattr(obj, "__tablename__", None)
        if table in _DELETABLE_TABLES and getattr(obj, "remote_id", None):
            session.add(SyncDeletion(table_name=table, remote_id=obj.remote_id))
