"""用真实 posture.jsonl 回放：旧提醒规则 vs 新调度器+个人基线，每天各会发多少条。

只读日志，不写任何文件（基线不落盘）。用户姿势按日志原样走，不模拟「看到提醒后改正」，
所以新规则的数字是上限估计（实际改正后会更少）。

用法：python scripts/replay_alerts.py <logs目录> [--stage 2] [--bad-seconds 15] [--cooldown 15]
"""

import argparse
import collections
import glob
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sit_monitor.alerts import AlertScheduler, LEVEL_NOTIFY, LEVEL_NUDGE  # noqa: E402
from sit_monitor.baseline import BaselineTracker  # noqa: E402
from sit_monitor.progression import STAGE_TABLE  # noqa: E402

GAP_RESET = 60.0   # 两帧间隔超过此值视为离开/锁屏


def load_frames(log_dir):
    files = sorted(glob.glob(os.path.join(log_dir, "posture.jsonl*")),
                   key=lambda p: -int(p.rsplit(".", 1)[1]) if p[-1].isdigit() else 0)
    frames = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("event") in ("good", "bad"):
                    e["t"] = datetime.fromisoformat(e["ts"]).timestamp()
                    frames.append(e)
    frames.sort(key=lambda e: e["t"])
    return frames


def signed(e, k):
    v = e.get(k)
    return None if v is None else v * (e.get(k + "_dir") or 1)


def is_bad(e, th, offsets):
    sh, ht = signed(e, "shoulder"), signed(e, "head_tilt")
    if sh is not None and abs(sh - offsets.get("shoulder", 0)) > th["shoulder"]:
        return True
    if ht is not None and abs(ht - offsets.get("head_tilt", 0)) > th["head_tilt"]:
        return True
    if e.get("neck") is not None and e["neck"] > th["neck"]:
        return True
    if e.get("torso") is not None and e["torso"] > th["torso"]:
        return True
    return False


def replay(frames, th, bad_seconds, cooldown):
    days = collections.defaultdict(collections.Counter)
    # 旧规则
    bad_start, last = None, 0.0
    prev_t = None
    for e in frames:
        d = e["ts"][:10]
        if prev_t is not None and e["t"] - prev_t > GAP_RESET:
            bad_start = None
        prev_t = e["t"]
        if is_bad(e, th, {}):
            days[d]["old_bad_frames"] += 1
            bad_start = bad_start or e["t"]
            if e["t"] - bad_start >= bad_seconds and e["t"] - last >= cooldown:
                days[d]["old_alerts"] += 1
                last = e["t"]
                bad_start = e["t"]
        else:
            bad_start = None
        days[d]["frames"] += 1
    # 新规则
    sched = AlertScheduler(bad_seconds=bad_seconds, base_cooldown=max(cooldown, 120))
    base = BaselineTracker(None)
    prev_t = None
    for e in frames:
        d = e["ts"][:10]
        if prev_t is not None and e["t"] - prev_t > GAP_RESET:
            sched.reset_presence()
        prev_t = e["t"]
        base.add({"shoulder": signed(e, "shoulder"), "head_tilt": signed(e, "head_tilt")}, th)
        bad = is_bad(e, th, base.offsets())
        if bad:
            days[d]["new_bad_frames"] += 1
        lv = sched.posture_tick(e["t"], bad)
        if lv == LEVEL_NOTIFY:
            days[d]["new_notify"] += 1
        elif lv == LEVEL_NUDGE:
            days[d]["new_nudge"] += 1
        for o in sched.pop_outcomes():
            days[d]["new_" + o["outcome"]] += 1
    return days, base.offsets()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log_dir")
    ap.add_argument("--stage", type=int, default=2)
    ap.add_argument("--bad-seconds", type=int, default=15)
    ap.add_argument("--cooldown", type=int, default=15)
    ap.add_argument("--since", default="")
    a = ap.parse_args()
    th = STAGE_TABLE[a.stage - 1]
    frames = [f for f in load_frames(a.log_dir) if f["ts"] >= a.since]
    days, offsets = replay(frames, th, a.bad_seconds, a.cooldown)
    print(f"阈值 阶段{a.stage}: {th}；bad_seconds={a.bad_seconds} cooldown={a.cooldown}")
    print(f"最终基线偏移: {offsets}")
    hdr = ("日期", "帧数", "旧坏帧%", "新坏帧%", "旧提醒", "新通知", "新边缘", "改正", "无视")
    print("{:<11}{:>6}{:>8}{:>8}{:>7}{:>7}{:>7}{:>6}{:>6}".format(*hdr))
    tot = collections.Counter()
    for d in sorted(days):
        c = days[d]
        tot.update(c)
        n = c["frames"] or 1
        print("{:<11}{:>6}{:>7.0%}{:>8.0%}{:>7}{:>7}{:>7}{:>6}{:>6}".format(
            d, c["frames"], c["old_bad_frames"] / n, c["new_bad_frames"] / n,
            c["old_alerts"], c["new_notify"], c["new_nudge"], c["new_fixed"], c["new_ignored"]))
    n = tot["frames"] or 1
    print("{:<11}{:>6}{:>7.0%}{:>8.0%}{:>7}{:>7}{:>7}{:>6}{:>6}".format(
        "合计", tot["frames"], tot["old_bad_frames"] / n, tot["new_bad_frames"] / n,
        tot["old_alerts"], tot["new_notify"], tot["new_nudge"], tot["new_fixed"], tot["new_ignored"]))


if __name__ == "__main__":
    main()
