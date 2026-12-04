"""Phát lại clip từng cá thể: quỹ đạo, 5 tín hiệu, hộp thoại phát lại và chuyển sang bệnh án."""
from __future__ import annotations

import cv2
import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication

from app.database.connection import session_scope
from app.database.models import AIDetectionResult, VeterinaryRecord
from app.database.seed import seed_database
from app.services import clip_service
from app.services.auth_service import AuthService
from app.services.flock_service import FlockService
from duckai_package.duck_detector import _alert_trajectory


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _video(path, frames: int = 120) -> str:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (160, 120))
    for index in range(frames):
        writer.write(np.full((120, 160, 3), index % 255, dtype=np.uint8))
    writer.release()
    return str(path)


def _entry(frame: int, x: int, reason: str = ""):
    return {"f": frame, "box": [x, 40, x + 40, 80], "reason": reason, "orient": "H", "legs": [[x, 20, x + 8, 40]]}


def _analyse(tmp_path, monkeypatch, flock_id=None):
    """Phiên có 1 cá thể bị cảnh báo từ giây 3 đến giây 6, mô hình được thay bằng kết quả dựng sẵn."""
    import duckai_package.duck_detector as detector
    from app.ai.video_processor import extract_metadata
    from app.services.ai_analysis_service import AIAnalysisService

    trajectory = [_entry(f, 50, "y_rule+flank" if f >= 30 else "") for f in range(10, 81, 2)]
    raw = {
        "alerts": [{"track_id": 7, "individual_index": 1, "start_time_sec": 3.0, "end_time_sec": 6.0,
                    "duration_sec": 3.0, "start_frame": 30, "end_frame": 60, "confidence": 0.8,
                    "cx": 70.0, "cy": 60.0, "w": 40.0, "h": 40.0, "trajectory": trajectory}],
        "fps": 10.0, "total_frames": 120, "duration_sec": 12.0, "max_ducks_in_frame": 2, "mean_confidence": 0.7,
    }
    monkeypatch.setattr(detector, "analyze_video", lambda **_kwargs: raw)
    path = _video(tmp_path / "clip.mp4")
    service = AIAnalysisService()
    return service, service.run_analysis("tester", path, extract_metadata(path), flock_id=flock_id)


def test_signals_are_parsed_and_numbered_like_the_slide():
    assert clip_service.parse_signals("y_rule+overlap(giữ)") == {"y_rule", "overlap"}
    assert clip_service.parse_signals("") == set()
    assert clip_service.describe_signals("overlap+flank") == "3. Chân ở hai bên thân, 5. Chân đè lên thân"
    assert [key for key, _, _ in clip_service.SIGNALS] == ["y_rule", "span", "flank", "protrude", "overlap"]


def test_trajectory_covers_padding_and_merged_track_ids():
    log = {1: [_entry(f, 10) for f in range(0, 50, 5)], 2: [_entry(f, 12) for f in range(50, 120, 5)]}
    alert = {"track_id": 1, "merged_track_ids": [1, 2], "start_frame": 30, "end_frame": 60, "cx": 30, "cy": 60}
    frames = [e["f"] for e in _alert_trajectory(alert, log, pad_frames=20)]
    assert frames == list(range(10, 81, 5))


def test_box_is_interpolated_between_samples_only_within_gap():
    clip = clip_service.Clip(video_path="x.mp4", track_id=1, start_sec=0, end_sec=1,
                             frames=[_entry(0, 10), _entry(4, 30), _entry(40, 90)], max_gap=5)
    assert clip_service.entry_at(clip, 2)[1][0] == pytest.approx(20)
    assert clip_service.entry_at(clip, 20) == (None, None)


def test_saved_session_can_be_replayed_with_per_frame_signals(tmp_path, monkeypatch):
    _service, saved = _analyse(tmp_path, monkeypatch)
    with session_scope() as session:
        detection = session.query(AIDetectionResult).one()
        assert (detection.bbox_x, detection.bbox_y, detection.bbox_width, detection.bbox_height) == (50, 40, 40, 40)
    clip = clip_service.load_clip(saved.id, 7)
    assert (clip.start_sec, clip.end_sec, clip.individual) == (3.0, 6.0, 1)
    counts, total = clip_service.signal_summary(clip)
    assert total == 16 and counts["y_rule"] == 16 and counts["flank"] == 16 and counts["span"] == 0
    assert clip_service.load_clip(saved.id, 999) is None


def test_replay_falls_back_to_database_without_matching_clip_file(tmp_path, monkeypatch):
    _service, saved = _analyse(tmp_path, monkeypatch)
    # Tệp quỹ đạo của một video khác (ví dụ cơ sở dữ liệu tạo lại, trùng số phiên) không được dùng
    clip_service.save_clips(saved.id, "video-khac.mp4", 10.0, [])
    clip = clip_service.load_clip(saved.id, 7)
    assert (clip.start_sec, clip.end_sec) == (3.0, 6.0)
    assert clip.frames and clip.frames[0]["box"] == [50, 40, 90, 80]
    assert clip_service.signal_summary(clip)[0] == {key: 0 for key, _, _ in clip_service.SIGNALS}


def test_replay_dialog_highlights_signals_and_prefills_record(qapp, tmp_path, monkeypatch):
    from app.ui.ai_monitoring.track_detail_dialog import TrackDetailDialog

    seed_database()
    vet = AuthService().login("vet", "vet123")
    _service, saved = _analyse(tmp_path, monkeypatch)
    table = TrackDetailDialog(session_id=saved.id, current_user=vet)
    dialog = table.build_replay(0)
    assert dialog.available and (dialog.first_frame, dialog.last_frame) == (10, 80)
    dialog.pause()
    dialog.seek(40)
    assert "#FEE2E2" in dialog.signal_labels["flank"].styleSheet()
    assert "#FEE2E2" not in dialog.signal_labels["overlap"].styleSheet()
    assert "TRONG đợt" in dialog.state_label.text()
    dialog.seek(12)
    assert "#FEE2E2" not in dialog.signal_labels["flank"].styleSheet()

    form = dialog.build_record_dialog()
    assert form.animal_ref_input.text() == "Cá thể #1 (Track #7)"
    assert "3.0s" in form.symptoms_input.toPlainText() and "Chân cao hơn thân" in form.symptoms_input.toPlainText()
    dialog.accept()


def test_replay_reuses_ai_vet_draft_instead_of_creating_another(qapp, tmp_path, monkeypatch):
    from app.ui.ai_monitoring.track_detail_dialog import TrackDetailDialog

    seed_database()
    vet = AuthService().login("vet", "vet123")
    service, saved = _analyse(tmp_path, monkeypatch, flock_id=FlockService().list_flocks()[0].id)
    draft = service.find_vet_draft(saved.id)
    table = TrackDetailDialog(session_id=saved.id, current_user=vet)  # giữ tham chiếu: hộp thoại con bị huỷ theo cha
    dialog = table.build_replay(0)
    form = dialog.build_record_dialog()
    assert form.record.id == draft.id and "Cá thể #1 (Track #7)" in form.symptoms_input.toPlainText()
    with session_scope() as session:
        assert session.query(VeterinaryRecord).filter_by(source="AI_ANALYSIS").count() == 1
    dialog.accept()


def test_staff_can_watch_clip_but_not_open_medical_record(qapp, tmp_path, monkeypatch):
    from app.ui.ai_monitoring.track_detail_dialog import TrackDetailDialog

    seed_database()
    staff = AuthService().login("staff", "staff123")
    _service, saved = _analyse(tmp_path, monkeypatch)
    table = TrackDetailDialog(session_id=saved.id, current_user=staff)  # giữ tham chiếu: hộp thoại con bị huỷ theo cha
    dialog = table.build_replay(0)
    assert dialog.available and dialog.record_btn.isHidden()
    dialog.accept()


def test_live_monitoring_row_can_be_replayed(tmp_path):
    from app.ui.ai_monitoring.ai_view import AIMonitoringView

    class View:
        _selected_video_path = _video(tmp_path / "live.mp4")
        fps = 10.0
        _live_log = {3: {f: dict(_entry(f, 20), level="ALERT" if 30 <= f <= 50 else "NORMAL") for f in range(60)}}

    clip = AIMonitoringView._build_live_clip(View(), 3)
    assert (clip.start_sec, clip.end_sec, clip.session_id) == (3.0, 5.0, None)
    assert sum(e["inside"] for e in clip.frames) == 21
    assert AIMonitoringView._build_live_clip(View(), 99) is None
