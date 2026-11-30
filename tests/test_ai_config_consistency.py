"""Giữ dataset_split.yaml, ngưỡng thời gian và confidence nhất quán với code thật."""
import inspect
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CFG = yaml.safe_load((ROOT / "duckai_package" / "configs" / "dataset_split.yaml").read_text(encoding="utf-8"))


def test_yaml_classes_match_model_order():
    from ultralytics import YOLO
    names = YOLO(str(ROOT / "duckai_package" / "best.pt")).names
    assert {int(k): v["name"] for k, v in CFG["classes"].items()} == dict(names)


def test_yaml_split_sums():
    raw = CFG["splits"]["raw"]
    assert sum(raw.values()) == CFG["dataset_info"]["raw_images"] == 310
    aug = CFG["splits"]["after_augmentation"]
    assert sum(aug.values()) == CFG["dataset_info"]["total_images_after_augmentation"] == 1301
    lab = CFG["splits"]["labels"]
    for cls in ("chan", "than"):
        assert sum(lab[s][cls] for s in ("train", "val", "test")) == lab["total"][cls]


def test_live_detector_defaults_match_yaml():
    from app.ai.live_detector import DuckCVDetector
    sig = inspect.signature(DuckCVDetector.__init__).parameters
    inf = CFG["inference"]
    assert sig["conf_thresh"].default == inf["conf_threshold"]
    assert sig["suspect_sec"].default == inf["temporal_rules_flip"]["suspect_seconds"]
    assert sig["alert_sec"].default == inf["temporal_rules_flip"]["alert_seconds"]


def test_offline_detector_defaults_match_yaml():
    from duckai_package.duck_detector import analyze_video
    sig = inspect.signature(analyze_video).parameters
    inf = CFG["inference"]
    assert sig["conf"].default == inf["conf_threshold"]
    assert sig["min_alert_sec"].default == inf["temporal_rules_flip"]["offline_min_alert_seconds"]


def test_geometry_defaults_match_yaml():
    from duckai_package.tools.flip_geometry import DEFAULT_CONFIG as g
    r = CFG["inference"]["geometry_rules"]
    assert (g.margin, g.span_ratio) == (r["y_rule"]["margin"], r["span"]["ratio"])
    assert (g.flank_min_offset, g.flank_span_ratio) == (r["flank"]["min_offset"], r["flank"]["span_ratio"])
    assert (g.overlap_min, g.overlap_min_legs) == (r["overlap"]["min_fraction"], r["overlap"]["min_legs"])
    assert g.orient_ratio == r["orientation"]["ratio"]
    assert g.top_zone == r["y_rule"]["top_zone"]
    assert (g.protrude_min, g.protrude_min_legs) == (r["protrude"]["min_offset"], r["protrude"]["min_legs"])


def test_view_uses_documented_thresholds():
    src = (ROOT / "app" / "ui" / "ai_monitoring" / "ai_view.py").read_text(encoding="utf-8")
    assert "conf_thresh=0.30" in src and "suspect_sec=1.0" in src and "alert_sec=2.5" in src
