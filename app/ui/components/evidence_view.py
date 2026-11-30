"""Hiển thị chi tiết một cảnh báo kèm ảnh bằng chứng (nếu còn tệp)."""
from __future__ import annotations

import re

import numpy as np
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton

from app.services.ai_analysis_service import AIAnalysisService
from app.services.evidence_service import evidence_file, read_image


def to_pixmap(frame: np.ndarray) -> QPixmap:
    rgb = np.ascontiguousarray(frame[:, :, ::-1])
    h, w, ch = rgb.shape
    return QPixmap.fromImage(QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888).copy())


def evidence_pixmap(notification) -> QPixmap | None:
    frame = None
    match = re.search(r"\[ảnh: ([^\]]+)\]", notification.message or "")
    if match:
        path = evidence_file(match.group(1))
        frame = read_image(path) if path else None
    elif notification.reference_type == "ai_session" and notification.reference_id:
        frame = AIAnalysisService().evidence_frame(notification.reference_id)
    return None if frame is None else to_pixmap(frame)


def show_notification_detail(parent, notification) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Chi tiết cảnh báo")
    dialog.setMinimumWidth(560)
    layout = QVBoxLayout(dialog)

    title = QLabel(f"<b>{notification.title}</b>")
    title.setWordWrap(True)
    layout.addWidget(title)
    created = notification.created_at
    layout.addWidget(QLabel(created.strftime("%d/%m/%Y %H:%M:%S") if created else ""))
    message = QLabel(notification.message)
    message.setWordWrap(True)
    message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(message)

    pixmap = evidence_pixmap(notification)
    image = QLabel()
    image.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if pixmap is None:
        image.setText("Không có ảnh bằng chứng cho cảnh báo này.")
    else:
        image.setPixmap(pixmap.scaled(
            640, 420, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    layout.addWidget(image, 1)

    buttons = QHBoxLayout()
    buttons.addStretch()
    close = QPushButton("Đóng")
    close.clicked.connect(dialog.accept)
    buttons.addWidget(close)
    layout.addLayout(buttons)
    dialog.exec()
