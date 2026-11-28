from types import SimpleNamespace

import pytest

tray = pytest.importorskip("sit_monitor.tray")


def _symbol(state, **details):
    fake = SimpleNamespace(settings=SimpleNamespace(sit_max_minutes=45))
    return tray.TrayApp._icon_symbol(fake, state, details)


def test_posture_problem_beats_sit_too_long():
    """坐满 45 分钟后图标仍要跟着姿势变，不能固定成时钟。"""
    assert _symbol("bad", sit_minutes=63, problems=["neck"]) == "arrow_up"


def test_clock_when_good_but_sat_too_long():
    assert _symbol("good", sit_minutes=63, problems=[]) == "clock"
    assert _symbol("good", sit_minutes=10, problems=[]) == "good"


def test_fatigue_and_away_unchanged():
    assert _symbol("bad", sit_minutes=63, problems=["neck"],
                   fatigue={"level": "tired"}) == "moon"
    assert _symbol("away", sit_minutes=63) == "gray"
