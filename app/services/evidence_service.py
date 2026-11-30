"""Ảnh bằng chứng: lưu khung hình và lấy lại khung hình ứng với một cảnh báo AI."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from app.config.settings import EVIDENCE_DIR, VIDEOS_DIR


def save_jpeg(path: Path, frame: np.ndarray) -> Path:
    """Lưu ảnh JPEG, hỗ trợ đường dẫn có dấu; báo lỗi nếu thất bại."""
    ok, buffer = cv2.imencode(".jpg", frame)
    if not ok:
        raise OSError("Không mã hóa được ảnh JPEG")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(buffer.tobytes())
    return path


def read_image(path: Path) -> np.ndarray | None:
    try:
        return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    except (OSError, cv2.error):
        return None


def annotated_video_for(video_path: str) -> Path:
    return VIDEOS_DIR / f"_annotated_{Path(video_path).stem}.mp4"


def frame_at(video_path: str, second: float) -> np.ndarray | None:
    """
    Khung hình tại giây ``second``: ưu tiên video đã vẽ khung nhận diện, không có thì dùng video gốc.
    Trả về None nếu không còn tệp nào đọc được.
    """
    if not video_path:
        return None
    for candidate in (annotated_video_for(video_path), Path(video_path)):
        if not candidate.is_file():
            continue
        cap = cv2.VideoCapture(str(candidate))
        try:
            if not cap.isOpened():
                continue
            fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            index = int(round(max(second, 0.0) * fps))
            if total > 0:
                index = min(index, total - 1)
            cap.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = cap.read()
            if ok:
                return frame
        finally:
            cap.release()
    return None


def evidence_file(name: str | None) -> Path | None:
    """Đường dẫn ảnh trong thư mục bằng chứng (chỉ nhận tên tệp, không nhận đường dẫn tùy ý)."""
    if not name:
        return None
    path = EVIDENCE_DIR / Path(name).name
    return path if path.is_file() else None
