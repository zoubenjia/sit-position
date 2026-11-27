"""个人基线校准：左右方向的角度（肩斜、头歪）扣掉长期中位数再判定（纯逻辑，可单测）。

实测 head_tilt 带符号中位数 -8.9°、89% 时间偏左，连续数天不变——这是摄像头
不正对人造成的系统偏差，不是姿势。按绝对角度判定会让「头向左歪」一条提醒
出现上百次，用户只能无视。只校准左右对称量：neck/torso 前倾是要纠正的习惯
本身，不能被基线吸收。

带符号约定沿用 posture.py：shoulder_tilt >0=左肩高；head_tilt >0=头向右歪。
"""

import json
import os
import statistics
from collections import deque

KEYS = ("shoulder", "head_tilt")
WINDOW = 2000          # 最近样本数（5s 一次约 3 小时有效检测）
MIN_SAMPLES = 200      # 样本不足时不校准
MAX_OFFSET = 10.0      # 偏移封顶：真歪得很厉害仍要提醒
SAVE_EVERY = 120       # 每多少个样本落盘一次


class BaselineTracker:
    def __init__(self, path=None):
        self.path = path
        self._samples = {k: deque(maxlen=WINDOW) for k in KEYS}
        self._since_save = 0
        self._offsets = {k: 0.0 for k in KEYS}
        self._load()

    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            for k in KEYS:
                for v in data.get(k, [])[-WINDOW:]:
                    self._samples[k].append(float(v))
            self._recompute()
        except (OSError, ValueError, TypeError):
            pass  # 损坏就从零开始

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({k: [round(v, 1) for v in self._samples[k]] for k in KEYS}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def add(self, signed, thresholds=None):
        """signed: {"shoulder": 带符号角度或 None, "head_tilt": ...}

        thresholds 给出时，只收「按当前基线判为正常」的样本：真歪头/真斜肩不进
        基线，否则坏姿势会被逐渐吸收（坏姿势时检测更密，样本还会被放大）。
        """
        for k in KEYS:
            v = signed.get(k)
            if v is None:
                continue
            th = (thresholds or {}).get(k)
            if th is not None and abs(v - self._offsets[k]) > th:
                continue
            self._samples[k].append(float(v))
        self._since_save += 1
        if self._since_save % 20 == 0:
            self._recompute()
        if self._since_save >= SAVE_EVERY:
            self._since_save = 0
            self.save()

    def _recompute(self):
        for k in KEYS:
            s = self._samples[k]
            if len(s) < MIN_SAMPLES:
                self._offsets[k] = 0.0
            else:
                m = statistics.median(s)
                self._offsets[k] = max(-MAX_OFFSET, min(MAX_OFFSET, m))

    def offsets(self):
        return dict(self._offsets)
