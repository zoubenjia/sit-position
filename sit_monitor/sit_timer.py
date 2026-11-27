"""久坐/久站计时（纯逻辑，可单测）。

计时含义：「当前姿态（坐/站）连续保持了多久」。sit_alert / stand_alert 都基于它。

旧实现只在 away 分支里连续离开 ≥60s 才清零，锁屏、深度休眠两条路径
都 `continue` 跳过了 away 分支——坐着直接锁屏走人、过夜回来解锁，
计时会把整晚算成"坐着"（实测 sit_minutes 517 → 一解锁就 sit_alert）。

新做法不依赖走哪条路径：按姿态记录「计时起点 + 最后一次看到该姿态的时刻」，
同一姿态两次被看到的间隔 ≥ BREAK_SECONDS（离开、锁屏、深度休眠、
站起来干别的、进程重启都一样）就视为休息过，从当前时刻重新计时。

站立不算久坐：坐/站各自独立计时。站着时坐姿计时不推进"最后看到"，
站满 BREAK_SECONDS 再坐下即重新计坐时；偶发一两帧误判为站立（膝盖
可见度抖动）间隔远小于门槛，不会打断坐姿计时。
"""

# 参数（与 idle.py 一致，本期为模块常量，未提为 Settings）。
BREAK_SECONDS = 120.0   # 某姿态中断达此时长＝休息过，该姿态计时清零


def update_stance_timer(timers, stance, now, break_seconds=BREAK_SECONDS):
    """看到一帧「人在、姿态为 stance」时更新计时。

    timers: {stance: (start_ts, last_seen_ts)}；不修改入参。
    stance: "sitting" / "standing"
    now:    当前时间戳（秒）

    返回 (new_timers, start_ts)：start_ts 为该姿态本轮计时起点，
    当前姿态已持续秒数 = now - start_ts。
    """
    new_timers = dict(timers)
    entry = timers.get(stance)
    if entry is None or (now - entry[1]) >= break_seconds:
        start = now
    else:
        start = entry[0]
    new_timers[stance] = (start, now)
    return new_timers, start


def is_away_break(away_duration, away_accum, break_seconds=BREAK_SECONDS):
    """away 分支内判断是否已离开足够久、应清零全部计时。

    away_duration: 本次离开起点至今秒数
    away_accum:    累计离开秒数（容忍中途偶发误检到人）
    """
    return away_duration >= break_seconds or away_accum >= break_seconds
