from sit_monitor.sit_timer import BREAK_SECONDS, is_away_break, update_stance_timer


def _feed(frames, timers=None):
    """依次喂 (now, stance) 帧，返回 (timers, 最后一帧的 start)。"""
    timers = {} if timers is None else timers
    start = None
    for now, stance in frames:
        timers, start = update_stance_timer(timers, stance, now)
    return timers, start


# ── 连续坐着：计时持续累积 ──
def test_first_frame_starts_timer():
    timers, start = update_stance_timer({}, "sitting", 1000.0)
    assert start == 1000.0
    assert timers == {"sitting": (1000.0, 1000.0)}


def test_continuous_sitting_accumulates():
    frames = [(1000.0 + i * 10, "sitting") for i in range(600)]  # 每 10s 一帧，100 分钟
    _, start = _feed(frames)
    assert start == 1000.0


def test_does_not_mutate_input():
    timers = {"sitting": (0.0, 10.0)}
    update_stance_timer(timers, "sitting", 20.0)
    assert timers == {"sitting": (0.0, 10.0)}


# ── 中断（锁屏 / 深度休眠 / 离开 / 重启后都表现为长时间没看到）──
def test_gap_below_break_keeps_timer():
    timers, _ = _feed([(0.0, "sitting")])
    _, start = update_stance_timer(timers, "sitting", BREAK_SECONDS - 1)
    assert start == 0.0


def test_gap_at_break_resets_timer():
    timers, _ = _feed([(0.0, "sitting")])
    _, start = update_stance_timer(timers, "sitting", BREAK_SECONDS)
    assert start == BREAK_SECONDS


def test_overnight_lock_resets_timer():
    # 复现实测：坐着直接锁屏 22:33，次日 07:03 解锁 → 旧逻辑 sit_minutes=517
    timers, _ = _feed([(0.0, "sitting"), (5.0, "sitting")])
    unlock = 30608.0
    _, start = update_stance_timer(timers, "sitting", unlock)
    assert (unlock - start) / 60 == 0


def test_custom_break_seconds():
    timers, _ = _feed([(0.0, "sitting")])
    _, start = update_stance_timer(timers, "sitting", 30.0, break_seconds=30.0)
    assert start == 30.0


# ── 站立不算久坐 ──
def test_standing_long_enough_resets_sitting():
    frames = [(float(t), "sitting") for t in range(0, 1800, 10)]          # 坐 30 分钟
    frames += [(float(t), "standing") for t in range(1800, 2400, 10)]     # 站 10 分钟
    frames += [(2400.0, "sitting")]
    _, start = _feed(frames)
    assert start == 2400.0


def test_brief_standing_flicker_keeps_sitting():
    frames = [(float(t), "sitting") for t in range(0, 600, 10)]
    frames += [(600.0, "standing"), (610.0, "sitting")]  # 膝盖可见度抖动一帧
    _, start = _feed(frames)
    assert start == 0.0


def test_standing_has_its_own_timer():
    frames = [(float(t), "sitting") for t in range(0, 1800, 10)]
    frames += [(float(t), "standing") for t in range(1800, 2400, 10)]
    _, start = _feed(frames)
    assert start == 1800.0  # 站立从站起来那刻算，不继承坐的 30 分钟


# ── away 分支的休息判定 ──
def test_away_break_by_duration():
    assert is_away_break(BREAK_SECONDS, 0)
    assert not is_away_break(BREAK_SECONDS - 1, 0)


def test_away_break_by_accum():
    assert is_away_break(10, BREAK_SECONDS)
    assert not is_away_break(10, BREAK_SECONDS - 1)
