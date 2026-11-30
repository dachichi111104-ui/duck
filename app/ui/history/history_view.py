"""
Lịch sử hoạt động: biến động đàn và nhật ký thao tác của người dùng (đăng nhập, thêm/sửa/xóa, xuất file).
"""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QLineEdit, QTabWidget,
)

from app.database.connection import session_scope
from app.database.models import User
from app.repositories.flock_repository import FlockRepository
from app.services.maintenance_service import read_audit_log
from app.ui.components.table_helpers import build_table, set_row
from app.ui.components.empty_state import EmptyState
from app.config.constants import FlockEventType, Roles

COLUMNS = ["Thời gian", "Tên đàn", "Loại sự kiện", "Số lượng", "Lý do / Ghi chú", "Người thực hiện"]
AUDIT_COLUMNS = ["Thời gian", "Người dùng", "Thao tác", "Chi tiết"]


class HistoryView(QWidget):
    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._flock_repo = FlockRepository()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        title = QLabel("Lịch sử Sự kiện & Nhật ký Hoạt động Trang trại")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        events_tab = QWidget()
        events_layout = QVBoxLayout(events_tab)
        toolbar = QHBoxLayout()
        self.type_combo = QComboBox()
        self.type_combo.addItem("Tất cả loại sự kiện", None)
        for code, label in FlockEventType.LABELS_VI.items():
            self.type_combo.addItem(label, code)
        self.type_combo.currentIndexChanged.connect(self.refresh)
        toolbar.addWidget(self.type_combo)
        toolbar.addStretch()
        events_layout.addLayout(toolbar)
        self.table = build_table(COLUMNS)
        events_layout.addWidget(self.table)
        self.empty_state = EmptyState("Chưa có lịch sử sự kiện nào")
        events_layout.addWidget(self.empty_state)
        self.empty_state.hide()
        self.tabs.addTab(events_tab, "Biến động đàn")

        audit_tab = QWidget()
        audit_layout = QVBoxLayout(audit_tab)
        self.audit_search = QLineEdit()
        self.audit_search.setPlaceholderText("Tìm theo người dùng, thao tác hoặc chi tiết...")
        self.audit_search.textChanged.connect(self._render_audit)
        audit_layout.addWidget(self.audit_search)
        self.audit_table = build_table(AUDIT_COLUMNS)
        audit_layout.addWidget(self.audit_table)
        self._audit_entries = []
        # Nhật ký chứa thao tác của mọi người: chỉ quản trị viên và quản lý được xem
        if current_user.role_name in (Roles.ADMIN, Roles.FARM_MANAGER):
            self.tabs.addTab(audit_tab, "Nhật ký thao tác")
        self._audit_tab = audit_tab

        self.refresh()

    def refresh(self) -> None:
        event_type = self.type_combo.currentData()

        events_list = []
        with session_scope() as session:
            names = {u.id: u.full_name for u in session.query(User).all()}
            for f in self._flock_repo.get_all(session):
                for ev in f.events:
                    if not event_type or ev.event_type == event_type:
                        events_list.append((ev, f))
            session.expunge_all()

        events_list.sort(key=lambda x: (x[0].event_date, x[0].id), reverse=True)

        labels = {**FlockEventType.REMOTE_LABELS_VI, **FlockEventType.LABELS_VI}
        self.table.setRowCount(len(events_list))
        for row, (ev, f) in enumerate(events_list):
            set_row(self.table, row, [
                ev.event_date.isoformat(), f.name,
                labels.get(ev.event_type, ev.event_type),
                f"{ev.quantity:,} con" if ev.quantity else "-",
                ev.reason or ev.notes or "-", names.get(ev.created_by, "Hệ thống"),
            ])

        self.table.setVisible(bool(events_list))
        self.empty_state.setVisible(not events_list)

        if self.current_user.role_name in (Roles.ADMIN, Roles.FARM_MANAGER):
            self._audit_entries = read_audit_log()
            self._render_audit()

    def _render_audit(self) -> None:
        text = self.audit_search.text().strip().lower()
        entries = [
            e for e in self._audit_entries
            if not text or text in f"{e.user} {e.action_label} {e.detail}".lower()
        ]
        self.audit_table.setRowCount(len(entries))
        for row, e in enumerate(entries):
            set_row(self.audit_table, row, [e.time, e.user, e.action_label, e.detail])
