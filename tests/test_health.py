from sit_monitor.health import (
    camera_failure_action,
    watchdog_action,
    CAMERA_FAIL_ALERT_THRESHOLD,
    WATCHDOG_STALE_SECONDS,
    WATCHDOG_MAX_RESTARTS,
)


# ── 相机连续失败告警：只在达到阈值且未告警过时告警一次 ──
def test_camera_alert_at_threshold():
    assert camera_failure_action(CAMERA_FAIL_ALERT_THRESHOLD, False) == "alert"


def test_camera_no_alert_below_threshold():
    assert camera_failure_action(CAMERA_FAIL_ALERT_THRESHOLD - 1, False) == "none"


def test_camera_alert_only_once():
    # 已告警过就不再重复骚扰
    assert camera_failure_action(CAMERA_FAIL_ALERT_THRESHOLD + 99, True) == "none"


def test_camera_no_alert_when_healthy():
    assert camera_failure_action(0, False) == "none"


# ── 看门狗：监控在跑却长时间无检测事件 = 僵死，自愈重启 ──
def test_watchdog_ok_when_recent_event():
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS - 1, 0) == "ok"


def test_watchdog_restart_when_stale():
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS, 0) == "restart"


def test_watchdog_ok_when_monitor_stopped_by_user():
    # 用户主动停止监控时不得擅自重启
    assert watchdog_action(False, 99999.0, 0) == "ok"


def test_watchdog_ok_when_no_data_yet():
    # 刚启动还没有任何检测事件，不算僵死
    assert watchdog_action(True, None, 0) == "ok"


def test_watchdog_gives_up_after_max_restarts():
    # 线程重启无效、且进程刚重启过（不能再重启进程）→ 只告警，避免无限重启循环
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 60, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=60.0) == "give_up"


def test_watchdog_still_restarts_below_max():
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 60, WATCHDOG_MAX_RESTARTS - 1) == "restart"


def test_watchdog_triggers_when_never_produced_events():
    """回归：监控从启动起就产不出事件时也必须触发。

    调用方须以"启动时刻"作为心跳基准（而非 None），否则最需要看门狗的
    场景（相机始终打不开、初始化卡死）反而永远不触发。
    """
    # 以启动时刻计时、已超过阈值 → 必须重启
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, 0) == "restart"


# ── 黑帧防御：相机刚重开时自动曝光未启动，帧接近全黑 ──
from sit_monitor.health import is_frame_too_dark, DARK_FRAME_THRESHOLD


def test_dark_frame_detected():
    # 实测：反复开关相机、预热不足时亮度仅 1~3，MediaPipe 必然检测不到人
    assert is_frame_too_dark(2.0) is True


def test_normal_frame_not_dark():
    # 实测：预热充分时亮度约 30~40
    assert is_frame_too_dark(35.8) is False


def test_dark_frame_threshold_boundary():
    assert is_frame_too_dark(DARK_FRAME_THRESHOLD) is False
    assert is_frame_too_dark(DARK_FRAME_THRESHOLD - 0.1) is True


# ── 放弃后不得永久躺平：冷却期过后仍要再试（实测缺口）──
from sit_monitor.health import WATCHDOG_COOLDOWN_SECONDS


def test_watchdog_retries_after_cooldown():
    """2026-08-15 实测缺口：相机 10:05 故障，看门狗快速重启 3 次后 give_up，
    但相机 10 分钟后就恢复了，监控却一直躺到 13:15 人工干预。
    达到重启上限后应转为长间隔重试，而不是永久放弃。"""
    assert watchdog_action(True, WATCHDOG_COOLDOWN_SECONDS, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=60.0) == "restart"


def test_watchdog_still_gives_up_within_cooldown():
    # 冷却期内不重启，避免快速重启循环
    assert watchdog_action(True, WATCHDOG_COOLDOWN_SECONDS - 1, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=60.0) == "give_up"


# ── 电量分级策略（带滞回，防阈值附近抖动）──
from sit_monitor.health import (
    power_mode, power_adjusted_interval,
    POWER_SAVER_ENTER, POWER_SAVER_EXIT,
    POWER_CRITICAL_ENTER, POWER_CRITICAL_EXIT,
    CRITICAL_INTERVAL_SECONDS, SAVER_BAD_INTERVAL,
)


def test_ac_power_always_normal():
    # 插电立即恢复正常，无论电量多低
    assert power_mode(5, True, "critical") == "normal"


def test_unknown_battery_stays_normal():
    # 读不到电量不得擅自降级行为
    assert power_mode(None, False, "normal") == "normal"


def test_enter_saver_at_threshold():
    assert power_mode(POWER_SAVER_ENTER, False, "normal") == "saver"


def test_normal_above_threshold():
    assert power_mode(POWER_SAVER_ENTER + 1, False, "normal") == "normal"


def test_enter_critical_at_threshold():
    assert power_mode(POWER_CRITICAL_ENTER, False, "saver") == "critical"


def test_hysteresis_stays_in_saver():
    # 已在 saver，电量回升但没到退出线 → 保持，不来回横跳
    assert power_mode(POWER_SAVER_EXIT - 1, False, "saver") == "saver"


def test_hysteresis_exits_saver_at_exit_threshold():
    assert power_mode(POWER_SAVER_EXIT, False, "saver") == "normal"


def test_hysteresis_stays_in_critical():
    assert power_mode(POWER_CRITICAL_EXIT - 1, False, "critical") == "critical"


def test_critical_recovers_to_saver_first():
    # 从 critical 回升过 critical 退出线，但仍在 saver 区间 → 降一级而非直接正常
    assert power_mode(POWER_CRITICAL_EXIT, False, "critical") == "saver"


# ── 间隔调整 ──
def test_normal_interval_unchanged():
    assert power_adjusted_interval("normal", 5.0, False) == 5.0
    assert power_adjusted_interval("normal", 2.0, True) == 2.0


def test_saver_doubles_interval():
    assert power_adjusted_interval("saver", 10.0, False) == 20.0


def test_saver_relaxes_bad_posture_interval():
    # 坏姿势时正常是 2s 加密，省电模式放宽
    assert power_adjusted_interval("saver", 2.0, True) == SAVER_BAD_INTERVAL


def test_critical_uses_fixed_low_frequency():
    assert power_adjusted_interval("critical", 2.0, True) == CRITICAL_INTERVAL_SECONDS
    assert power_adjusted_interval("critical", 10.0, False) == CRITICAL_INTERVAL_SECONDS


# ── 暂停态不得被看门狗误判为僵死（2026-10-11 实测缺陷）──
def test_watchdog_ignores_paused_monitor():
    """锁屏/深度休眠期间主循环故意不产生检测事件，看门狗必须认得这是
    预期暂停而非僵死。此前误判导致：夜间长锁屏时每 15 分钟重启一次监控
    （单次锁屏窗口内重复记录 screen_locked 达 83 次），每次重启都重新
    初始化 MediaPipe 并尝试开相机，反复开关相机还会加剧 CMIO 故障。"""
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 999, 0, paused=True) == "ok"


def test_watchdog_still_restarts_when_not_paused():
    # 非暂停态的僵死照常重启，不能因为加了 paused 参数就失效
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, 0, paused=False) == "restart"


def test_watchdog_paused_defaults_false():
    # 不传 paused 时保持原行为（向后兼容）
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, 0) == "restart"


# ── 线程重启无效时升级为重启进程（2026-10-11 实测缺口）──
from sit_monitor.health import PROCESS_RESTART_MIN_INTERVAL


def test_escalate_to_process_restart():
    """实测缺口：相机状态坏在进程级，重启监控线程无效（连重 4 轮仍 camera_error），
    而重启整个进程立刻就好。看门狗此前只能重启线程，只好干等人工介入。"""
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=None) == "restart_process"


def test_no_process_restart_storm():
    # 刚重启过进程就别再重启，否则变成重启风暴
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=60.0) == "give_up"


def test_process_restart_allowed_after_min_interval():
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, WATCHDOG_MAX_RESTARTS,
                           seconds_since_process_restart=PROCESS_RESTART_MIN_INTERVAL) == "restart_process"


def test_thread_restart_still_first():
    # 没到线程重启上限时，仍优先重启线程（代价小得多）
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 1, 0,
                           seconds_since_process_restart=None) == "restart"


def test_paused_beats_process_restart():
    # 暂停态优先：锁屏时绝不能升级到重启进程
    assert watchdog_action(True, WATCHDOG_STALE_SECONDS + 999, WATCHDOG_MAX_RESTARTS,
                           paused=True, seconds_since_process_restart=None) == "ok"


from sit_monitor.health import should_release_camera, CAMERA_KEEP_OPEN_MAX_INTERVAL


def test_short_interval_keeps_camera_open():
    # 坏姿势 2s 一轮：重开摄像头比推理贵得多，不应释放
    assert should_release_camera(2.0) is False
    assert should_release_camera(CAMERA_KEEP_OPEN_MAX_INTERVAL) is False


def test_long_interval_releases_camera():
    # 好姿势 5~10s 一轮：常开时 cameracaptured 的开销比重开还大
    assert should_release_camera(5.0) is True
    assert should_release_camera(10.0) is True
    assert should_release_camera(20.0) is True   # 省电模式 normal*2
    assert should_release_camera(60.0) is True
