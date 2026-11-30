"""Sao lưu cơ sở dữ liệu và đọc nhật ký thao tác."""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from app.config.settings import BACKUP_DIR, LOGS_DIR
from app.database.connection import get_engine
from app.utils.logger import log_action
from app.utils.validators import ValidationError

_AUDIT_LINE = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \| \w+\s*\| wdf\.audit \| "
    r"user=(?P<user>.*?) action=(?P<action>\S+) detail=(?P<detail>.*)$"
)

ACTION_LABELS_VI = {
    "LOGIN": "Đăng nhập", "LOGOUT": "Đăng xuất", "CHANGE_PASSWORD": "Đổi mật khẩu",
    "CREATE_USER": "Tạo tài khoản", "UPDATE_USER": "Sửa tài khoản", "DELETE_USER": "Xóa tài khoản",
    "CREATE_FLOCK": "Tạo đàn", "UPDATE_FLOCK": "Sửa đàn", "DELETE_FLOCK": "Xóa đàn",
    "FLOCK_EVENT": "Biến động đàn", "ADD_PRODUCTION": "Ghi sản lượng",
    "CREATE_BARN": "Tạo chuồng", "UPDATE_BARN": "Sửa chuồng", "DELETE_BARN": "Xóa chuồng",
    "CREATE_ITEM": "Tạo vật tư", "UPDATE_ITEM": "Sửa vật tư", "DELETE_ITEM": "Xóa vật tư",
    "INVENTORY_TXN": "Giao dịch kho", "DELETE_CAMERA": "Xóa camera",
    "CREATE_VET_RECORD": "Tạo bệnh án", "UPDATE_VET_RECORD": "Sửa bệnh án",
    "SCHEDULE_VACCINATION": "Ghi tiêm phòng", "AI_ANALYZE_VIDEO": "Phân tích AI",
    "EXPORT_EXCEL": "Xuất Excel", "EXPORT_PDF": "Xuất PDF", "EXPORT_PDF_AI": "Xuất phiếu chẩn đoán",
    "UPDATE_SETTINGS": "Đổi cài đặt", "BACKUP_DATABASE": "Sao lưu dữ liệu",
}


@dataclass
class AuditEntry:
    time: str
    user: str
    action: str
    detail: str

    @property
    def action_label(self) -> str:
        return ACTION_LABELS_VI.get(self.action, self.action)


def read_audit_log(limit: int = 500, log_dir: Path = LOGS_DIR) -> list[AuditEntry]:
    """Các thao tác mới nhất trước, đọc từ tệp log hiện tại và các tệp đã xoay vòng."""
    entries: list[AuditEntry] = []
    files = [log_dir / "wild_duck_farm.log"] + [log_dir / f"wild_duck_farm.log.{i}" for i in range(1, 6)]
    for path in files:
        if not path.is_file():
            continue
        for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
            match = _AUDIT_LINE.match(line)
            if match:
                entries.append(AuditEntry(**match.groupdict()))
                if len(entries) >= limit:
                    return entries
    return entries


def backup_database(actor: str, target_dir: Path | None = None) -> Path:
    """Sao lưu an toàn bằng API backup của SQLite (đúng cả khi ứng dụng đang ghi dữ liệu)."""
    url = get_engine().url
    if url.get_backend_name() != "sqlite" or not url.database:
        raise ValidationError("Chỉ hỗ trợ sao lưu cơ sở dữ liệu SQLite trên máy này.")
    target_dir = Path(target_dir) if target_dir else BACKUP_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"wild_duck_farm_{dt.datetime.now():%Y%m%d_%H%M%S}.db"
    with closing(sqlite3.connect(url.database)) as source, closing(sqlite3.connect(target)) as destination:
        source.backup(destination)
    log_action(actor, "BACKUP_DATABASE", str(target))
    return target
