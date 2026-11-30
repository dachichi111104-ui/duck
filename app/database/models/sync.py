from __future__ import annotations

import datetime as dt

from sqlalchemy import String, Integer, DateTime, Boolean, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class SyncDeletion(Base):
    """Dấu vết bản ghi đã xóa ở máy trạm, chờ đẩy lệnh DELETE lên server."""

    __tablename__ = "sync_deletions"

    id: Mapped[int] = mapped_column(primary_key=True)
    table_name: Mapped[str] = mapped_column(String(50), nullable=False)
    remote_id: Mapped[int] = mapped_column(Integer, nullable=False)
    pushed: Mapped[bool] = mapped_column(Boolean, default=False)
    deleted_at: Mapped[dt.datetime] = mapped_column(DateTime, server_default=func.now())
