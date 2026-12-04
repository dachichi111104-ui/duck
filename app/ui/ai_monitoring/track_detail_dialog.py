"""
Track Detail Dialog - View per-individual track analysis metrics (Requirement 6).
Displays accurate, per-duck diagnosis, duration, movement, and alert counts.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QDialogButtonBox, QFrame, QHeaderView, QMessageBox,
)

from app.database.connection import session_scope
from app.database.models.ai import AIDetectionResult, AIAnalysisSession, AIAlert
from app.config.constants import AISessionStatus
from app.ui.components.table_helpers import build_table, set_row, fit_table_height
from app.ui.components.status_badge import StatusBadge
from app.ui.components.icons import get_icon
from app.services.clip_service import load_clip
from app.ui.ai_monitoring.clip_replay_dialog import ClipReplayDialog


class TrackDetailDialog(QDialog):
    """
    Displays line-by-line detailed individual duck track metrics for an AI session:
    - Track ID (Mã cá thể)
    - Behavior Diagnosis (Chẩn đoán hành vi)
    - Appearance Time Range (Khung thời gian)
    - Abnormal / Stationary Duration (Thời gian bất thường)
    - Posture & Movement Level (Vận động & Tư thế)
    - Alert Counts (Số lần cảnh báo)
    - Veterinary Recommendation (Khuyến nghị thú y)
    """

    def __init__(self, session_id: int | None = None, session_result=None, parent=None, current_user=None):
        super().__init__(parent)
        self.session_id = session_id
        self.session_result = session_result
        self.current_user = current_user
        self._row_tracks: list[int] = []

        self.setWindowTitle("Báo cáo Chi tiết Chẩn đoán theo Từng Cá thể (Individual Track Diagnosis)")
        self.resize(880, 450)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        # Header Info Card
        hdr_frame = QFrame()
        hdr_frame.setObjectName("Card")
        hdr_layout = QHBoxLayout(hdr_frame)
        hdr_layout.setContentsMargins(12, 10, 12, 10)

        title_str = f"Phiên phân tích #{session_id}" if session_id else "Kết quả Phân tích Trực tiếp"
        lbl_title = QLabel(f"<b>Báo cáo Chi tiết Cá thể Phân tích AI</b> — <span style='color: #2E7D32;'>{title_str}</span>")
        lbl_title.setStyleSheet("font-size: 13px; color: #26332A;")
        hdr_layout.addWidget(lbl_title)
        hdr_layout.addStretch()

        badge = StatusBadge("BoT-SORT TRACKER ACTIVE", tone="success")
        hdr_layout.addWidget(badge)

        layout.addWidget(hdr_frame)

        # Table
        self.table = build_table([
            "Mã Cá thể (Track ID)",
            "Chẩn đoán Hành vi",
            "Bắt đầu bất thường",
            "Độ tin cậy TB",
            "Số cảnh báo",
            "Khuyến nghị Thú y"
        ])
        layout.addWidget(self.table, 1)

        self.note_label = QLabel()
        self.note_label.setWordWrap(True)
        self.note_label.setStyleSheet("font-size: 11px; color: #68736B;")
        layout.addWidget(self.note_label)

        self._load_track_data()

        # Footer Buttons
        btns = QHBoxLayout()
        self.table.itemDoubleClicked.connect(lambda item: self.replay_row(item.row()))
        self.replay_btn = QPushButton(" Xem lại clip cá thể")
        self.replay_btn.setIcon(get_icon("fa5s.play-circle", color="#FFFFFF"))
        self.replay_btn.setFixedHeight(30)
        self.replay_btn.setToolTip("Chọn một cá thể bị cảnh báo (hoặc bấm đúp vào dòng) để phát lại đoạn video")
        self.replay_btn.clicked.connect(lambda: self.replay_row(self.table.currentRow()))
        self.replay_btn.setEnabled(bool(self._row_tracks))
        btns.addWidget(self.replay_btn)
        btns.addStretch()
        close_btn = QPushButton("Đóng cửa sổ")
        close_btn.setIcon(get_icon("fa5s.times", color="#4E5D52"))
        close_btn.setObjectName("SecondaryButton")
        close_btn.setFixedHeight(30)
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        layout.addLayout(btns)

    def _load_track_data(self) -> None:
        rows, note = self._collect_rows()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(rows))
        for row_idx, values in enumerate(rows):
            set_row(self.table, row_idx, values)
            self.table.item(row_idx, 0).setData(Qt.ItemDataRole.UserRole, self._row_tracks[row_idx])
        if rows:
            self.table.selectRow(0)
        self.note_label.setText(note)

        for column, width in enumerate((150, 210, 150, 130, 110)):
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().setStretchLastSection(True)
        fit_table_height(self.table, max_rows=10)

    def build_replay(self, row: int):
        """Hộp thoại phát lại clip của dòng ``row`` (None nếu không có dữ liệu)."""
        item = self.table.item(row, 0) if row >= 0 else None
        if item is None:
            return None
        clip = load_clip(self.session_id, item.data(Qt.ItemDataRole.UserRole))
        return ClipReplayDialog(clip, self.current_user, parent=self) if clip else None

    def replay_row(self, row: int) -> None:
        dialog = self.build_replay(row)
        if dialog is None:
            QMessageBox.information(self, "Xem lại clip", "Hãy chọn một cá thể trong bảng.")
            return
        dialog.exec()

    def _collect_rows(self) -> tuple[list[list[str]], str]:
        """Mỗi cá thể một dòng, lấy từ kết quả phân tích đã lưu. Không có dữ liệu thì để trống."""
        if not self.session_id:
            return [], "Chưa có phiên phân tích nào được lưu."

        with session_scope() as session:
            sess_obj = session.get(AIAnalysisSession, self.session_id)
            if sess_obj is None:
                return [], "Không tìm thấy phiên phân tích."
            results = session.query(AIDetectionResult).filter(
                AIDetectionResult.session_id == self.session_id).all()
            alerts = session.query(AIAlert).filter(AIAlert.session_id == self.session_id).all()
            status, message = sess_obj.status, sess_obj.notes or ""

            by_track: dict[int, list] = {}
            for r in results:
                by_track.setdefault(r.track_id if r.track_id is not None else r.id, []).append(r)

            rows = []
            self._row_tracks = []
            for tid, items in sorted(by_track.items()):
                self._row_tracks.append(tid)
                matched = [a for a in alerts if a.track_id == tid]
                abnormal = bool(matched) or any(
                    d.health_status in ("Bất thường", "Có bệnh") for d in items)
                times = sorted({d.timestamp for d in items if d.timestamp is not None})
                confs = [d.confidence for d in items if d.confidence is not None]
                first = f"{times[0]:.1f}s" if times else "-"
                rows.append([
                    f"Cá thể (Track #{tid})",
                    "Bất thường (Lật ngửa / Té ngã)" if abnormal else "Bình thường",
                    first,
                    f"{sum(confs) / len(confs):.0%}" if confs else "-",
                    str(len(matched)),
                    "Cách ly theo dõi, kiểm tra trực tiếp" if abnormal else "Không cần xử lý",
                ])

        if rows:
            return rows, message
        if status == AISessionStatus.FAILED:
            return [], message or "Phiên phân tích thất bại."
        return [], "Phiên này không ghi nhận cá thể bất thường nào. " + message
