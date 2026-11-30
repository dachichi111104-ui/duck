"""
Bảng cảnh báo bên phải: danh sách thông báo THẬT từ cơ sở dữ liệu, bấm vào cảnh báo AI để xem
ảnh bằng chứng. Tự làm mới định kỳ khi đang hiển thị.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import QFrame, QVBoxLayout, QHBoxLayout, QLabel, QScrollArea, QWidget

from app.config.constants import AlertSeverity
from app.services.alert_service import AlertService
from app.ui.components.status_badge import StatusBadge
from app.ui.components.layout_utils import clear_layout
from app.ui.components.evidence_view import evidence_pixmap, show_notification_detail

SEVERITY_BADGE = {
    AlertSeverity.RED: ("Nguy cơ", "danger"),
    AlertSeverity.ORANGE: ("Cảnh báo", "warning"),
    AlertSeverity.GREEN: ("Thông tin", "success"),
}


class AlertItemWidget(QFrame):
    clicked = pyqtSignal(object)

    def __init__(self, notification, parent=None):
        super().__init__(parent)
        self.notification = notification
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Bấm để xem ảnh, bấm đúp để xem chi tiết")
        self.setStyleSheet("""
            QFrame { background-color: #FFFFFF; border: 1px solid #D8E2DA; border-radius: 5px; padding: 4px 6px; }
            QFrame:hover { background-color: #E8F3E9; border-color: #2E7D32; }
            QLabel { border: none; padding: 0; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(1)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(4)
        created = notification.created_at
        time_lbl = QLabel(created.strftime("%d/%m %H:%M") if created else "-")
        time_lbl.setStyleSheet("font-size: 9px; font-weight: 700; color: #68736B;")
        hdr_row.addWidget(time_lbl)
        hdr_row.addStretch()
        text, tone = SEVERITY_BADGE.get(notification.severity, (notification.severity, "neutral"))
        hdr_row.addWidget(StatusBadge(text, tone=tone))
        layout.addLayout(hdr_row)

        title_lbl = QLabel(notification.title)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("font-size: 10px; font-weight: 700; color: #26332A;")
        layout.addWidget(title_lbl)

        message = notification.message
        msg_lbl = QLabel(message if len(message) <= 110 else message[:107] + "...")
        msg_lbl.setWordWrap(True)
        msg_lbl.setStyleSheet("font-size: 10px; color: #68736B;")
        layout.addWidget(msg_lbl)

    def mouseReleaseEvent(self, event):
        self.clicked.emit(self.notification)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        show_notification_detail(self.window(), self.notification)


class AlertFeedPanel(QWidget):
    LIMIT = 15

    def __init__(self, title: str = "Cảnh báo hệ thống", parent=None):
        super().__init__(parent)
        self.setMinimumWidth(230)
        self._service = AlertService()
        self._shown: tuple = ()

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(6)

        hdr_card = QFrame()
        hdr_card.setObjectName("Card")
        hc_layout = QVBoxLayout(hdr_card)
        hc_layout.setContentsMargins(10, 6, 10, 6)
        hc_layout.setSpacing(2)
        heading = QLabel(title)
        heading.setObjectName("SectionTitle")
        hc_layout.addWidget(heading)
        self.summary_lbl = QLabel()
        self.summary_lbl.setStyleSheet("color: #1B5E20; font-size: 10px; font-weight: 700;")
        hc_layout.addWidget(self.summary_lbl)
        main_layout.addWidget(hdr_card)

        hist_card = QFrame()
        hist_card.setObjectName("Card")
        hist_card.setMinimumHeight(140)
        hist_layout = QVBoxLayout(hist_card)
        hist_layout.setContentsMargins(10, 6, 10, 6)
        hist_layout.setSpacing(4)
        hist_title = QLabel("LỊCH SỬ GẦN ĐÂY")
        hist_title.setStyleSheet("font-size: 9px; font-weight: 700; color: #68736B;")
        hist_layout.addWidget(hist_title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(90)
        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(4)
        scroll.setWidget(self.list_container)
        hist_layout.addWidget(scroll, 1)
        main_layout.addWidget(hist_card, 1)

        snap_card = QFrame()
        snap_card.setObjectName("Card")
        sc_layout = QVBoxLayout(snap_card)
        sc_layout.setContentsMargins(10, 6, 10, 6)
        sc_layout.setSpacing(6)
        snap_title = QLabel("ẢNH CẢNH BÁO")
        snap_title.setStyleSheet("font-size: 9px; font-weight: 700; color: #68736B;")
        sc_layout.addWidget(snap_title)
        self.snap_frame = QFrame()
        self.snap_frame.setObjectName("VideoFrame")
        self.snap_frame.setFixedHeight(96)
        sf_layout = QVBoxLayout(self.snap_frame)
        sf_layout.setContentsMargins(0, 0, 0, 0)
        self.snap_lbl = QLabel("Chọn cảnh báo để xem ảnh")
        self.snap_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.snap_lbl.setStyleSheet("color: #68736B; font-size: 9px;")
        sf_layout.addWidget(self.snap_lbl)
        sc_layout.addWidget(self.snap_frame)
        main_layout.addWidget(snap_card)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(10_000)
        self.refresh()

    def refresh(self) -> None:
        items = self._service.list_notifications(limit=self.LIMIT)
        unread = self._service.unread_count()
        self.summary_lbl.setText(f"{unread} cảnh báo chưa đọc" if unread else "Không có cảnh báo chưa đọc")
        signature = tuple((n.id, n.status) for n in items)
        if signature == self._shown and self.list_layout.count():
            return
        self._shown = signature
        clear_layout(self.list_layout)
        if not items:
            empty = QLabel("Chưa có cảnh báo nào.")
            empty.setStyleSheet("color: #68736B; font-size: 10px;")
            self.list_layout.addWidget(empty)
        for notification in items:
            widget = AlertItemWidget(notification)
            widget.clicked.connect(self._show_evidence)
            self.list_layout.addWidget(widget)
        self.list_layout.addStretch()

    def _show_evidence(self, notification) -> None:
        pixmap = evidence_pixmap(notification)
        if pixmap is None:
            self.snap_lbl.setText("Cảnh báo này không có ảnh")
            return
        self.snap_lbl.setPixmap(pixmap.scaled(
            self.snap_frame.width() - 8, self.snap_frame.height() - 4,
            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
        ))
