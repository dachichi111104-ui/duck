"""
Dữ liệu phát lại clip theo từng cá thể: quỹ đạo khung bao và 5 tín hiệu lật ngửa của mỗi khung đã phân tích.

Quỹ đạo chỉ dùng trên máy đã phân tích video nên được lưu thành tệp JSON cạnh video (data/videos/clips),
không thêm bảng và không đẩy lên máy chủ. Phiên cũ hoặc phiên tạo ở máy khác vẫn phát lại được bằng mốc
thời gian và khung bao trung bình đã lưu trong cơ sở dữ liệu.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.config.settings import VIDEOS_DIR
from app.database.connection import session_scope
from app.database.models import AIAlert, AIAnalysisSession, AIDetectionResult
from app.utils.logger import get_logger

logger = get_logger("clip_service")

CLIPS_DIR = VIDEOS_DIR / "clips"

# Thứ tự trùng với slide "Năm tín hiệu lật ngửa" và duckai_package/tools/flip_geometry.py
SIGNALS: tuple[tuple[str, str, str], ...] = (
    ("y_rule", "Chân cao hơn thân", "Chân nằm phía trên thân (chổng lên). Thân dọc: chân sát mép trên."),
    ("span", "Hai chân dang rộng", "Khoảng cách ngang hai chân từ 1,15 lần bề rộng thân."),
    ("flank", "Chân ở hai bên thân", "Có chân ở cả hai phía trục thân và dang đủ rộng."),
    ("protrude", "Chân lòi ra mép thân", "Thân dọc/vuông: từ 2 chân có tâm nằm ngoài mép bên."),
    ("overlap", "Chân đè lên thân", "Từ 2 chân có ít nhất 60% diện tích nằm trên thân (co che bụng)."),
)
ORIENTATIONS = {"H": "Nằm ngang (H)", "V": "Nằm dọc (V)", "S": "Gần vuông (S)"}
PAD_SECONDS = 2.0  # phát thêm trước và sau đợt bất thường


@dataclass
class Clip:
    """Một đoạn video cần phát lại cho một cá thể."""
    video_path: str
    track_id: int
    start_sec: float  # đầu đợt bất thường
    end_sec: float    # cuối đợt bất thường
    frames: list[dict] = field(default_factory=list)  # {"f", "box": [x1,y1,x2,y2], "reason", "orient", "legs"}
    individual: int | None = None
    session_id: int | None = None
    max_gap: int = 12  # quá số khung này không có mẫu thì không vẽ khung bao nội suy

    @property
    def title(self) -> str:
        name = f"Cá thể #{self.individual}" if self.individual else "Cá thể"
        return f"{name} (Track #{self.track_id})"


def parse_signals(reason: str | None) -> set[str]:
    """'y_rule+flank(giữ)' -> {'y_rule', 'flank'}."""
    keys = {part.split("(")[0].strip() for part in (reason or "").split("+")}
    return keys & {key for key, _, _ in SIGNALS}


def describe_signals(reason: str | None) -> str:
    """Chuỗi ngắn cho bảng số liệu, kèm số thứ tự của tín hiệu."""
    found = parse_signals(reason)
    return ", ".join(f"{i}. {name}" for i, (key, name, _) in enumerate(SIGNALS, start=1) if key in found)


def signal_summary(clip: Clip) -> tuple[dict[str, int], int]:
    """Số khung (trong đợt bất thường) có từng tín hiệu, và tổng số khung đã phân tích trong đợt."""
    counts = {key: 0 for key, _, _ in SIGNALS}
    inside = [e for e in clip.frames if e.get("inside")]
    for entry in inside:
        for key in parse_signals(entry.get("reason")):
            counts[key] += 1
    return counts, len(inside)


def mark_inside(clip: Clip, fps: float) -> Clip:
    """Đánh dấu mẫu nào thuộc đợt bất thường (phần còn lại là đoạn đệm trước/sau)."""
    for entry in clip.frames:
        second = entry["f"] / fps if fps else 0.0
        entry["inside"] = clip.start_sec - 0.01 <= second <= clip.end_sec + 0.01
    return clip


def entry_at(clip: Clip, frame_idx: int) -> tuple[dict | None, list[float] | None]:
    """(mẫu phân tích gần nhất phía trước, khung bao nội suy) tại khung ``frame_idx``."""
    previous = following = None
    for entry in clip.frames:
        if entry["f"] <= frame_idx:
            previous = entry
        else:
            following = entry
            break
    if previous is None or frame_idx - previous["f"] > clip.max_gap:
        return None, None
    box = list(previous["box"])
    if following is not None and following["f"] - previous["f"] <= clip.max_gap:
        ratio = (frame_idx - previous["f"]) / max(1, following["f"] - previous["f"])
        box = [a + (b - a) * ratio for a, b in zip(previous["box"], following["box"])]
    return previous, box


# ------------------------------------------------------------------ lưu và đọc
def _clip_file(session_id: int) -> Path:
    return CLIPS_DIR / f"session_{session_id}.json"


def save_clips(session_id: int, video_path: str, fps: float, clips: list[dict]) -> Path:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    target = _clip_file(session_id)
    target.write_text(
        json.dumps({"video_path": video_path, "fps": fps, "clips": clips}, ensure_ascii=False),
        encoding="utf-8")
    return target


def _from_sidecar(session_id: int, track_id: int, video_path: str) -> Clip | None:
    try:
        data = json.loads(_clip_file(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # Cơ sở dữ liệu được tạo lại có thể cấp lại cùng số phiên: chỉ dùng khi đúng video
    if data.get("video_path") != video_path:
        return None
    for item in data.get("clips", []):
        if item.get("track_id") == track_id:
            fps = data.get("fps") or 25.0
            return mark_inside(Clip(
                video_path=video_path, track_id=track_id, session_id=session_id,
                individual=item.get("individual"), start_sec=item["start_sec"], end_sec=item["end_sec"],
                frames=sorted(item.get("frames", []), key=lambda e: e["f"]),
                max_gap=max(2, int(fps * 0.5))), fps)
    return None


def load_clip(session_id: int, track_id: int) -> Clip | None:
    """Đoạn clip của cá thể ``track_id`` trong phiên. None nếu phiên không có phát hiện cho cá thể đó."""
    with session_scope() as session:
        record = session.get(AIAnalysisSession, session_id)
        if record is None:
            return None
        video_path, fps = record.video_path, record.fps or 25.0
        detection = session.query(AIDetectionResult).filter(
            AIDetectionResult.session_id == session_id,
            AIDetectionResult.track_id == track_id).order_by(AIDetectionResult.timestamp).first()
        alert = session.query(AIAlert).filter(
            AIAlert.session_id == session_id, AIAlert.track_id == track_id).first()
        if detection is None and alert is None:
            return None
        start = (detection.timestamp if detection else alert.timestamp) or 0.0
        text = f"{detection.notes if detection else ''} {alert.description if alert else ''}"
        box = None
        if detection and detection.bbox_width and detection.bbox_height:
            box = [detection.bbox_x, detection.bbox_y,
                   detection.bbox_x + detection.bbox_width, detection.bbox_y + detection.bbox_height]

    clip = _from_sidecar(session_id, track_id, video_path)
    if clip is not None:
        return clip
    match = re.search(r"đến\s+([0-9]+(?:\.[0-9]+)?)s", text)
    end = float(match.group(1)) if match else start + 3.0
    frames = []
    if box:
        step = max(1, int(fps / 5))
        frames = [{"f": f, "box": box, "reason": "", "orient": "", "legs": []}
                  for f in range(int(start * fps), int(end * fps) + 1, step)]
    return mark_inside(Clip(video_path=video_path, track_id=track_id, session_id=session_id,
                            start_sec=start, end_sec=end, frames=frames, max_gap=max(2, int(fps * 0.5))), fps)
