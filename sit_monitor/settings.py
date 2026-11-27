"""Settings dataclass + JSON 持久化"""

import json
import os
import uuid
from dataclasses import asdict, dataclass, field

from sit_monitor.paths import settings_path

SETTINGS_PATH = settings_path()


_INVALID = object()


def _coerce(value, default):
    """按默认值的类型校正手改 settings.json 里的值；校不了返回 _INVALID（用默认）。

    null 或类型不对的数值会让主循环在比较/运算处抛异常（审查实测 alerts_per_hour: null）。
    """
    if isinstance(default, bool):
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        return _INVALID
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _INVALID
        return type(default)(value)
    if isinstance(default, str):
        return value if isinstance(value, str) else _INVALID
    return value


@dataclass
class Settings:
    shoulder_threshold: float = 10.0
    neck_threshold: float = 20.0
    torso_threshold: float = 8.0
    head_tilt_threshold: float = 12.0
    interval: float = 5.0
    bad_seconds: int = 30
    cooldown: int = 180
    sit_max_minutes: int = 45
    away_seconds: float = 3.0
    sound: bool = False
    call_mute: bool = True
    auto_pause: bool = False
    # 媒体暂停：Firefox 等无脚本 API 的浏览器靠合成按键，需 Accessibility 权限。
    # 默认关——开启后首次使用会弹授权框。Chrome/Safari 走 JS 直控，不受此开关影响。
    media_pause_firefox_keystroke: bool = False
    camera: int = 0
    browser: str = ""
    # Fatigue detection
    fatigue_enabled: bool = True
    ear_threshold: float = 0.2       # EAR < 此值 = 闭眼
    mar_threshold: float = 0.6       # MAR > 此值 = 张嘴
    fatigue_cooldown: int = 300      # 疲劳提醒最小间隔（秒）
    # Cloud / Social
    cloud_enabled: bool = False
    nickname: str = "匿名用户"
    device_id: str = ""
    share_posture: bool = True
    share_exercise: bool = True
    supabase_refresh_token: str = ""
    # Auth
    auth_provider: str = "device"  # device, google
    # Stance
    stance_mode: str = "auto"  # auto=自动检测, sitting=坐姿, standing=站姿
    progressive_enabled: bool = True  # 渐进式纠正计划（默认开，从宽松阈值起步）
    # 智能提醒（alerts.py）：分级升级+无视退避+每小时预算；关掉回到旧的固定 cooldown
    smart_alerts: bool = True
    nudge_enabled: bool = True        # 第二级：屏幕边缘泛红
    alerts_per_hour: int = 12
    baseline_enabled: bool = True     # 肩斜/头歪扣个人基线（baseline.py）
    # UI
    simple_mode: bool = True  # True=精简菜单, False=完整菜单
    language: str = "zh"  # zh=中文, en=English

    def ensure_device_id(self):
        """首次启动时自动生成设备 ID 并保存"""
        if not self.device_id:
            self.device_id = uuid.uuid4().hex[:12]
            self.save()

    @property
    def thresholds(self):
        return {
            "shoulder": self.shoulder_threshold,
            "neck": self.neck_threshold,
            "torso": self.torso_threshold,
            "head_tilt": self.head_tilt_threshold,
        }

    def save(self, path=None):
        """保存设置到 JSON 文件"""
        p = path or SETTINGS_PATH
        with open(p, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)

    @classmethod
    def load(cls, path=None):
        """从 JSON 文件加载设置，文件不存在则返回默认值"""
        p = path or SETTINGS_PATH
        if not os.path.exists(p):
            return cls()
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            # 只取已知字段
            defaults = cls()
            filtered = {}
            for k, v in data.items():
                if k not in cls.__dataclass_fields__:
                    continue
                ok = _coerce(v, getattr(defaults, k))
                if ok is not _INVALID:
                    filtered[k] = ok
            return cls(**filtered)
        except (json.JSONDecodeError, TypeError):
            return cls()

    def apply_args(self, args):
        """用 CLI 参数覆盖设置（CLI 优先但不保存到文件）"""
        if args.shoulder_threshold != 10.0:
            self.shoulder_threshold = args.shoulder_threshold
        if args.neck_threshold != 20.0:
            self.neck_threshold = args.neck_threshold
        if args.torso_threshold != 8.0:
            self.torso_threshold = args.torso_threshold
        if args.interval != 5.0:
            self.interval = args.interval
        if args.bad_seconds != 30:
            self.bad_seconds = args.bad_seconds
        if args.cooldown != 180:
            self.cooldown = args.cooldown
        if args.sit_max_minutes != 45:
            self.sit_max_minutes = args.sit_max_minutes
        if args.away_seconds != 3.0:
            self.away_seconds = args.away_seconds
        if args.sound:
            self.sound = True
        if args.auto_pause:
            self.auto_pause = True
        if args.camera != 0:
            self.camera = args.camera
        if args.browser:
            self.browser = args.browser
