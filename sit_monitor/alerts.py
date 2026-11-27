"""提醒调度：分级升级 + 忽略退避 + 每小时预算 + 结果追踪（纯逻辑，可单测）。

旧逻辑是「坏姿势满 bad_seconds 且距上次 ≥cooldown 就弹」，实测 cooldown=15 时
每天 ~300 条、间隔中位 17 秒 → 用户学会无视。新逻辑：

- 一次「坏姿势片段」内逐级升级：通知 → 屏幕边缘提示(nudge) → 语音(可选)；
  每级之间给 ESCALATE_GAP 秒改正机会。
- 改正（连续 RECOVER_TICKS 次 good）→ 记 fixed、退避清零、下次从通知重新开始。
- 一整轮升级都被无视 → 记 ignored，本片段不再打扰，下一次提醒等待
  base_cooldown * 2^连续无视次数（封顶 MAX_COOLDOWN）。
- 所有类别（坐姿/疲劳/久坐）共享每小时预算和最小间隔，避免扎堆。
时间全部由调用方传入。
"""

from collections import deque

LEVEL_NOTIFY = 1       # 通知中心横幅
LEVEL_NUDGE = 2        # 屏幕边缘泛红（不抢焦点、点穿）
LEVEL_VOICE = 3        # 语音播报

ESCALATE_GAP = 60.0    # 每级提醒后给多少秒改正，仍坏则升级
RECOVER_TICKS = 3      # 连续多少次 good 才算改正（与 core GOOD_STREAK_REQUIRED 一致）
MAX_COOLDOWN = 900.0   # 退避封顶 15 分钟
HOURLY_BUDGET = 12     # 每小时最多主动提醒条数（所有类别合计）
MIN_GAP = 45.0         # 任意两条提醒的最小间隔（久坐提醒不受此限）


def pick_primary(problem_types, reasons, details, thresholds):
    """多个问题同时出现时只挑超出阈值比例最大的一个，返回 (problem_type, reason)。

    一次塞 3~4 条「肩膀歪了、头歪了、头前倾…」读不完也记不住，只提最要紧的。
    """
    if not problem_types:
        return None, None
    best_i, best_ratio = 0, -1.0
    for i, p in enumerate(problem_types):
        v, th = details.get(p), thresholds.get(p)
        ratio = (v / th) if (v is not None and th) else 0.0
        if ratio > best_ratio:
            best_i, best_ratio = i, ratio
    return problem_types[best_i], reasons[best_i]


class AlertScheduler:
    def __init__(self, bad_seconds=30, base_cooldown=120, voice_enabled=False,
                 nudge_enabled=True, hourly_budget=HOURLY_BUDGET):
        self.bad_seconds = bad_seconds
        self.base_cooldown = base_cooldown
        self.voice_enabled = voice_enabled
        self.nudge_enabled = nudge_enabled
        self.hourly_budget = hourly_budget
        self._fired = deque()          # 最近一小时所有类别的提醒时刻
        self._last_fire = float("-inf")
        self._bad_start = None
        self._good_ticks = 0
        self._episode_level = 0        # 本片段已到达的最高级别（0=未提醒）
        self._episode_first = None     # 本片段首条提醒时刻（算响应时长）
        self._episode_last = None      # 本片段最近一条提醒时刻
        self._gave_up = False          # 本片段已升到顶仍被无视
        self.ignored_streak = 0        # 连续被无视的片段数（驱动退避）
        self._next_allowed = 0.0
        self._outcomes = []            # 待取走的结果事件

    # ---- 共享预算 ----
    def _budget_ok(self, now):
        while self._fired and now - self._fired[0] > 3600:
            self._fired.popleft()
        return len(self._fired) < self.hourly_budget

    def _mark_fired(self, now):
        self._fired.append(now)
        self._last_fire = now

    def cooldown(self):
        return min(self.base_cooldown * (2 ** self.ignored_streak), MAX_COOLDOWN)

    def _levels(self):
        lv = [LEVEL_NOTIFY]
        if self.nudge_enabled:
            lv.append(LEVEL_NUDGE)
        if self.voice_enabled:
            lv.append(LEVEL_VOICE)
        return lv

    # ---- 坐姿 ----
    def posture_tick(self, now, is_bad, snoozed=False):
        """每次检测调用。返回本次应发出的级别（LEVEL_*）或 None。"""
        if not is_bad:
            self._good_ticks += 1
            if self._good_ticks >= RECOVER_TICKS and self._bad_start is not None:
                self._end_episode(now, fixed=True)
            return None

        self._good_ticks = 0
        if self._bad_start is None:
            self._bad_start = now
        if snoozed:
            return None
        if self._gave_up:
            # 一轮升级被无视后，退避期满仍坏 → 本片段内重新从第一级开始
            if now < self._next_allowed:
                return None
            self._gave_up = False
            self._episode_level = 0
            self._episode_first = None
            self._episode_last = None

        levels = self._levels()
        if self._episode_level == 0:
            if now - self._bad_start < self.bad_seconds or now < self._next_allowed:
                return None
            if now - self._last_fire < MIN_GAP or not self._budget_ok(now):
                return None
            return self._fire(now, levels[0])

        # 已提醒过：等改正窗口，过了仍坏则升级；到顶则放弃本片段
        if now - self._episode_last < ESCALATE_GAP:
            return None
        idx = levels.index(self._episode_level) if self._episode_level in levels else len(levels) - 1
        if idx + 1 >= len(levels):
            self._give_up(now)
            return None
        if not self._budget_ok(now):
            return None
        return self._fire(now, levels[idx + 1])

    def _fire(self, now, level):
        if self._episode_first is None:
            self._episode_first = now
        self._episode_level = level
        self._episode_last = now
        self._mark_fired(now)
        return level

    def _give_up(self, now):
        self._gave_up = True
        self.ignored_streak += 1
        self._next_allowed = now + self.cooldown()
        self._outcomes.append({"outcome": "ignored", "level": self._episode_level,
                               "elapsed_s": round(now - self._episode_first, 1),
                               "next_cooldown_s": round(self.cooldown())})

    def _end_episode(self, now, fixed):
        if fixed and self._episode_first is not None and not self._gave_up:
            self.ignored_streak = 0
            self._next_allowed = 0.0
            self._outcomes.append({"outcome": "fixed", "level": self._episode_level,
                                   "response_s": round(now - self._episode_first, 1)})
        self._bad_start = None
        self._episode_level = 0
        self._episode_first = None
        self._episode_last = None
        self._gave_up = False

    def reset_presence(self):
        """离开/锁屏/休眠：结束当前片段但不记结果（人不在不算无视）。"""
        self._end_episode(0, fixed=False)
        self._good_ticks = 0

    # ---- 其它类别（久坐/疲劳）----
    def configure(self, bad_seconds, base_cooldown, voice_enabled, nudge_enabled, hourly_budget):
        """每轮从设置同步（托盘菜单可随时改声音/bad_seconds）。"""
        self.bad_seconds = bad_seconds
        self.base_cooldown = base_cooldown
        self.voice_enabled = voice_enabled
        self.nudge_enabled = nudge_enabled
        self.hourly_budget = hourly_budget

    def allow(self, kind, now):
        """久坐/疲劳提醒发出前问一下；允许则记入预算。

        久坐提醒 45 分钟才一条，不受预算和最小间隔限制，否则会被坐姿提醒饿死。
        """
        if kind == "sit":
            self._last_fire = now      # 让后续坐姿/疲劳错开，但不占预算
            return True
        if not self._budget_ok(now) or now - self._last_fire < MIN_GAP:
            return False
        # 坐姿片段正在升级中时让路给坐姿，避免同一分钟两条
        if kind == "fatigue" and self._episode_level and not self._gave_up:
            return False
        self._mark_fired(now)
        return True

    def pop_outcomes(self):
        out, self._outcomes = self._outcomes, []
        return out
