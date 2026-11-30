"""Kiểm thử công cụ báo cáo theo hướng thân (không cần model: dùng khung giả lập)."""
from duckai_package.tools.orientation_report import score_points, summarize

W, H = 1000, 1000
V_BODY = (100.0, 100.0, 300.0, 400.0)   # dọc
H_BODY = (500.0, 500.0, 900.0, 700.0)   # ngang
FRAME = {
    "video": "a.mp4", "time_s": 1.0, "w": W, "h": H,
    "bodies": [(V_BODY, 0.9), (H_BODY, 0.9)],
    "legs": [
        ((40.0, 250.0, 90.0, 330.0), 0.8), ((30.0, 300.0, 85.0, 380.0), 0.8),   # 2 chân lòi bên trái thân dọc -> protrude
        ((650.0, 680.0, 700.0, 760.0), 0.8),                                      # 1 chân dưới thân ngang -> bình thường
        ((700.0, 720.0, 740.0, 790.0), 0.25),                                     # chân conf thấp
    ],
}


def test_summarize_by_orientation():
    s = summarize([FRAME])
    assert s["V"]["n"] == 1 and s["V"]["flipped"] == 1 and s["V"]["protrude"] == 1
    assert s["H"]["n"] == 1 and s["H"].get("flipped", 0) == 0


def test_leg_conf_changes_leg_count():
    from duckai_package.tools.orientation_report import _verdicts
    from duckai_package.tools.flip_geometry import FlipGeometryConfig
    cfg = FlipGeometryConfig()
    n_hi = {tuple(b): v.num_chans for b, v in _verdicts(FRAME, 0.30, cfg)}[H_BODY]
    n_lo = {tuple(b): v.num_chans for b, v in _verdicts(FRAME, 0.20, cfg)}[H_BODY]
    assert (n_hi, n_lo) == (1, 2)


def test_score_points_confusion_by_orientation():
    labels = [
        {"video": "a.mp4", "time_s": 1.0, "x": 0.2, "y": 0.25, "label": 1},  # thân dọc, lật thật  -> TP
        {"video": "a.mp4", "time_s": 1.0, "x": 0.7, "y": 0.6, "label": 1},   # thân ngang, lật thật -> FN
        {"video": "a.mp4", "time_s": 1.0, "x": 0.8, "y": 0.55, "label": 0},  # thân ngang bình thường -> TN
        {"video": "a.mp4", "time_s": 9.0, "x": 0.2, "y": 0.25, "label": 1},  # quá xa khung đã lấy mẫu -> unmatched
        {"video": "a.mp4", "time_s": 1.0, "x": 0.95, "y": 0.05, "label": 0}, # không trong thân nào -> unmatched
    ]
    sc = score_points([FRAME], labels)
    assert sc["unmatched"] == 2
    assert sc["V"]["TP"] == 1 and sc["V"]["recall"] == 1.0
    assert sc["H"]["FN"] == 1 and sc["H"]["TN"] == 1 and sc["H"]["recall"] == 0.0
    assert sc["ALL"]["TP"] == 1 and sc["ALL"]["FN"] == 1
