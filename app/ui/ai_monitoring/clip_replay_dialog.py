"""
Phát lại đoạn video ngắn của một cá thể bị cảnh báo, kèm 5 tín hiệu lật ngửa của từng khung
và lối chuyển sang hồ sơ bệnh án thú y (biểu đồ hoạt động/tuần tự "Xem chi tiết cá thể").
"""
from __future__ import annotations

from pathlib import Path

import cv2
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy, QSlider, QVBoxLayout,
)

from app.config.constants import Roles
from app.services.clip_service import (
    ORIENTATIONS, PAD_SECONDS, SIGNALS, Clip, entry_at, parse_signals, signal_summary,
)
from app.ui.components.icons import get_icon

_OFF = "border: 1px solid #E2E8F0; border-radius: 6px; background: #F8FAFC; color: #475569; padding: 5px 8px;"
_ON = "border: 2px solid #DC2626; border-radius: 6px; background: #FEE2E2; color: #7F1D1D; padding: 4px 7px;"


class ClipReplayDialog(QDialog):
    def __init__(self, clip: Clip, current_user=None, parent=None):
        super().__init__(parent)
        self.clip = clip
        self.current_user = current_user
        self.setWindowTitle(f"Phát lại clip — {clip.title}")
        self.resize(1000, 640)

        self.cap = cv2.VideoCapture(clip.video_path)
        self.available = bool(Path(clip.video_path).is_file() and self.cap.isOpened())
        fps = self.cap.get(cv2.CAP_PROP_FPS) if self.available else 0
        self.fps = fps if 0 < fps < 1000 else 25.0
        total = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT)) if self.available else 0
        last = max(0, total - 1)
        self.first_frame = max(0, min(last, int((clip.start_sec - PAD_SECONDS) * self.fps)))
        self.last_frame = max(self.first_frame, min(last, int((clip.end_sec + PAD_SECONDS) * self.fps)))
        self.frame_idx = self.first_frame
        self.speed = 0.5
        self._next_read = -1
        self._raw = None

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        # ---- Video
        left = QVBoxLayout()
        self.header = QLabel(
            f"<b>{clip.title}</b> — đợt bất thường từ {clip.start_sec:.1f}s đến {clip.end_sec:.1f}s"
            + (f" • Phiên #{clip.session_id}" if clip.session_id else " • Giám sát trực tiếp"))
        self.header.setStyleSheet("font-size: 13px; color: #0F5132;")
        left.addWidget(self.header)
        self.screen = QLabel()
        self.screen.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.screen.setStyleSheet("background: #0B0F19; border-radius: 8px; color: #E2E8F0;")
        self.screen.setMinimumSize(560, 420)
        self.screen.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        left.addWidget(self.screen, 1)

        controls = QHBoxLayout()
        self.play_btn = QPushButton(" Tạm dừng")
        self.play_btn.setIcon(get_icon("fa5s.pause", color="#FFFFFF"))
        self.play_btn.setFixedWidth(110)
        self.play_btn.clicked.connect(self.toggle_play)
        controls.addWidget(self.play_btn)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(self.first_frame, self.last_frame)
        self.slider.actionTriggered.connect(lambda _: self.seek(self.slider.sliderPosition()))
        controls.addWidget(self.slider, 1)
        self.time_label = QLabel()
        self.time_label.setMinimumWidth(80)
        controls.addWidget(self.time_label)
        self.slow_check = QCheckBox("Chậm 0,5x")
        self.slow_check.setChecked(True)
        self.slow_check.toggled.connect(self._set_slow)
        controls.addWidget(self.slow_check)
        self.zoom_check = QCheckBox("Phóng to cá thể")
        self.zoom_check.setChecked(False)
        self.zoom_check.toggled.connect(lambda _: self._redraw())
        controls.addWidget(self.zoom_check)
        left.addLayout(controls)
        root.addLayout(left, 1)

        # ---- 5 tín hiệu
        panel = QFrame()
        panel.setObjectName("Card")
        panel.setFixedWidth(330)
        side = QVBoxLayout(panel)
        side.setContentsMargins(12, 12, 12, 12)
        side.setSpacing(6)
        side.addWidget(QLabel("<b>5 tín hiệu lật ngửa (khung đang xem)</b>"))
        self.state_label = QLabel()
        self.state_label.setWordWrap(True)
        side.addWidget(self.state_label)

        counts, total_inside = signal_summary(clip)
        self.signal_labels: dict[str, QLabel] = {}
        for index, (key, name, explain) in enumerate(SIGNALS, start=1):
            share = f"{counts[key] / total_inside:.0%}" if total_inside else "-"
            label = QLabel(
                f"<b>{index}. {name}</b> <span style='color:#64748B'>({share} số khung của đợt)</span><br>"
                f"<span style='font-size:10px'>{explain}</span>")
            label.setWordWrap(True)
            label.setStyleSheet(_OFF)
            self.signal_labels[key] = label
            side.addWidget(label)

        note = QLabel("Ô đỏ là tín hiệu đang đúng ở khung này. Chỉ cần một tín hiệu đúng thì khung được "
                      "tính là nghi lật ngửa; cảnh báo còn cần đủ thời gian và vịt nằm im.")
        note.setWordWrap(True)
        note.setStyleSheet("font-size: 10px; color: #64748B;")
        side.addWidget(note)
        side.addStretch()

        self.record_btn = QPushButton(" Tạo hồ sơ bệnh án thú y")
        self.record_btn.setIcon(get_icon("fa5s.stethoscope", color="#FFFFFF"))
        self.record_btn.clicked.connect(self.open_record_form)
        self.record_btn.setVisible(current_user is not None and current_user.role_name != Roles.STAFF)
        side.addWidget(self.record_btn)
        close_btn = QPushButton("Đóng")
        close_btn.setObjectName("SecondaryButton")
        close_btn.clicked.connect(self.accept)
        side.addWidget(close_btn)
        root.addWidget(panel)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.step)
        if self.available:
            self._show(self.frame_idx)
            self._start()
        else:
            self.screen.setText("Phiên này không còn tệp video trên máy\n(có thể được tạo ở máy khác).")
            for widget in (self.play_btn, self.slider, self.slow_check, self.zoom_check):
                widget.setEnabled(False)

    # ------------------------------------------------------------ điều khiển
    def _start(self) -> None:
        self.timer.start(max(15, int(1000 / (self.fps * self.speed))))
        self.play_btn.setText(" Tạm dừng")
        self.play_btn.setIcon(get_icon("fa5s.pause", color="#FFFFFF"))

    def pause(self) -> None:
        self.timer.stop()
        self.play_btn.setText(" Phát")
        self.play_btn.setIcon(get_icon("fa5s.play", color="#FFFFFF"))

    def toggle_play(self) -> None:
        self.pause() if self.timer.isActive() else self._start()

    def _set_slow(self, slow: bool) -> None:
        self.speed = 0.5 if slow else 1.0
        if self.timer.isActive():
            self._start()

    def seek(self, frame_idx: int) -> None:
        self._show(max(self.first_frame, min(self.last_frame, frame_idx)))

    def step(self) -> None:
        if self.slider.isSliderDown():
            return
        following = self.frame_idx + 1
        self._show(following if following <= self.last_frame else self.first_frame)  # phát lặp

    # ------------------------------------------------------------ vẽ khung
    def _show(self, frame_idx: int) -> None:
        if frame_idx != self._next_read:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ok, frame = self.cap.read()
        if not ok:
            self.pause()
            return
        self._next_read = frame_idx + 1
        self.frame_idx = frame_idx
        self._raw = frame
        self.slider.setValue(frame_idx)
        self.time_label.setText(f"{frame_idx / self.fps:5.1f}s")
        self._redraw()

    def _redraw(self) -> None:
        if self._raw is None:
            return
        frame = self._raw.copy()
        entry, box = entry_at(self.clip, self.frame_idx)
        inside = self.clip.start_sec <= self.frame_idx / self.fps <= self.clip.end_sec
        active = parse_signals(entry.get("reason")) if entry else set()
        thick = max(2, max(frame.shape[:2]) // 300)
        if box:
            x1, y1, x2, y2 = (int(v) for v in box)
            color = (0, 0, 230) if inside else (0, 190, 255)
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, thick + 1)
            for leg in entry.get("legs", []):
                cv2.rectangle(frame, (int(leg[0]), int(leg[1])), (int(leg[2]), int(leg[3])), (0, 140, 255), thick)
            # Trục thân: giúp nhìn ra chân nằm trên, hai bên hay lòi ra mép
            cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
            cv2.line(frame, (cx, y1), (cx, y2), (255, 255, 255), 1)
            cv2.line(frame, (x1, cy), (x2, cy), (255, 255, 255), 1)
            if self.zoom_check.isChecked():
                frame = self._crop(frame, box)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        image = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        self.screen.setPixmap(QPixmap.fromImage(image).scaled(
            max(10, self.screen.width() - 4), max(10, self.screen.height() - 4),
            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

        phase = "TRONG đợt bất thường (khung đỏ)" if inside else "Đoạn đệm trước/sau đợt (khung vàng)"
        if entry and entry.get("orient"):
            legs = len(entry.get("legs", []))
            detail = f"Hướng thân: {ORIENTATIONS.get(entry['orient'], entry['orient'])} • Số chân ghép được: {legs}"
        elif entry:
            detail = "Phiên này chỉ còn khung bao trung bình, không có tín hiệu từng khung."
        else:
            detail = "Khung này không có mẫu phân tích cho cá thể."
        self.state_label.setText(f"{phase}<br>{detail}")
        for key, label in self.signal_labels.items():
            label.setStyleSheet(_ON if key in active else _OFF)

    @staticmethod
    def _crop(frame, box):
        h, w = frame.shape[:2]
        side = int(max(box[2] - box[0], box[3] - box[1]) * 2.2)
        cw, ch = min(w, max(side, 160)), min(h, max(side, 160))
        x = int(max(0, min(w - cw, (box[0] + box[2]) / 2 - cw / 2)))
        y = int(max(0, min(h - ch, (box[1] + box[3]) / 2 - ch / 2)))
        return frame[y:y + ch, x:x + cw].copy()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._redraw()

    # ------------------------------------------------------------ bệnh án
    def record_prefill(self) -> str:
        counts, total = signal_summary(self.clip)
        found = [name for key, name, _ in SIGNALS if counts[key]]
        text = (f"AI: {self.clip.title} có dấu hiệu lật ngửa/bất động bất thường từ {self.clip.start_sec:.1f}s "
                f"đến {self.clip.end_sec:.1f}s trong video {Path(self.clip.video_path).name}.")
        if found:
            text += " Tín hiệu: " + ", ".join(found) + "."
        return text

    def build_record_dialog(self):
        """Biểu mẫu bệnh án điền sẵn; dùng lại bệnh án nháp của phiên nếu AI đã mở để không tạo trùng."""
        from app.services.ai_analysis_service import AIAnalysisService
        from app.ui.veterinary.veterinary_record_dialog import VeterinaryRecordDialog

        service = AIAnalysisService()
        draft = service.find_vet_draft(self.clip.session_id) if self.clip.session_id else None
        note = self.record_prefill()
        dialog = VeterinaryRecordDialog(self.current_user, record=draft, parent=self)
        if draft is not None:
            existing = dialog.symptoms_input.toPlainText()
            if self.clip.title not in existing:
                dialog.symptoms_input.setPlainText(f"{existing}\n{note}".strip()[:500])
            return dialog
        record = service.get_session(self.clip.session_id) if self.clip.session_id else None
        if record is not None and record.flock_id:
            index = dialog.flock_combo.findData(record.flock_id)
            if index >= 0:
                dialog.flock_combo.setCurrentIndex(index)
        disease = dialog.disease_combo.findText("Lật ngửa")
        if disease >= 0:
            dialog.disease_combo.setCurrentIndex(disease)
        dialog.animal_ref_input.setText(self.clip.title)
        dialog.symptoms_input.setPlainText(note[:500])
        dialog.diagnosis_input.setPlainText("Nghi vấn lật ngửa (chờ bác sĩ thú y xác nhận)")
        dialog.treatment_input.setPlainText("Cách ly theo dõi cá thể nghi vấn, kiểm tra trực tiếp.")
        return dialog

    def open_record_form(self) -> None:
        self.pause()
        if self.current_user.role_name == Roles.STAFF:
            QMessageBox.information(self, "Bệnh án thú y", "Bệnh án do bác sĩ thú y phụ trách.")
            return
        self.build_record_dialog().exec()

    def done(self, result: int) -> None:
        self.timer.stop()
        self.cap.release()
        super().done(result)
