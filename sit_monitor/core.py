"""PostureMonitor 核心引擎：摄像头循环、状态回调"""

import json
import logging
import os
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

# 抑制 MediaPipe/absl 的 C++ glog 噪音（clearcut 上报失败等 INFO/WARNING 会灌满
# stderr 日志），仅保留 ERROR 级。必须在 import mediapipe 之前设置才生效。
os.environ.setdefault("GLOG_minloglevel", "2")

import cv2
import mediapipe as mp

from sit_monitor.i18n import t
from sit_monitor.posture import detect_stance, evaluate_posture, shoulder_tilt, head_tilt
from sit_monitor.stats import Stats
from sit_monitor.debug import draw_debug
from sit_monitor.platform import send_notification, media_play_pause, is_in_call
from sit_monitor.tts import speak

from sit_monitor.paths import model_path, face_model_path, log_dir, progression_state_path, baseline_state_path
from sit_monitor.alerts import AlertScheduler, pick_primary, LEVEL_NUDGE, LEVEL_VOICE
from sit_monitor.baseline import BaselineTracker
from sit_monitor.progression import ProgressionTracker
from sit_monitor.sit_timer import BREAK_SECONDS, update_stance_timer, is_away_break
from sit_monitor.idle import (read_input_idle_seconds, read_on_ac_power, read_power_state,
                              read_screen_locked, deep_sleep_decision, DEEP_SLEEP_POLL_SECONDS)
from sit_monitor.health import (camera_failure_action, is_frame_too_dark,
                                power_mode, power_adjusted_interval,
                                should_pause_for_lock, should_release_camera)

MODEL_PATH = model_path()
FACE_MODEL_PATH = face_model_path()
LOG_DIR = log_dir()


def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    logger = logging.getLogger("posture")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            os.path.join(LOG_DIR, "posture.jsonl"),
            maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def setup_event_logging():
    """深度休眠事件单独写 deepsleep_events.jsonl，与 posture.jsonl 同目录、同轮转策略。"""
    os.makedirs(LOG_DIR, exist_ok=True)
    logger = logging.getLogger("deepsleep")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = RotatingFileHandler(
            os.path.join(LOG_DIR, "deepsleep_events.jsonl"),
            maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger


def log_event(logger, event_type, **kwargs):
    record = {"ts": datetime.now().isoformat(), "event": event_type, **kwargs}
    logger.info(json.dumps(record, ensure_ascii=False))


class PostureMonitor:
    """核心监控引擎，可在主线程或后台线程运行。"""

    def __init__(self, settings, debug=False, on_state_change=None):
        """
        settings: Settings dataclass 实例
        debug: 是否显示 OpenCV 窗口
        on_state_change: 回调函数 (state, details) -> None
            state: "good" / "bad" / "away" / "camera_wait" / "stopped"
            details: dict with keys like shoulder, neck, torso, sit_minutes, reasons, etc.
        """
        self.settings = settings
        self.debug = debug
        self.on_state_change = on_state_change

        self.running = False
        self.snooze_until = 0  # 暂停提醒截止时间戳
        self.logger = setup_logging()
        self.stats = Stats()
        self.progression = ProgressionTracker(progression_state_path())
        # 智能提醒：分级升级+无视退避+预算。cooldown 下限 120s——旧默认被调到 15s
        # 后每天 ~300 条提醒、间隔中位 17s，用户已经学会无视。
        self.alerts = AlertScheduler()   # 参数每轮由主循环 configure() 从设置同步
        self.baseline = BaselineTracker(baseline_state_path())
        self._nudge_pending = False  # 屏幕边缘提示须在主线程画，由 tray 轮询取走
        self.event_logger = setup_event_logging()
        # 电量分级模式，由主循环更新、tray 轮询读取（不走 on_state_change，
        # 那是姿势状态通道，混用会把菜单栏图标顶掉）
        self.power_state = "normal"
        # 预期暂停的原因（"lock"/"deep_sleep"/None）。tray 的看门狗据此
        # 区分"故意不检测"与"僵死"，否则暂停期会被反复误重启。
        self.paused_reason = None

    def pop_nudge(self):
        """tray 主线程轮询：有待显示的屏幕边缘提示则返回 True 并清除。"""
        if self._nudge_pending:
            self._nudge_pending = False
            return True
        return False

    def _notify_state(self, state, **details):
        if self.on_state_change:
            try:
                self.on_state_change(state, details)
            except Exception:
                pass

    @staticmethod
    def _detect_direction_hint(results):
        """根据部分可见的关键点分析人体偏移方向，返回方向提示文字或 None。

        当 MediaPipe 检测到了部分身体（pose_landmarks 非空）但肩膀可见度不够时，
        通过 NOSE 等高可见度关键点在画面中的归一化坐标判断偏移方向。
        """
        if not results.pose_landmarks:
            return None  # 完全没检测到，无法判断方向

        lm = results.pose_landmarks[0]
        # 选择可见度最高的关键点作为参考
        NOSE = mp.tasks.vision.PoseLandmark.NOSE
        LEFT_SHOULDER = mp.tasks.vision.PoseLandmark.LEFT_SHOULDER
        RIGHT_SHOULDER = mp.tasks.vision.PoseLandmark.RIGHT_SHOULDER

        ref = None
        best_vis = 0.3  # 最低可见度门槛
        for idx in [NOSE, LEFT_SHOULDER, RIGHT_SHOULDER]:
            pt = lm[idx]
            if pt.visibility > best_vis:
                best_vis = pt.visibility
                ref = pt

        if ref is None:
            return None

        hints = []
        # x: 0=画面左边, 1=画面右边  (镜像：画面左边对应人的右边)
        if ref.x < 0.2:
            hints.append(t("core.direction.right"))   # 人在画面左侧→请往右移
        elif ref.x > 0.8:
            hints.append(t("core.direction.left"))    # 人在画面右侧→请往左移

        # y: 0=画面上方, 1=画面下方
        if ref.y < 0.15:
            hints.append(t("core.direction.down"))    # 人在画面顶部→摄像头往下调
        elif ref.y > 0.85:
            hints.append(t("core.direction.up"))      # 人在画面底部→摄像头往上调

        if not hints:
            # 人在画面中央附近但肩膀可见度低→可能距离太远或角度不对
            hints.append(t("core.direction.closer"))

        sep = t("core.direction.sep")
        return sep.join(hints)

    def check_model(self):
        if not os.path.exists(MODEL_PATH):
            return False
        return True

    @staticmethod
    def _open_camera(camera):
        """打开并配置摄像头：限制分辨率、丢帧预热。失败返回 None。

        - 限制采集分辨率到 640x480：坐姿检测无需高分辨率，可显著降低
          MediaPipe 每次推理的成本。
        - BUFFERSIZE=1：避免读到驱动缓冲里的旧帧。
        - 丢弃前几帧：摄像头冷启动时自动曝光/白平衡未稳定，首帧可能过暗，
          直接送检会被误判为"无人"。
        """
        cap = cv2.VideoCapture(camera)
        if not cap.isOpened():
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        # 预热：相机刚打开时自动曝光尚未启动，帧几乎全黑（实测亮度 1~3），
        # MediaPipe 必然检测不到人 → 误判"无人"。实测 grab5 立即读远远不够，
        # grab10 + 等 0.5s 才能达到常开相机的亮度水平（~36）。
        for _ in range(10):
            cap.grab()
        time.sleep(0.5)
        return cap

    def _sleep(self, seconds):
        """可中断的 sleep：每 0.2 秒检查 self.running"""
        end = time.time() + seconds
        while self.running and time.time() < end:
            time.sleep(0.2)

    def stop(self):
        self.running = False

    def run(self):
        """主监控循环。阻塞调用，直到 self.running = False。"""
        s = self.settings
        thresholds = s.thresholds
        # 仅 CLI 模式（无状态回调）才往终端打印状态行；托盘/服务模式下这些
        # \r 状态行会被重定向进 stdout 日志、积累成上百 MB 的噪音，需抑制。
        tty = self.on_state_change is None
        log_event(self.logger, "start", thresholds=thresholds, sit_max_minutes=s.sit_max_minutes)

        # MediaPipe 初始化
        # 检测器（PoseLandmarker / FaceLandmarker）做成可重建：锁屏、深度休眠
        # 期间会主动 close() 释放其工作内存（mediapipe 单模型常驻数十 MB），
        # 唤醒后到检测时刻再按需重建。库代码段是共享 dylib 无法卸载，这里只回收模型 buffer。
        _face_enabled = os.path.exists(FACE_MODEL_PATH)

        def _build_landmarkers():
            base_options = mp.tasks.BaseOptions(model_asset_path=MODEL_PATH)
            options = mp.tasks.vision.PoseLandmarkerOptions(
                base_options=base_options,
                running_mode=mp.tasks.vision.RunningMode.IMAGE,
                min_pose_detection_confidence=0.5,
                min_pose_presence_confidence=0.5,
                min_tracking_confidence=0.5,
                num_poses=1,
            )
            pose = mp.tasks.vision.PoseLandmarker.create_from_options(options)
            face = None
            if _face_enabled:
                face_base = mp.tasks.BaseOptions(model_asset_path=FACE_MODEL_PATH)
                face_options = mp.tasks.vision.FaceLandmarkerOptions(
                    base_options=face_base,
                    running_mode=mp.tasks.vision.RunningMode.IMAGE,
                    min_face_detection_confidence=0.5,
                    min_face_presence_confidence=0.5,
                    num_faces=1,
                )
                face = mp.tasks.vision.FaceLandmarker.create_from_options(face_options)
            return pose, face

        def _release_landmarkers():
            """close 掉检测器并置 None（幂等）。锁屏/休眠进入时调用，回收模型内存。"""
            nonlocal landmarker, face_landmarker
            for _m in (landmarker, face_landmarker):
                if _m is not None:
                    try:
                        _m.close()
                    except Exception:
                        pass
            landmarker = None
            face_landmarker = None

        landmarker, face_landmarker = _build_landmarkers()

        # FatigueTracker 只随进程初始化一次，不随锁屏拆卸（仅持有滑动窗口 deque，
        # 内存极小；blink/yawn 计数跨锁屏无需保留，唤醒后自然重新累积）。
        fatigue_tracker = None
        last_fatigue_notify_time = 0
        if _face_enabled and s.fatigue_enabled:
            from sit_monitor.fatigue import FatigueTracker
            fatigue_tracker = FatigueTracker(
                ear_threshold=s.ear_threshold,
                mar_threshold=s.mar_threshold,
            )

        bad_start_time = None
        good_streak = 0  # 连续 good 帧计数，用于防抖
        good_streak_milestones = set()  # 已播报的好姿势里程碑（分钟）
        present_streak = 0  # 连续 person_present 帧计数，用于媒体恢复防抖
        last_notify_time = 0
        _say_proc = None  # 跟踪当前 say 进程，用于离开时停止语音
        last_check_time = 0
        away_start_time = None
        away_accum = 0  # 累计离开秒数（用于判断是否真正离开）
        last_away_check = None  # 上次处于 away 状态的时间
        no_person_adjust_notified = False   # 已发送"调整摄像头"提示
        no_person_preview_notified = False  # 已发送"打开显示摄像头"提示
        media_paused = False
        last_media_toggle_time = 0  # 媒体切换冷却
        sit_start_time = None
        stance_timers = {}  # {stance: (起点, 最后看到)}，见 sit_timer.py
        last_sit_notify_time = 0
        current_stance = "sitting"  # sitting 或 standing
        cap = None
        camera_retry_interval = 5
        camera_fail_streak = 0     # 相机连续打开失败次数
        camera_alerted = False     # 本轮相机故障是否已告警（恢复后清零）
        dark_frame_streak = 0      # 连续读到过暗（相机未就绪）帧的次数
        power_state = "normal"     # 电量分级模式：normal/saver/critical
        screen_locked = False      # 屏幕是否锁定（锁屏期间暂停监控）
        lock_start = 0.0           # 本次锁屏开始时刻
        last_power_check = 0.0     # 上次读电量的时刻（pmset 是子进程，别每轮都调）

        # --- 深度休眠：away 且键鼠长时间空闲时关摄像头、仅轮询键鼠直到唤醒 ---
        deep_sleep = False
        deep_sleep_start = 0.0     # 本次休眠进入时刻
        currently_away = False     # 最近一次检测是否判定无人（供进入判定）
        away_idle_logged = False   # 本次 away 是否已记 away_idle_snapshot

        # --- 动态检测：姿态稳定（人不动）时逐步拉长检测间隔 ---
        stable_streak = 0          # 连续"姿态几乎未变化"的次数
        last_pose_details = None   # 上次的角度快照，用于运动判定
        MOTION_THRESHOLD = 2.5     # 任一角度变化超过此值(度)即视为"动了"，重置间隔
        DYN_MAX_STREAK = 1         # 退避上限：interval * 2^1 = 2 倍（5s→10s）。
                                   # 曾设 2（→20s），姿势变化后最坏要等 20s 图标才更新，
                                   # 用户反馈"图标更新不及时"，折中为 10s 兼顾省电与响应。

        self.running = True

        try:
            while self.running:
                now = time.time()
                idle_seconds = read_input_idle_seconds()

                # --- 锁屏暂停（最高优先级）---
                # 锁屏是"人不在屏幕前"的确定信号，比 idle 秒数的推测更强。
                # 此时释放摄像头、不做任何检测、也不产生统计（避免污染良好率）。
                locked_now = should_pause_for_lock(read_screen_locked())
                if locked_now:
                    self.paused_reason = "lock"
                    if not screen_locked:
                        screen_locked = True
                        lock_start = now
                        log_event(self.event_logger, "screen_locked")
                        if cap is not None:
                            cap.release()
                            cap = None
                        # 锁屏即停止检测：连摄像头带 mediapipe 检测器一起释放，
                        # 解锁后到检测时刻自动重建。锁屏往往持续数十分钟到数小时，
                        # 这段时间不该让模型 buffer 白占内存。
                        _release_landmarkers()
                        self.alerts.reset_presence()
                        self._notify_state("stopped")
                    self._sleep(DEEP_SLEEP_POLL_SECONDS)
                    continue
                if screen_locked:
                    screen_locked = False
                    self.paused_reason = None
                    log_event(self.event_logger, "screen_unlocked",
                              duration_s=round(now - lock_start, 1))
                    # 解锁后重新开始计时，避免把锁屏时长算进"坐了多久"
                    last_check_time = 0

                # --- 深度休眠处理（在开摄像头之前）---
                if deep_sleep:
                    action = deep_sleep_decision(True, currently_away, idle_seconds)
                    if action == "stay_sleep":
                        self.paused_reason = "deep_sleep"
                        self._sleep(DEEP_SLEEP_POLL_SECONDS)
                        continue
                    # action == "wake"：退出休眠，落到下方正常检测路径（会重开摄像头）
                    deep_sleep = False
                    self.paused_reason = None
                    log_event(self.event_logger, "deep_sleep_exit",
                              duration_s=round(now - deep_sleep_start, 1))

                # 运行中实时读取设置（托盘可能已修改）
                if s.progressive_enabled:
                    thresholds = self.progression.current_thresholds()
                else:
                    thresholds = s.thresholds

                # --- 电量分级：低电量时降频，把电留给用户干活 ---
                # pmset 是子进程调用，每 60s 查一次足够（电量变化很慢）
                if now - last_power_check >= 60.0:
                    last_power_check = now
                    battery_pct, on_ac = read_power_state()
                    new_mode = power_mode(battery_pct, on_ac, power_state)
                    if new_mode != power_state:
                        log_event(self.logger, "power_mode",
                                  mode=new_mode, previous=power_state,
                                  battery=battery_pct, on_ac=on_ac)
                        power_state = new_mode
                        self.power_state = new_mode

                # --- 节流：先判断是否到检测时刻 ---
                # 坏姿势时缩短检测间隔；否则按姿态稳定度自适应拉长（人不动就少检测）
                bad_active = bad_start_time is not None
                if bad_active:
                    interval = 2.0
                else:
                    interval = min(s.interval * (2 ** stable_streak),
                                   s.interval * (2 ** DYN_MAX_STREAK))
                interval = power_adjusted_interval(power_state, interval, bad_active)
                wait = interval - (now - last_check_time)
                if wait > 0:
                    if self.debug:
                        # debug 模式保持摄像头开启以连续预览
                        if cap is None or not cap.isOpened():
                            cap = self._open_camera(s.camera)
                        if cap is not None:
                            cap.grab()
                            ret, frame = cap.retrieve()
                            if ret:
                                cv2.imshow("Sit Monitor (debug)", frame)
                                if cv2.waitKey(1) & 0xFF == ord("q"):
                                    break
                        time.sleep(0.03)
                    else:
                        # 非 debug：间隔长时在检测间隔内释放摄像头，不全程独占
                        # （省电、不与视频通话等争用摄像头）；间隔短时保持开着，
                        # 免得每轮都付一次重开 + 预热的代价
                        if cap is not None and should_release_camera(interval):
                            cap.release()
                            cap = None
                        self._sleep(min(wait, 1.0))
                    continue

                # --- 到检测时刻：确保检测器已就绪（锁屏/休眠期间被释放过）---
                if landmarker is None:
                    landmarker, face_landmarker = _build_landmarkers()

                # --- 到检测时刻：确保摄像头已开启 ---
                if cap is None or not cap.isOpened():
                    if cap is not None:
                        cap.release()
                    if not self.running:
                        break
                    cap = self._open_camera(s.camera)
                    if cap is None:
                        # 相机连续打不开（如权限被拒）要主动告警，不能静默重试：
                        # 曾因此静默 9 天无监控而无人察觉。
                        camera_fail_streak += 1
                        if camera_failure_action(camera_fail_streak,
                                                 camera_alerted) == "alert":
                            camera_alerted = True
                            log_event(self.logger, "camera_error",
                                      consecutive_failures=camera_fail_streak)
                            self._notify_state("camera_error",
                                               failures=camera_fail_streak)
                        else:
                            self._notify_state("camera_wait")
                        if tty:
                            print(f"\r{t('core.camera_wait'):<80}", end="", flush=True)
                        self._sleep(camera_retry_interval)
                        continue
                    camera_fail_streak = 0
                    camera_alerted = False
                    if tty:
                        print(f"\r{t('core.camera_connected'):<80}", end="", flush=True)

                last_check_time = now

                ret, frame = cap.read()
                if not ret:
                    cap.release()
                    cap = None
                    bad_start_time = None
                    if not self.running:
                        break
                    continue

                # 黑帧防御：相机未就绪时的暗帧不能用于判定，否则会误报"无人"
                if is_frame_too_dark(float(frame.mean())):
                    dark_frame_streak += 1
                    if dark_frame_streak in (5, 50):   # 偶发不吵，持续才记
                        log_event(self.logger, "dark_frame",
                                  streak=dark_frame_streak,
                                  brightness=round(float(frame.mean()), 1))
                    cap.release()
                    cap = None          # 下次重开并重新预热
                    continue
                dark_frame_streak = 0

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                results = landmarker.detect(mp_image)
                person_present = False
                face_detected = False
                if results.pose_landmarks:
                    _lm = results.pose_landmarks[0]
                    _ls_vis = _lm[mp.tasks.vision.PoseLandmark.LEFT_SHOULDER].visibility
                    _rs_vis = _lm[mp.tasks.vision.PoseLandmark.RIGHT_SHOULDER].visibility
                    _nose_vis = _lm[mp.tasks.vision.PoseLandmark.NOSE].visibility
                    _basic = (_ls_vis >= 0.80 and _rs_vis >= 0.80
                              and _nose_vis >= 0.5)
                    if _basic and face_landmarker:
                        # 用人脸检测验证：椅子没有脸
                        face_results = face_landmarker.detect(mp_image)
                        face_detected = bool(face_results.face_landmarks)
                        person_present = face_detected
                    elif _basic:
                        # 没有人脸模型时退回旧逻辑
                        person_present = True

                # 是否使用 Notification Center（托盘模式下用横幅）
                use_nc = self.on_state_change is not None

                MEDIA_TOGGLE_COOLDOWN = 30  # 媒体切换至少间隔 30 秒
                PRESENT_STREAK_REQUIRED = 2  # 回来后连续检测到 2 次才恢复播放

                if not person_present:
                    # 区分：有部分身体检测到（摄像头角度问题） vs 完全没人
                    # 仅看 pose_landmarks 非空不够——人走后 MediaPipe 可能在背景上
                    # 产生低置信度的误检测，需要检查关键点的实际可见度
                    partial_detected = False
                    if results.pose_landmarks:
                        _lm = results.pose_landmarks[0]
                        _key_vis = max(
                            _lm[mp.tasks.vision.PoseLandmark.NOSE].visibility,
                            _lm[mp.tasks.vision.PoseLandmark.LEFT_SHOULDER].visibility,
                            _lm[mp.tasks.vision.PoseLandmark.RIGHT_SHOULDER].visibility,
                            _lm[mp.tasks.vision.PoseLandmark.LEFT_HIP].visibility,
                            _lm[mp.tasks.vision.PoseLandmark.RIGHT_HIP].visibility,
                        )
                        partial_detected = _key_vis >= 0.3

                    # 停止正在播放的提醒语音
                    if _say_proc and _say_proc.poll() is None:
                        _say_proc.terminate()
                        _say_proc = None
                    bad_start_time = None
                    present_streak = 0
                    stable_streak = 0          # 离开即重置，回来时恢复密集检测
                    last_pose_details = None
                    currently_away = True
                    if not away_idle_logged:
                        log_event(self.event_logger, "away_idle_snapshot",
                                  idle_seconds=idle_seconds)
                        away_idle_logged = True
                    # 进入深度休眠：away 且键鼠空闲达门槛（且非 AC 供电）
                    if (not deep_sleep
                            and deep_sleep_decision(False, True, idle_seconds,
                                                    on_ac_power=read_on_ac_power()) == "enter"):
                        deep_sleep = True
                        deep_sleep_start = now
                        log_event(self.event_logger, "deep_sleep_enter",
                                  idle_seconds=idle_seconds)
                        if cap is not None:
                            cap.release()
                            cap = None
                        # 深度休眠同样释放检测器，回收模型内存（唤醒后按需重建）
                        _release_landmarkers()
                    self.stats.record("away", now)
                    if self.settings.progressive_enabled:
                        from datetime import date
                        self.progression.record("away", now, date.today().isoformat())

                    if away_start_time is None:
                        away_start_time = now

                    # 累计离开时间（即使中间偶尔误检测到人也不会重置）
                    if last_away_check is not None:
                        away_accum += now - last_away_check
                    last_away_check = now

                    if is_away_break(now - away_start_time, away_accum):
                        stance_timers = {}
                        self.alerts.reset_presence()

                    away_duration = now - away_start_time

                    snoozed = now < self.snooze_until
                    if partial_detected:
                        # 摄像头角度不对：能看到部分身体但肩膀不够清晰
                        direction_hint = self._detect_direction_hint(results)

                        if not snoozed and not no_person_adjust_notified and away_duration >= 5:
                            if direction_hint:
                                msg = t("core.camera_adjust_direction_msg", direction=direction_hint)
                            else:
                                msg = t("core.camera_adjust_msg")
                            send_notification(
                                t("core.camera_adjust_title"),
                                msg,
                                sound=False,
                                use_notification_center=use_nc,
                                call_mute=False,
                            )
                            no_person_adjust_notified = True

                        status_line = t("core.camera_adjust_status", seconds=away_duration)
                        self._notify_state("camera_adjust", direction=direction_hint)
                    else:
                        # 真正没人：完全没有检测到任何身体
                        # 人走了不播语音——说了也听不到
                        if not snoozed and not no_person_preview_notified and away_duration >= 30:
                            send_notification(
                                t("core.no_person_preview_title"),
                                t("core.no_person_preview_msg"),
                                sound=False,
                                use_notification_center=use_nc,
                                call_mute=False,
                            )
                            no_person_preview_notified = True

                        if s.auto_pause:
                            if (not media_paused
                                    and away_duration >= s.away_seconds
                                    and (now - last_media_toggle_time) >= MEDIA_TOGGLE_COOLDOWN):
                                last_media_toggle_time = now
                                if media_play_pause(s.browser or None):
                                    media_paused = True
                            if media_paused:
                                status_line = t("core.media_paused", seconds=away_duration)
                            else:
                                status_line = t("core.no_person_away", seconds=away_duration)
                        else:
                            status_line = t("core.no_person_away", seconds=away_duration)

                        self._notify_state("away")
                else:
                    currently_away = False
                    away_idle_logged = False
                    present_streak += 1
                    if (s.auto_pause and media_paused
                            and present_streak >= PRESENT_STREAK_REQUIRED
                            and (now - last_media_toggle_time) >= MEDIA_TOGGLE_COOLDOWN):
                        if media_play_pause(s.browser or None):
                            last_media_toggle_time = now
                        media_paused = False
                    # 从离开状态回来：重置 cooldown，让提醒立即生效
                    if away_start_time is not None and (now - away_start_time) >= s.away_seconds:
                        last_notify_time = 0
                        bad_start_time = None
                    # 只有连续在场超过 PRESENT_STREAK_REQUIRED 次才算真正回来
                    if present_streak >= PRESENT_STREAK_REQUIRED:
                        away_start_time = None
                        away_accum = 0
                        last_away_check = None
                        no_person_adjust_notified = False
                        no_person_preview_notified = False

                    lm = results.pose_landmarks[0]
                    current_stance = detect_stance(lm, s.stance_mode)
                    # 坐/站分别计时；中断 ≥ BREAK_SECONDS（离开/锁屏/深度休眠/换姿态）即重计
                    # 检测间隔很长（省电/大 interval）时同一姿态两次被看到也可能隔 120s+，
                    # 不能当成休息，否则每帧都重计、久坐提醒永不触发
                    stance_timers, sit_start_time = update_stance_timer(
                        stance_timers, current_stance, now,
                        break_seconds=max(BREAK_SECONDS, interval * 3))
                    sit_minutes = (now - sit_start_time) / 60

                    sit_max_seconds = s.sit_max_minutes * 60
                    snoozed = now < self.snooze_until
                    if (not snoozed and (now - sit_start_time) >= sit_max_seconds
                            and (now - last_sit_notify_time) >= sit_max_seconds
                            and (not s.smart_alerts or self.alerts.allow("sit", now))):
                        if current_stance == "standing":
                            alert_title = t("core.stand_alert_title")
                            alert_msg = t("core.stand_alert_msg", minutes=sit_minutes)
                        else:
                            alert_title = t("core.sit_alert_title")
                            alert_msg = t("core.sit_alert_msg", minutes=sit_minutes)
                        _say_proc = send_notification(
                            alert_title,
                            alert_msg,
                            sound=s.sound,
                            use_notification_center=use_nc,
                            call_mute=s.call_mute,
                        )
                        log_event(self.logger, "sit_alert", sit_minutes=round(sit_minutes, 1))
                        self.stats.sit_notifications_sent += 1
                        last_sit_notify_time = now

                    offsets = None
                    if s.baseline_enabled:
                        self.baseline.add({"shoulder": shoulder_tilt(lm), "head_tilt": head_tilt(lm)},
                                          thresholds)
                        offsets = self.baseline.offsets()
                    is_bad, details, reasons, problem_types = evaluate_posture(lm, thresholds, offsets)
                    # 托盘可随时改声音/bad_seconds，每轮同步；边缘提示只有托盘主线程能画
                    self.alerts.configure(
                        bad_seconds=s.bad_seconds,
                        base_cooldown=max(s.cooldown, 120),
                        voice_enabled=s.sound,
                        nudge_enabled=(s.nudge_enabled and sys.platform == "darwin"
                                       and self.on_state_change is not None),
                        hourly_budget=s.alerts_per_hour,
                    )

                    # --- 运动判定：与上次角度对比，几乎没变就累计 stable_streak ---
                    _MOTION_KEYS = ("shoulder", "head_tilt", "neck", "torso")
                    if last_pose_details is None:
                        moved = True
                    else:
                        moved = False
                        for _k in _MOTION_KEYS:
                            _a = details.get(_k)
                            _b = last_pose_details.get(_k)
                            if (_a is None) != (_b is None):
                                moved = True  # 关键点可见性变化也算动了
                                break
                            if _a is not None and abs(_a - _b) > MOTION_THRESHOLD:
                                moved = True
                                break
                    stable_streak = 0 if moved else min(stable_streak + 1, DYN_MAX_STREAK)
                    last_pose_details = {_k: details.get(_k) for _k in _MOTION_KEYS}

                    # --- 疲劳检测（复用 person_present 阶段的 face_results）---
                    fatigue_level = "normal"
                    face_sampled = False
                    if s.fatigue_enabled and fatigue_tracker and face_detected:
                        if face_results.face_landmarks:
                            fatigue_level = fatigue_tracker.update(
                                face_results.face_landmarks[0], now
                            )
                            face_sampled = True
                            # 疲劳提醒
                            if (fatigue_level != "normal" and not snoozed
                                    and (now - last_fatigue_notify_time) >= s.fatigue_cooldown
                                    and (not s.smart_alerts or self.alerts.allow("fatigue", now))):
                                if fatigue_level == "very_tired":
                                    fatigue_msg = t("core.fatigue_very_tired")
                                else:
                                    fatigue_msg = t("core.fatigue_tired")
                                _say_proc = send_notification(
                                    t("core.fatigue_alert_title"),
                                    fatigue_msg,
                                    sound=s.sound,
                                    use_notification_center=use_nc,
                                    call_mute=s.call_mute,
                                )
                                log_event(self.logger, "fatigue_alert",
                                          level=fatigue_level,
                                          ear=round(fatigue_tracker.ear, 3),
                                          mar=round(fatigue_tracker.mar, 3),
                                          blink_rate=round(fatigue_tracker.blink_rate, 1),
                                          yawn_count=fatigue_tracker.yawn_count,
                                          pitch=round(fatigue_tracker.pitch, 1),
                                          sit_minutes=round(sit_minutes, 1))
                                last_fatigue_notify_time = now

                    log_data = {k: round(v, 1) if v is not None else None for k, v in details.items()}
                    log_data["sit_minutes"] = round(sit_minutes, 1)
                    log_data["stance"] = current_stance
                    if face_sampled:
                        # 逐帧记 EAR/pitch，攒几天数据后定个人闭眼阈值（固定 0.2 对低头看屏的人偏高）
                        log_data["ear"] = round(fatigue_tracker.ear, 3)
                        log_data["pitch"] = round(fatigue_tracker.pitch, 1)
                    if fatigue_level != "normal":
                        log_data["fatigue"] = fatigue_level
                    state_str = "bad" if is_bad else "good"
                    self.stats.record(state_str, now)
                    if is_bad:
                        log_event(self.logger, "bad", reasons=[r for r in reasons], **log_data)
                    else:
                        log_event(self.logger, "good", **log_data)
                    if self.settings.progressive_enabled:
                        from datetime import date
                        # 进阶事件由 tray 主线程 pop_advance_event 处理（避免跨线程调 AppKit）
                        self.progression.record(state_str, now, date.today().isoformat())

                    # 防抖：需要连续 3 帧 good 才算真正恢复
                    GOOD_STREAK_REQUIRED = 3

                    if is_bad:
                        good_streak = 0
                        good_streak_milestones.clear()
                        if bad_start_time is None:
                            bad_start_time = now
                        bad_duration = now - bad_start_time

                        if s.smart_alerts:
                            level = self.alerts.posture_tick(now, True, snoozed=snoozed)
                            if level:
                                _, primary = pick_primary(problem_types, reasons, details, thresholds)
                                posture_title_key = "core.posture_alert_title_standing" if current_stance == "standing" else "core.posture_alert_title"
                                if level == LEVEL_NUDGE:
                                    self._nudge_pending = True
                                elif level == LEVEL_VOICE:
                                    if not (s.call_mute and is_in_call()):
                                        speak(primary)
                                else:
                                    # 横幅不带声音：语音只作为最后一级
                                    send_notification(t(posture_title_key),
                                                      t("core.posture_alert_msg", msg=primary),
                                                      sound=False, use_notification_center=use_nc)
                                log_event(self.logger, "posture_alert", reasons=[primary],
                                          all_reasons=list(reasons), level=level,
                                          offsets=offsets, sit_minutes=round(sit_minutes, 1))
                                self.stats.notifications_sent += 1
                        elif not snoozed and bad_duration >= s.bad_seconds and (now - last_notify_time) >= s.cooldown:
                            msg = "、".join(reasons)
                            if sit_minutes >= s.sit_max_minutes:
                                suffix_key = "core.stand_reminder_suffix" if current_stance == "standing" else "core.sit_reminder_suffix"
                                msg += t(suffix_key, minutes=sit_minutes)
                            posture_title_key = "core.posture_alert_title_standing" if current_stance == "standing" else "core.posture_alert_title"
                            _say_proc = send_notification(
                                t(posture_title_key),
                                t("core.posture_alert_msg", msg=msg),
                                sound=s.sound,
                                use_notification_center=use_nc,
                                call_mute=s.call_mute,
                            )
                            log_event(self.logger, "posture_alert", reasons=[r for r in reasons],
                                      sit_minutes=round(sit_minutes, 1))
                            self.stats.notifications_sent += 1
                            last_notify_time = now
                            bad_start_time = now

                        bad_status_key = "core.bad_posture_status_standing" if current_stance == "standing" else "core.bad_posture_status"
                        status_line = (
                            t(bad_status_key, duration=bad_duration, minutes=sit_minutes)
                            + " | ".join(f"{k}:{v:.1f}°" if v else f"{k}:N/A" for k, v in details.items())
                        )
                    else:
                        fixed_after_alert = False
                        if s.smart_alerts:
                            self.alerts.posture_tick(now, False, snoozed=snoozed)
                            for _o in self.alerts.pop_outcomes():
                                log_event(self.logger, "alert_outcome", **_o)
                                fixed_after_alert = fixed_after_alert or _o["outcome"] == "fixed"
                        good_streak += 1
                        if good_streak >= GOOD_STREAK_REQUIRED and bad_start_time is not None:
                            # 真正恢复了，播报正向反馈（仅在坏姿势已触发过提醒后）
                            if s.smart_alerts:
                                if s.sound and fixed_after_alert and not (s.call_mute and is_in_call()):
                                    speak(t("core.good_posture_tts"))
                            elif s.sound and (now - bad_start_time) >= s.bad_seconds:
                                if not (s.call_mute and is_in_call()):
                                    speak(t("core.good_posture_tts"))
                            bad_start_time = None

                        # 连续好姿势里程碑鼓励
                        if s.sound and not snoozed:
                            streak_min = self.stats.current_good_streak_seconds / 60
                            _MILESTONES = {15: "core.good_streak_15", 30: "core.good_streak_30",
                                           60: "core.good_streak_60", 120: "core.good_streak_120"}
                            for mins, key in _MILESTONES.items():
                                if streak_min >= mins and mins not in good_streak_milestones:
                                    good_streak_milestones.add(mins)
                                    if not (s.call_mute and is_in_call()):
                                        speak(t(key))
                                    log_event(self.logger, "good_streak_milestone", minutes=mins)

                        good_status_key = "core.good_posture_status_standing" if current_stance == "standing" else "core.good_posture_status"
                        status_line = (
                            t(good_status_key, minutes=sit_minutes)
                            + " | ".join(f"{k}:{v:.1f}°" if v else f"{k}:N/A" for k, v in details.items())
                        )

                    for _o in self.alerts.pop_outcomes():
                        log_event(self.logger, "alert_outcome", **_o)

                    state = "bad" if is_bad else "good"
                    fatigue_info = None
                    if fatigue_tracker and fatigue_level != "normal":
                        fatigue_info = {
                            "level": fatigue_level,
                            "ear": round(fatigue_tracker.ear, 3),
                            "mar": round(fatigue_tracker.mar, 3),
                            "blink_rate": round(fatigue_tracker.blink_rate, 1),
                            "yawn_count": fatigue_tracker.yawn_count,
                        }
                    self._notify_state(state, details=details, reasons=reasons,
                                       problems=problem_types,
                                       sit_minutes=sit_minutes, fatigue=fatigue_info,
                                       stance=current_stance)

                    if self.debug:
                        draw_debug(frame, lm, is_bad, details)

                if tty:
                    print(f"\r{status_line:<80}", end="", flush=True)

                if self.debug:
                    cv2.imshow("Sit Monitor (debug)", frame)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break

        finally:
            self.running = False
            self.stats.record(None, time.time())
            summary = self.stats.summary()
            log_event(self.logger, "stop",
                      total_checks=self.stats.total_checks,
                      good_count=self.stats.good_count,
                      bad_count=self.stats.bad_count,
                      good_minutes=round(self.stats.good_seconds_total / 60, 1),
                      bad_minutes=round(self.stats.bad_seconds_total / 60, 1),
                      max_good_streak_minutes=round(self.stats.max_good_streak_seconds / 60, 1),
                      notifications=self.stats.notifications_sent,
                      sit_notifications=self.stats.sit_notifications_sent)

            print("\n\n" + "=" * 40)
            print(t("core.session_summary_title"))
            print("=" * 40)
            print(summary)
            print("=" * 40)

            # landmarker 可能已在锁屏/休眠时被释放为 None，需判空
            if landmarker is not None:
                landmarker.close()
            if face_landmarker is not None:
                face_landmarker.close()
            if cap is not None:
                cap.release()
            if self.debug:
                cv2.destroyAllWindows()
            self.baseline.save()
            print(t("core.exited"))
            self._notify_state("stopped")
