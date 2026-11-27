from sit_monitor.alerts import (
    AlertScheduler, pick_primary, LEVEL_NOTIFY, LEVEL_NUDGE, LEVEL_VOICE,
    ESCALATE_GAP, MAX_COOLDOWN, MIN_GAP,
)


def run(sched, start, end, is_bad, step=5.0):
    fired = []
    t = start
    while t < end:
        lv = sched.posture_tick(t, is_bad)
        if lv:
            fired.append((t, lv))
        t += step
    return fired


def test_no_alert_before_bad_seconds():
    s = AlertScheduler(bad_seconds=30)
    assert run(s, 0, 30, True) == []


def test_escalates_notify_then_nudge_then_gives_up():
    s = AlertScheduler(bad_seconds=30, base_cooldown=120)
    fired = run(s, 0, 400, True)
    assert [lv for _, lv in fired] == [LEVEL_NOTIFY, LEVEL_NUDGE]
    assert fired[1][0] - fired[0][0] >= ESCALATE_GAP
    out = s.pop_outcomes()
    assert out[0]["outcome"] == "ignored"
    assert s.ignored_streak == 1


def test_voice_level_only_when_enabled():
    s = AlertScheduler(bad_seconds=30, voice_enabled=True)
    fired = run(s, 0, 400, True)
    assert [lv for _, lv in fired] == [LEVEL_NOTIFY, LEVEL_NUDGE, LEVEL_VOICE]


def test_fix_resets_and_records_response():
    s = AlertScheduler(bad_seconds=30)
    run(s, 0, 40, True)            # 30s 处首条提醒
    run(s, 40, 50, False)          # 两次 good → 改正
    out = s.pop_outcomes()
    assert out == [{"outcome": "fixed", "level": LEVEL_NOTIFY, "response_s": 15.0}]
    assert s.ignored_streak == 0


def test_backoff_doubles_on_repeated_ignore_and_caps():
    s = AlertScheduler(bad_seconds=30, base_cooldown=120)
    t = 0
    cds = []
    for _ in range(6):
        run(s, t, t + 200, True)
        cds.append(s.cooldown())
        t += 200
        run(s, t, t + 10, False)   # 片段结束（已无视，不清零退避）
        t += 10
        t += s.cooldown()          # 等到退避结束
    assert cds[:3] == [240, 480, 900]
    assert max(cds) == MAX_COOLDOWN


def test_respects_backoff_window():
    s = AlertScheduler(bad_seconds=30, base_cooldown=120)
    run(s, 0, 200, True)           # 30 通知、90 nudge、150 放弃 → 退避到 390
    run(s, 200, 210, False)
    assert run(s, 210, 390, True) == []
    assert run(s, 390, 400, True) == [(390, LEVEL_NOTIFY)]


def test_hourly_budget_shared_across_kinds():
    s = AlertScheduler(hourly_budget=2)
    assert s.allow("sit", 0)
    assert s.allow("sit", 10)
    assert not s.allow("sit", 20)
    assert s.allow("sit", 3700)


def test_min_gap_blocks_fatigue_but_not_sit():
    s = AlertScheduler()
    assert s.allow("fatigue", 0)
    assert not s.allow("fatigue", MIN_GAP - 1)
    assert s.allow("sit", 1)


def test_fatigue_yields_to_active_posture_episode():
    s = AlertScheduler(bad_seconds=30)
    run(s, 0, 40, True)
    assert not s.allow("fatigue", 200)


def test_reset_presence_drops_episode_without_outcome():
    s = AlertScheduler(bad_seconds=30)
    run(s, 0, 40, True)
    s.reset_presence()
    assert s.pop_outcomes() == []
    assert s.ignored_streak == 0


def test_snooze_suppresses():
    s = AlertScheduler(bad_seconds=30)
    for t in range(0, 300, 5):
        assert s.posture_tick(t, True, snoozed=True) is None


def test_pick_primary_by_threshold_ratio():
    p, r = pick_primary(["shoulder", "neck"], ["肩", "颈"],
                        {"shoulder": 11, "neck": 40}, {"shoulder": 10, "neck": 20})
    assert (p, r) == ("neck", "颈")
    assert pick_primary([], [], {}, {}) == (None, None)
