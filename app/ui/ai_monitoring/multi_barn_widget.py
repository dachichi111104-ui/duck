"""
Giám sát nhiều chuồng (Requirement 5).

Trang trại chưa lắp camera IP/RTSP nên mỗi "camera chuồng" phát lặp một video ghi sẵn do người
dùng chọn. Khác biệt quan trọng: khung hình được nhận diện bằng MODEL THẬT (YOLOv8n + BoT-SORT +
luật lật ngửa) và chỉ cảnh báo khi dấu hiệu kéo dài liên tục từ 5 khung đã xử lý trở lên.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QFrame,
    QPushButton, QMessageBox, QSizePolicy, QFileDialog,
)

from app.ai.stream_monitor import StreamMonitorWorker, StreamSource, MIN_CONSECUTIVE
from app.config.settings import VIDEOS_DIR
from app.services.settings_service import SettingsService
from app.ui.components.icons import get_icon
from app.ui.components.status_badge import StatusBadge

BARNS = [
    ("CAM-CH01", "Chuồng 1 - Khu Ăn Uống"),
    ("CAM-CH02", "Chuồng 2 - Khu Sân Chơi"),
    ("CAM-CH03", "Chuồng 3 - Khu Cách Ly Thú Y"),
]
SETTINGS_KEY = "multi_barn_videos"


class BarnSimTile(QFrame):
    """Một ô camera trong lưới giám sát."""

    def __init__(self, code: str, barn_name: str, on_choose, parent=None):
        super().__init__(parent)
        self.code = code
        self.barn_name = barn_name

        self.setObjectName("Card")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        lbl_code = QLabel(f"<b>{code}</b> • {barn_name}")
        lbl_code.setStyleSheet("font-size: 11px; color: #26332A;")
        hdr.addWidget(lbl_code, 1)
        self.badge = StatusBadge("CHƯA CÓ VIDEO", tone="neutral")
        hdr.addWidget(self.badge)
        layout.addLayout(hdr)

        self.video_frame = QFrame()
        self.video_frame.setObjectName("VideoFrame")
        self.video_frame.setFixedHeight(300)
        vf_layout = QVBoxLayout(self.video_frame)
        vf_layout.setContentsMargins(0, 0, 0, 0)
        self.video_label = QLabel()
        self.video_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_label.setWordWrap(True)
        self.video_label.setStyleSheet("color: #8A968D; font-size: 11px; background: transparent;")
        self.video_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        vf_layout.addWidget(self.video_label)
        layout.addWidget(self.video_frame)

        ftr = QHBoxLayout()
        ftr.setSpacing(4)
        self.telemetry_lbl = QLabel("Chọn video để bắt đầu")
        self.telemetry_lbl.setStyleSheet("font-size: 10px; color: #68736B;")
        ftr.addWidget(self.telemetry_lbl, 1)
        self.alert_badge = StatusBadge("-", tone="neutral")
        ftr.addWidget(self.alert_badge)
        layout.addLayout(ftr)

        choose_btn = QPushButton(" Chọn video cho chuồng này")
        choose_btn.setIcon(get_icon("fa5s.folder-open", color="#2E7D32"))
        choose_btn.setObjectName("SecondaryButton")
        choose_btn.clicked.connect(lambda: on_choose(self.code))
        layout.addWidget(choose_btn)

    def show_idle(self, video_path: str | None) -> None:
        self.video_label.clear()
        if video_path:
            self.video_label.setText(f"Sẵn sàng: {Path(video_path).name}")
            self.badge.set_text_and_tone("DỪNG", "warning")
            self.telemetry_lbl.setText("Nhấn 'Bắt đầu giám sát'")
        else:
            self.video_label.setText("Chưa chọn video cho chuồng này")
            self.badge.set_text_and_tone("CHƯA CÓ VIDEO", "neutral")
            self.telemetry_lbl.setText("Chọn video để bắt đầu")
        self.alert_badge.set_text_and_tone("-", "neutral")

    def show_frame(self, image: QImage, stats: dict) -> None:
        target = self.video_frame.contentsRect().size()
        if target.width() <= 10 or target.height() <= 10:
            target = QSize(320, 300)
        self.video_label.setPixmap(QPixmap.fromImage(image).scaled(
            target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self.badge.set_text_and_tone("ĐANG GIÁM SÁT", "success")
        self.telemetry_lbl.setText(
            f"Vịt: {stats.get('total_ducks', 0)} • Nghi vấn: {stats.get('suspect_count', 0)} • "
            f"Lật ngửa: {stats.get('alert_count', 0)}")
        if stats.get("confirmed_alert"):
            self.alert_badge.set_text_and_tone("CẢNH BÁO: Hành vi bất thường", "danger")
        elif stats.get("suspect_count") or stats.get("alert_count"):
            self.alert_badge.set_text_and_tone("Đang theo dõi", "warning")
        else:
            self.alert_badge.set_text_and_tone("Bình thường", "success")


class MultiBarnSimulationWidget(QWidget):
    """Ba luồng video chạy đồng thời qua bộ nhận diện thật."""

    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._settings = SettingsService()
        self._worker: StreamMonitorWorker | None = None
        stored = self._settings.load().get(SETTINGS_KEY) or {}
        self._videos: dict[str, str] = {k: v for k, v in stored.items() if v and Path(v).is_file()}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        banner = QFrame()
        banner.setObjectName("Card")
        banner.setStyleSheet("background-color: #FFF4DD; border: 1px solid #FFE0A3; border-radius: 6px;")
        b_layout = QHBoxLayout(banner)
        b_layout.setContentsMargins(10, 6, 10, 6)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(get_icon("fa5s.exclamation-triangle", color="#B87600").pixmap(QSize(16, 16)))
        b_layout.addWidget(icon_lbl)
        msg_lbl = QLabel(
            "<b>MÔ PHỎNG NGUỒN CAMERA BẰNG VIDEO GHI SẴN:</b> trang trại chưa lắp camera IP/RTSP cố định, "
            "video được phát lặp. Phần nhận diện chạy <b>model thật</b>; cảnh báo chỉ phát khi dấu hiệu kéo dài "
            f"liên tục từ {MIN_CONSECUTIVE} khung hình trở lên."
        )
        msg_lbl.setStyleSheet("color: #8A5A00; font-size: 11px; border: none;")
        msg_lbl.setWordWrap(True)
        b_layout.addWidget(msg_lbl, 1)
        layout.addWidget(banner)

        ctrl_bar = QHBoxLayout()
        title_lbl = QLabel("Giám sát đồng thời 3 chuồng nuôi")
        title_lbl.setObjectName("SectionTitle")
        ctrl_bar.addWidget(title_lbl)
        ctrl_bar.addStretch()
        self.start_btn = QPushButton("Bắt đầu giám sát")
        self.start_btn.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        self.start_btn.clicked.connect(self.start)
        ctrl_bar.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Dừng")
        self.stop_btn.setIcon(get_icon("fa5s.stop", color="#FFFFFF"))
        self.stop_btn.setObjectName("DangerButton")
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        ctrl_bar.addWidget(self.stop_btn)
        layout.addLayout(ctrl_bar)

        grid = QGridLayout()
        grid.setSpacing(8)
        self._tiles: dict[str, BarnSimTile] = {}
        for column, (code, name) in enumerate(BARNS):
            tile = BarnSimTile(code, name, self._choose_video)
            tile.show_idle(self._videos.get(code))
            grid.addWidget(tile, 0, column)
            grid.setColumnStretch(column, 1)
            self._tiles[code] = tile
        layout.addLayout(grid)

        self.log_lbl = QLabel("Nhật ký cảnh báo của phiên giám sát sẽ hiện ở đây.")
        self.log_lbl.setWordWrap(True)
        self.log_lbl.setStyleSheet("font-size: 11px; color: #68736B;")
        layout.addWidget(self.log_lbl)
        layout.addStretch(1)
        self._log: list[str] = []

    @property
    def is_running(self) -> bool:
        return self._worker is not None

    def _choose_video(self, code: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn video mô phỏng camera chuồng", str(VIDEOS_DIR),
            "Video Files (*.mp4 *.avi *.mov *.mkv *.wmv)")
        if not path:
            return
        was_running = self.is_running
        self.stop()
        self._videos[code] = path
        self._settings.save(self.current_user.username, **{SETTINGS_KEY: self._videos})
        self._tiles[code].show_idle(path)
        if was_running:
            self.start()

    def start(self) -> None:
        if self.is_running:
            return
        sources = [StreamSource(code, name, self._videos[code]) for code, name in BARNS if code in self._videos]
        if not sources:
            QMessageBox.information(self, "Giám sát nhiều chuồng", "Hãy chọn video cho ít nhất một chuồng.")
            return
        settings = self._settings.load()
        self._worker = StreamMonitorWorker(
            sources, conf_thresh=settings["ai_confidence"], raise_alerts=settings["ai_auto_alert"])
        self._worker.frame_ready.connect(self._on_frame)
        self._worker.alert_raised.connect(self._on_alert)
        self._worker.source_failed.connect(self._on_failed)
        for source in sources:
            self._tiles[source.source_id].badge.set_text_and_tone("ĐANG NẠP MODEL...", "warning")
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._worker.start()

    def stop(self) -> None:
        if self._worker is None:
            return
        worker, self._worker = self._worker, None
        worker.stop()
        worker.wait(15000)
        for code, tile in self._tiles.items():
            tile.show_idle(self._videos.get(code))
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _on_frame(self, code: str, image: QImage, stats: dict) -> None:
        if self._worker is not None and self.sender() is self._worker:
            self._tiles[code].show_frame(image, stats)

    def _on_alert(self, code: str, message: str, evidence: str) -> None:
        QApplication.beep()
        saved = f" — ảnh: {Path(evidence).name}" if evidence else ""
        self._log = ([f"• {message}{saved}"] + self._log)[:6]
        self.log_lbl.setText("<br>".join(self._log))

    def _on_failed(self, code: str, message: str) -> None:
        tile = self._tiles.get(code)
        if tile:
            tile.badge.set_text_and_tone("LỖI", "danger")
            tile.telemetry_lbl.setText(message[:90])

    def closeEvent(self, event):
        self.stop()
        super().closeEvent(event)
