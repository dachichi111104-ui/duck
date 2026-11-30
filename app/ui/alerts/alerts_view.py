"""
Dedicated System Alerts & Event Log View.
Allows filtering real-time alerts by severity (RED, ORANGE, GREEN) and status.
"""
from __future__ import annotations

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QPushButton, QMessageBox,
)

from app.services.alert_service import AlertService
from app.ui.components.table_helpers import build_table, set_row, get_row_data
from app.ui.components.empty_state import EmptyState
from app.ui.components.status_badge import StatusBadge
from app.ui.components.icons import get_icon
from app.config.constants import AlertSeverity, AlertStatus, AlertType
from app.ui.components.evidence_view import show_notification_detail

COLUMNS = ["Thời gian", "Loại cảnh báo", "Nguồn / Camera / Đàn", "Nội dung cảnh báo", "Mức độ", "Trạng thái"]


class AlertsView(QWidget):
    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._service = AlertService()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)

        title = QLabel("Nhật ký Cảnh báo & Sự cố Hệ thống")
        title.setObjectName("SectionTitle")
        toolbar.addWidget(title)

        self.severity_combo = QComboBox()
        self.severity_combo.addItem("Tất cả mức độ", None)
        self.severity_combo.addItem("Nguy cơ cao (Đỏ)", AlertSeverity.RED)
        self.severity_combo.addItem("Cảnh báo (Cam)", AlertSeverity.ORANGE)
        self.severity_combo.addItem("Thông tin (Xanh)", AlertSeverity.GREEN)
        self.severity_combo.currentIndexChanged.connect(self._apply_filter)
        toolbar.addWidget(self.severity_combo)

        self.status_combo = QComboBox()
        self.status_combo.addItem("Tất cả trạng thái", None)
        self.status_combo.addItem("Chưa đọc", AlertStatus.UNREAD)
        self.status_combo.addItem("Đã đọc", AlertStatus.READ)
        self.status_combo.currentIndexChanged.connect(self._apply_filter)
        toolbar.addWidget(self.status_combo)

        toolbar.addStretch()

        mark_btn = QPushButton("Đánh dấu đã đọc tất cả")
        mark_btn.setIcon(get_icon("fa5s.check", color="#2E7D32"))
        mark_btn.setObjectName("SecondaryButton")
        mark_btn.clicked.connect(self._mark_all_read)
        toolbar.addWidget(mark_btn)

        layout.addLayout(toolbar)
        self._shown: dict = {}

        self.table = build_table(COLUMNS)
        self.table.cellDoubleClicked.connect(lambda row, _col: self._open_detail(row))
        layout.addWidget(self.table)

        hint = QLabel("Bấm đúp vào một cảnh báo để xem chi tiết và ảnh bằng chứng.")
        hint.setStyleSheet("color: #68736B; font-size: 11px;")
        layout.addWidget(hint)

        self.empty_state = EmptyState("Không có cảnh báo nào phù hợp với bộ lọc")
        layout.addWidget(self.empty_state)
        self.empty_state.hide()

        self.refresh()

    def refresh(self) -> None:
        self._apply_filter()

    def _apply_filter(self) -> None:
        sev = self.severity_combo.currentData()
        st = self.status_combo.currentData()

        notifications = self._service.list_notifications(limit=200)

        filtered = [
            n for n in notifications
            if (not sev or n.severity == sev) and (not st or n.status == st)
        ]

        self._shown = {n.id: n for n in filtered}
        sources = {"inventory_item": "Vật tư", "vaccination": "Lịch tiêm", "veterinary_record": "Bệnh án",
                   "ai_session": "Phiên AI", "camera": "Camera"}
        self.table.setRowCount(len(filtered))
        for row, n in enumerate(filtered):
            label = sources.get(n.reference_type, n.reference_type or "Hệ thống")
            ref_str = f"{label} #{n.reference_id}" if n.reference_id else label
            set_row(self.table, row, [
                n.created_at.strftime("%Y-%m-%d %H:%M:%S") if n.created_at else "-",
                AlertType.LABELS_VI.get(n.alert_type, n.alert_type),
                ref_str,
                f"{n.title} — {n.message}",
                AlertSeverity.LABELS_VI.get(n.severity, n.severity),
                "Chưa đọc" if n.status == AlertStatus.UNREAD else "Đã đọc",
            ], row_data=n.id)

        self.table.setVisible(bool(filtered))
        self.empty_state.setVisible(not filtered)

    def _open_detail(self, row: int) -> None:
        notification = self._shown.get(get_row_data(self.table, row))
        if notification is None:
            return
        self._service.mark_read(notification.id)
        show_notification_detail(self, notification)
        self.refresh()

    def _mark_all_read(self) -> None:
        self._service.mark_all_read()
        self.refresh()
        QMessageBox.information(self, "Thông báo", "Đã đánh dấu tất cả cảnh báo là đã đọc.")
