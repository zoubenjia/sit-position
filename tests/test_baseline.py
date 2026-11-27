from types import SimpleNamespace

from sit_monitor.baseline import BaselineTracker, MIN_SAMPLES, MAX_OFFSET
from sit_monitor.posture import evaluate_posture, LEFT_EAR, RIGHT_EAR, LEFT_SHOULDER, RIGHT_SHOULDER


def feed(b, n, shoulder, head):
    for _ in range(n):
        b.add({"shoulder": shoulder, "head_tilt": head})


def test_no_offset_until_enough_samples():
    b = BaselineTracker()
    feed(b, MIN_SAMPLES - 20, -5.0, -9.0)
    assert b.offsets() == {"shoulder": 0.0, "head_tilt": 0.0}


def test_offset_is_median_and_capped():
    b = BaselineTracker()
    feed(b, MIN_SAMPLES, -5.0, -30.0)
    assert b.offsets() == {"shoulder": -5.0, "head_tilt": -MAX_OFFSET}


def test_none_values_ignored():
    b = BaselineTracker()
    feed(b, MIN_SAMPLES, None, -8.0)
    assert b.offsets()["shoulder"] == 0.0
    assert b.offsets()["head_tilt"] == -8.0


def test_persist_roundtrip(tmp_path):
    p = str(tmp_path / "baseline.json")
    b = BaselineTracker(p)
    feed(b, MIN_SAMPLES, -4.0, -8.0)
    b.save()
    assert BaselineTracker(p).offsets() == {"shoulder": -4.0, "head_tilt": -8.0}


def test_corrupt_file_falls_back(tmp_path):
    p = tmp_path / "baseline.json"
    p.write_text("{not json")
    assert BaselineTracker(str(p)).offsets() == {"shoulder": 0.0, "head_tilt": 0.0}


def _lm(ear_dy):
    pts = [SimpleNamespace(x=0.5, y=0.5, visibility=0.0) for _ in range(33)]
    pts[LEFT_SHOULDER] = SimpleNamespace(x=0.6, y=0.6, visibility=1.0)
    pts[RIGHT_SHOULDER] = SimpleNamespace(x=0.4, y=0.6, visibility=1.0)
    # 耳朵在肩膀正上方，dy 决定头歪
    pts[LEFT_EAR] = SimpleNamespace(x=0.55, y=0.3, visibility=1.0)
    pts[RIGHT_EAR] = SimpleNamespace(x=0.45, y=0.3 + ear_dy, visibility=1.0)
    return pts


def test_evaluate_posture_applies_head_offset():
    th = {"shoulder": 10, "neck": 90, "torso": 90, "head_tilt": 12}
    lm = _lm(-0.025)   # 右耳高 → 头向左歪约 -14°
    bad, details, _, problems = evaluate_posture(lm, th)
    assert "head_tilt" in problems and details["head_tilt_dir"] == -1
    bad, details, _, problems = evaluate_posture(lm, th, offsets={"head_tilt": -9.0})
    assert "head_tilt" not in problems


def test_real_bad_posture_not_absorbed():
    """端正 3 小时后真的歪头 -16°（阈值 12），基线不能被拖过去。"""
    b = BaselineTracker()
    th = {"shoulder": 10, "head_tilt": 12}
    feed_th = lambda n, h: [b.add({"shoulder": 0.0, "head_tilt": h}, th) for _ in range(n)]
    feed_th(2000, -1.0)
    feed_th(2000, -16.0)
    assert abs(b.offsets()["head_tilt"] - (-1.0)) < 0.5


def test_non_dict_json_falls_back(tmp_path):
    p = tmp_path / "baseline.json"
    p.write_text("[1, 2, 3]")
    assert BaselineTracker(str(p)).offsets() == {"shoulder": 0.0, "head_tilt": 0.0}
