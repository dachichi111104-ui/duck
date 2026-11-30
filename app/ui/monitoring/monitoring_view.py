"""
Live Monitoring View - Surveillance Dashboard matching reference UI composition in light theme.
Features upper control toolbar, horizontal stats metric boxes, camera grid, and surveillance alert panel. No emojis!
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QFrame,
    QPushButton, QScrollArea, QMessageBox,
)

from app.ai.stream_monitor import StreamMonitorWorker, StreamSource
from app.config.settings import EVIDENCE_DIR
from app.services.settings_service import SettingsService
from app.services.camera_service import CameraService
from app.ui.components.camera_card import CameraCard
from app.ui.components.alert_feed_panel import AlertFeedPanel
from app.ui.components.icons import get_icon
from app.ui.components.layout_utils import clear_layout
from app.ui.monitoring.camera_detail_dialog import CameraDetailDialog


def _stat_box(title: str, value: str, val_color: str = "#26332A") -> QFrame:
    box = QFrame()
    box.setObjectName("Card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(8, 4, 8, 4)
    layout.setSpacing(1)

    lbl = QLabel(title)
    lbl.setStyleSheet("font-size: 8px; font-weight: 700; color: #68736B; text-transform: uppercase;")
    val = QLabel(value)
    val.setStyleSheet(f"font-size: 12px; font-weight: 800; color: {val_color};")

    layout.addWidget(lbl)
    layout.addWidget(val)
    return box


class MonitoringView(QWidget):
    def __init__(self, current_user, parent=None):
        super().__init__(parent)
        self.current_user = current_user
        self._camera_service = CameraService()
        self.camera_cards: dict[str, CameraCard] = {}
        self.active_dialog: CameraDetailDialog | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)

        self.content = QWidget()
        scroll.setWidget(self.content)
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        # --- Section Title Header --------------------------------------
        hdr_layout = QVBoxLayout()
        hdr_layout.setSpacing(0)
        title_lbl = QLabel("Giám sát đàn vịt")
        title_lbl.setObjectName("PageTitle")
        sub_lbl = QLabel("Theo dõi đồng thời nhiều camera độc lập")
        sub_lbl.setObjectName("TopbarSubtitle")
        hdr_layout.addWidget(title_lbl)
        hdr_layout.addWidget(sub_lbl)
        layout.addLayout(hdr_layout)

        # --- Control Bar & Action Buttons ------------------------------
        layout.addLayout(self._build_control_bar())

        # --- Horizontal Stats Metric Strip ------------------------------
        layout.addLayout(self._build_stats_strip())

        # --- Main Monitoring Split (Grid + Alert Panel) -----------------
        main_split = QHBoxLayout()
        main_split.setSpacing(8)

        # LEFT: Responsive Camera Grid inside Scroll Area
        grid_wrap = QWidget()
        self.grid_layout = QGridLayout(grid_wrap)
        self.grid_layout.setContentsMargins(0, 0, 0, 0)
        self.grid_layout.setSpacing(8)

        main_split.addWidget(grid_wrap, 3)

        # RIGHT: System Alert Feed Panel
        self.alert_panel = AlertFeedPanel("Cảnh báo hệ thống")
        main_split.addWidget(self.alert_panel, 1)

        layout.addLayout(main_split, 1)

        self._ai_worker: StreamMonitorWorker | None = None
        self._ai_signature: tuple = ()
        self._last_frames: dict[str, QImage] = {}
        self._paused = False

        self._populate_grid()

    def _build_control_bar(self) -> QHBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(6)

        hint = QLabel("Camera có tệp video và bật AI sẽ được nhận diện bằng model thật. Nút AI trên mỗi camera để bật/tắt.")
        hint.setStyleSheet("font-size: 10px; color: #68736B;")
        bar.addWidget(hint)

        bar.addStretch()

        start_btn = QPushButton("Bắt đầu giám sát")
        start_btn.setIcon(get_icon("fa5s.play", color="#FFFFFF"))
        start_btn.setFixedHeight(26)
        start_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        start_btn.clicked.connect(self._start_all)
        bar.addWidget(start_btn)

        pause_btn = QPushButton("Tạm dừng hiển thị")
        pause_btn.setIcon(get_icon("fa5s.pause", color="#FFFFFF"))
        pause_btn.setObjectName("WarningButton")
        pause_btn.setFixedHeight(26)
        pause_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        pause_btn.clicked.connect(self._pause_all)
        bar.addWidget(pause_btn)

        stop_btn = QPushButton("Dừng giám sát")
        stop_btn.setIcon(get_icon("fa5s.stop", color="#FFFFFF"))
        stop_btn.setObjectName("DangerButton")
        stop_btn.setFixedHeight(26)
        stop_btn.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        stop_btn.clicked.connect(self._stop_all)
        bar.addWidget(stop_btn)

        return bar

    def _build_stats_strip(self) -> QHBoxLayout:
        strip = QHBoxLayout()
        strip.setSpacing(6)

        c_online = self._camera_service.count_online()
        c_total = self._camera_service.count_total()
        c_offline = self._camera_service.count_offline()
        alerts = self._camera_service.count_alerts()

        strip.addWidget(_stat_box("SỐ CAMERA", f"{c_online} / {c_total}"), 1)
        strip.addWidget(_stat_box("TRỰC TUYẾN", str(c_online), val_color="#2E7D32"), 1)
        strip.addWidget(_stat_box("MẤT KẾT NỐI", str(c_offline), val_color="#D32F2F" if c_offline > 0 else "#68736B"), 1)
        self._ai_box = _stat_box("AI TRỰC TIẾP", "Chưa chạy", val_color="#68736B")
        self._alert_box = _stat_box("CẢNH BÁO AI CHƯA ĐỌC", str(alerts), val_color="#D32F2F" if alerts > 0 else "#2E7D32")
        strip.addWidget(self._ai_box, 1)
        strip.addWidget(self._alert_box, 1)

        return strip

    def _populate_grid(self) -> None:
        clear_layout(self.grid_layout)
        self.camera_cards.clear()

        cameras = self._camera_service.get_cameras()
        cols = 2

        for idx, cam in enumerate(cameras):
            card = CameraCard(cam.code, cam.name, cam.location, cam.status)
            card.doubleClicked.connect(self._open_enlarged_camera)
            card.snapshotRequested.connect(self._take_snapshot)
            card.toggleAiRequested.connect(self._toggle_ai)

            row = idx // cols
            col = idx % cols
            self.grid_layout.addWidget(card, row, col)
            self.camera_cards[cam.code] = card

    # ------------------------------------------------------------------
    # Vòng đời luồng camera: chỉ chạy khi màn hình đang hiển thị
    def _start_workers(self) -> None:
        self._camera_service.start_worker()
        worker = self._camera_service.worker
        try:
            worker.frame_ready.disconnect(self._on_frame_ready)
        except TypeError:
            pass
        worker.frame_ready.connect(self._on_frame_ready)

        sources = [
            StreamSource(c.code, c.name, c.video_file_path)
            for c in self._camera_service.get_cameras()
            if c.ai_enabled and c.status == "ONLINE" and c.video_file_path and Path(c.video_file_path).is_file()
        ]
        signature = tuple((s.source_id, s.video_path) for s in sources)
        worker.ai_codes = {s.source_id for s in sources}
        worker.paused = self._paused
        if self._paused:
            return
        if signature == self._ai_signature and self._ai_worker and self._ai_worker.isRunning():
            return
        self._stop_ai_worker()
        self._ai_signature = signature
        if sources:
            settings = SettingsService().load()
            self._ai_worker = StreamMonitorWorker(
                sources, conf_thresh=settings["ai_confidence"], raise_alerts=settings["ai_auto_alert"])
            self._ai_worker.frame_ready.connect(self._on_ai_frame)
            self._ai_worker.alert_raised.connect(self._on_ai_alert)
            self._ai_worker.source_failed.connect(self._on_ai_failed)
            self._ai_worker.start()
        self._set_stat(self._ai_box, f"{len(sources)} camera" if sources else "Chưa có nguồn")

    def _stop_ai_worker(self) -> None:
        if self._ai_worker is not None:
            self._ai_worker.stop()
            self._ai_worker.wait(15000)
            self._ai_worker = None
        self._ai_signature = ()

    def shutdown(self) -> None:
        self._stop_ai_worker()
        self._camera_service.stop_worker()

    def showEvent(self, event):
        super().showEvent(event)
        self._start_workers()

    def hideEvent(self, event):
        super().hideEvent(event)
        if not event.spontaneous():  # chuyển sang màn hình khác (không phải thu nhỏ cửa sổ)
            self.shutdown()

    @staticmethod
    def _set_stat(box: QFrame, text: str) -> None:
        box.findChildren(QLabel)[-1].setText(text)

    def _on_ai_frame(self, code: str, image: QImage, stats: dict) -> None:
        self._on_frame_ready(code, image)
        card = self.camera_cards.get(code)
        if not card:
            return
        if stats.get("confirmed_alert"):
            card.set_status("CẢNH BÁO", tone="danger")
        elif stats.get("suspect_count") or stats.get("alert_count"):
            card.set_status("NGHI VẤN", tone="warning")
        else:
            card.set_status("ONLINE", tone="success")
        card.telemetry_label.setText(
            f"AI: {stats.get('total_ducks', 0)} vịt • bất thường {stats.get('abnormal_count', 0)}")

    def _on_ai_alert(self, code: str, message: str, _evidence: str) -> None:
        QApplication.beep()
        self._set_stat(self._alert_box, str(self._camera_service.count_alerts()))
        self.alert_panel.refresh()

    def _on_ai_failed(self, code: str, message: str) -> None:
        card = self.camera_cards.get(code)
        if card:
            card.set_status("LỖI AI", tone="danger")
            card.telemetry_label.setText(message[:80])

    def _on_frame_ready(self, code: str, q_img: QImage) -> None:
        self._last_frames[code] = q_img
        if code in self.camera_cards:
            self.camera_cards[code].update_frame(q_img)
        if self.active_dialog and self.active_dialog.camera_code == code:
            self.active_dialog.update_frame(q_img)

    def _start_all(self):
        self._paused = False
        for card in self.camera_cards.values():
            card.set_status("ONLINE", tone="success")
        self._start_workers()

    def _pause_all(self):
        self._halt("TẠM DỪNG", "warning")

    def _stop_all(self):
        self._halt("ĐÃ DỪNG", "danger")
        self._last_frames.clear()
        for card in self.camera_cards.values():
            card.video_label.clear()
            card.video_label.setText("Đã dừng giám sát")

    def _halt(self, label: str, tone: str) -> None:
        self._paused = True
        self._stop_ai_worker()
        if self._camera_service.worker:
            self._camera_service.worker.paused = True
        self._set_stat(self._ai_box, "Đã dừng")
        for card in self.camera_cards.values():
            card.set_status(label, tone=tone)

    def _open_enlarged_camera(self, camera_code: str):
        dlg = CameraDetailDialog(camera_code, parent=self)
        self.active_dialog = dlg
        dlg.snapshot_btn.clicked.connect(lambda: self._take_snapshot(camera_code))
        dlg.exec()
        self.active_dialog = None

    def _take_snapshot(self, camera_code: str):
        image = self._last_frames.get(camera_code)
        if image is None:
            QMessageBox.warning(self, "Chụp ảnh", f"{camera_code} chưa có khung hình nào để chụp.")
            return
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        path = EVIDENCE_DIR / f"snapshot_{camera_code}_{dt.datetime.now():%Y%m%d_%H%M%S}.jpg"
        if image.save(str(path), "JPG", 92):
            QMessageBox.information(self, "Chụp ảnh", f"Đã lưu ảnh từ {camera_code}:\n{path}")
        else:
            QMessageBox.critical(self, "Chụp ảnh", f"Không lưu được tệp:\n{path}")

    def _toggle_ai(self, camera_code: str):
        cam = self._camera_service.get_camera(camera_code)
        if cam is None:
            return
        enabled = not cam.ai_enabled
        self._camera_service.update_camera(cam.id, ai_enabled=enabled)
        if not self._paused:
            self._start_workers()
        note = ""
        if enabled and not cam.video_file_path:
            note = "\nCamera này chưa có tệp video: hãy gán trong Quản lý Camera để AI nhận diện."
        QMessageBox.information(
            self, "Nhận diện AI", f"Đã {'BẬT' if enabled else 'TẮT'} nhận diện AI cho {camera_code}.{note}")

    def refresh(self):
        self._populate_grid()
        self.alert_panel.refresh()
        if self.isVisible():
            self._start_workers()
