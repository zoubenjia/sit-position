import pytest

from sit_monitor import fatigue
from sit_monitor.fatigue import FatigueTracker


@pytest.fixture
def fake_face(monkeypatch):
    state = {"ear": 0.3, "mar": 0.0, "pitch": 0.0}
    monkeypatch.setattr(fatigue, "eye_aspect_ratio", lambda lm, idx: state["ear"])
    monkeypatch.setattr(fatigue, "mouth_aspect_ratio", lambda lm: state["mar"])
    monkeypatch.setattr(fatigue, "head_pitch", lambda lm: state["pitch"])
    return state


def test_sparse_two_low_ear_samples_not_very_tired(fake_face):
    """5s 采样下相邻两帧 EAR 偏低（低头看键盘）不应判成闭眼 5s。"""
    tr = FatigueTracker()
    fake_face["ear"] = 0.12
    assert tr.update(None, 0) == "normal"
    assert tr.update(None, 5) == "normal"


def test_sparse_three_consecutive_closed_is_very_tired(fake_face):
    tr = FatigueTracker()
    fake_face["ear"] = 0.1
    levels = [tr.update(None, t) for t in (0, 5, 10)]
    assert levels[-1] == "very_tired"


def test_sparse_open_eye_breaks_streak(fake_face):
    tr = FatigueTracker()
    for t, ear in ((0, 0.1), (5, 0.1), (10, 0.3), (15, 0.1)):
        fake_face["ear"] = ear
        level = tr.update(None, t)
    assert level == "normal"


def test_dense_sampling_keeps_closed_2s_rule(fake_face):
    tr = FatigueTracker()
    fake_face["ear"] = 0.1
    t, level = 100.0, None   # 真实时间戳不会是 0（原实现把 0 当假值）
    while t <= 102.5:
        level = tr.update(None, t)
        t += 0.1
    assert level == "very_tired"
