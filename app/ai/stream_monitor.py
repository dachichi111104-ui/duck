"""
Giám sát nhiều nguồn video bằng MODEL THẬT trong một luồng nền.

Mỗi nguồn có một bộ nhận diện riêng (trạng thái tracker không được dùng chung). Video được lấy mẫu
khoảng ``TARGET_FPS`` khung/giây và phát lặp để mô phỏng camera khi trang trại chưa có camera IP.
Cảnh báo chỉ phát khi một nguồn có vịt ở mức CẢNH BÁO liên tục từ ``MIN_CONSECUTIVE`` khung trở lên.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtGui import QImage

from app.config.settings import BASE_DIR, EVIDENCE_DIR
from app.utils.logger import get_logger

logger = get_logger("stream_monitor")

TARGET_FPS = 5.0
MIN_CONSECUTIVE = 5
ALERT_COOLDOWN_SEC = 60.0
DISPLAY_MAX_WIDTH = 640


@dataclass
class StreamSource:
    source_id: str
    name: str
    video_path: str


class ConsecutiveAlertFilter:
    """Chỉ báo khi tín hiệu đúng liên tục đủ số khung, và không lặp lại trong thời gian chờ."""

    def __init__(self, min_consecutive: int = MIN_CONSECUTIVE, cooldown_sec: float = ALERT_COOLDOWN_SEC):
        self.min_consecutive = min_consecutive
        self.cooldown_sec = cooldown_sec
        self.count = 0
        self.last_fired: float | None = None

    @property
    def active(self) -> bool:
        return self.count >= self.min_consecutive

    def update(self, present: bool, now: float) -> bool:
        """Trả về True đúng vào lúc cần phát một cảnh báo mới."""
        self.count = self.count + 1 if present else 0
        if not self.active:
            return False
        if self.last_fired is not None and now - self.last_fired < self.cooldown_sec:
            return False
        self.last_fired = now
        return True


class StreamMonitorWorker(QThread):
    frame_ready = pyqtSignal(str, QImage, dict)   # source_id, khung đã vẽ, số liệu
    alert_raised = pyqtSignal(str, str, str)      # source_id, nội dung, đường dẫn ảnh bằng chứng
    source_failed = pyqtSignal(str, str)          # source_id, lỗi

    def __init__(self, sources: list[StreamSource], conf_thresh: float = 0.30,
                 raise_alerts: bool = True, parent=None):
        super().__init__(parent)
        self._sources = list(sources)
        self._conf = conf_thresh
        self._raise_alerts = raise_alerts
        self._running = True

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        channels = []
        for source in self._sources:
            if not self._running:
                break
            try:
                channels.append(self._open_channel(source))
            except Exception as exc:
                logger.warning("Cannot open source %s: %s", source.source_id, exc)
                self.source_failed.emit(source.source_id, str(exc))

        try:
            while self._running and channels:
                started = time.monotonic()
                for channel in list(channels):
                    if not self._running:
                        break
                    try:
                        self._step(channel)
                    except Exception as exc:
                        logger.exception("Stream %s failed", channel["source"].source_id)
                        self.source_failed.emit(channel["source"].source_id, str(exc))
                        channel["cap"].release()
                        channels.remove(channel)
                # Không phát nhanh hơn thời gian thực
                wait = 1.0 / TARGET_FPS - (time.monotonic() - started)
                if wait > 0:
                    self.msleep(int(wait * 1000))
        finally:
            for channel in channels:
                channel["cap"].release()

    def _open_channel(self, source: StreamSource) -> dict:
        from app.ai.live_detector import DuckCVDetector

        cap = cv2.VideoCapture(source.video_path)
        if not cap.isOpened():
            raise OSError(f"Không mở được video: {Path(source.video_path).name}")
        fps = cap.get(cv2.CAP_PROP_FPS)
        fps = fps if 0 < fps < 1000 else 25.0
        stride = max(1, int(round(fps / TARGET_FPS)))
        effective_fps = fps / stride
        detector = DuckCVDetector(
            model_path=BASE_DIR / "duckai_package" / "best.pt",
            tracker_config=BASE_DIR / "duckai_package" / "configs" / "duck_botsort.yaml",
            conf_thresh=self._conf,
            window_frames=max(5, int(round(effective_fps * 1.5))),
            leg_hold_frames=max(1, int(round(effective_fps * 0.6))),
        )
        return {
            "source": source, "cap": cap, "detector": detector, "stride": stride,
            "fps": effective_fps, "index": 0, "filter": ConsecutiveAlertFilter(),
        }

    def _step(self, channel: dict) -> None:
        cap = channel["cap"]
        ok, frame = cap.read()
        if not ok:  # hết video: phát lại từ đầu
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            channel["detector"].reset()
            channel["index"] = 0
            channel["filter"].count = 0
            ok, frame = cap.read()
            if not ok:
                raise OSError("Không đọc được khung hình từ video")
        for _ in range(channel["stride"] - 1):
            cap.grab()

        annotated, stats = channel["detector"].process_frame(frame, channel["index"], channel["fps"])
        channel["index"] += 1

        source = channel["source"]
        fired = channel["filter"].update(stats.get("alert_count", 0) > 0, time.monotonic())
        stats["confirmed_alert"] = channel["filter"].active
        if fired and self._raise_alerts:
            self._publish_alert(source, annotated, stats)

        height, width = annotated.shape[:2]
        if width > DISPLAY_MAX_WIDTH:
            annotated = cv2.resize(annotated, (DISPLAY_MAX_WIDTH, int(height * DISPLAY_MAX_WIDTH / width)))
        rgb = cv2.cvtColor(annotated, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        image = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
        self.frame_ready.emit(source.source_id, image, stats)

    def _publish_alert(self, source: StreamSource, frame, stats: dict) -> None:
        from app.services.alert_service import AlertService
        from app.services.evidence_service import save_jpeg

        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = EVIDENCE_DIR / f"live_{source.source_id}_{stamp}.jpg"
        message = (
            f"{source.name}: {stats.get('alert_count', 0)} vịt nghi lật ngửa liên tục "
            f"(video {Path(source.video_path).name})."
        )
        try:
            save_jpeg(path, frame)
        except OSError as exc:
            logger.warning("Cannot save evidence: %s", exc)
            path = None
        try:
            AlertService().raise_live_alert(source.source_id, message, path.name if path else None)
        except Exception:
            logger.exception("Cannot store live alert")
        self.alert_raised.emit(source.source_id, message, str(path or ""))
