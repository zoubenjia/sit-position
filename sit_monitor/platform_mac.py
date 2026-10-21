"""macOS 平台相关：通知、TTS、媒体控制"""

import logging
import re
import subprocess

from sit_monitor.i18n import t

log = logging.getLogger(__name__)


def _load_settings():
    """延迟导入+读取设置（避免模块级循环依赖，也便于测试替换）"""
    from sit_monitor.settings import Settings
    return Settings.load()


# --------------- 通话检测 ---------------

_CALL_APPS = [
    "zoom", "zoom.us", "facetime", "microsoft teams", "teams",
    "slack", "discord", "skype", "webex", "google meet",
    "lark", "feishu", "wechat", "dingtalk",
]


def is_in_call():
    """检测是否正在通话中（麦克风被通话类应用占用）。

    通过 macOS 电源管理断言检查 audio-in（麦克风）断言，
    再比对 PID 是否属于已知通话应用。
    """
    try:
        result = subprocess.run(
            ["pmset", "-g", "assertions"],
            capture_output=True, text=True, timeout=3,
        )
        mic_pids = set()
        for m in re.finditer(
            r'Created for PID:\s*(\d+)\.\s*\n\s*Resources:.*audio-in',
            result.stdout,
        ):
            mic_pids.add(m.group(1))

        if not mic_pids:
            return False

        for pid in mic_pids:
            ps_out = subprocess.run(
                ["ps", "-p", pid, "-o", "comm="],
                capture_output=True, text=True, timeout=2,
            ).stdout.strip().lower()
            if any(app in ps_out for app in _CALL_APPS):
                return True

        return False
    except Exception:
        return False  # 检测失败时不阻止 TTS


# --------------- 通知 ---------------

def send_notification(title, message, sound=False, use_notification_center=False, call_mute=False):
    """发送通知。返回 say 进程（如有），供调用方跟踪和终止。"""
    safe_title = title.replace('\\', '\\\\').replace('"', '\\"')
    safe_msg = message.replace('\\', '\\\\').replace('"', '\\"')

    if use_notification_center:
        script = f'display notification "{safe_msg}" with title "{safe_title}"'
    else:
        btn_text = t("btn.ok")
        script = (
            f'display dialog "{safe_msg}" with title "{safe_title}" '
            f'buttons {{"{btn_text}"}} default button 1 giving up after 10'
        )
    subprocess.Popen(["osascript", "-e", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if sound and not (call_mute and is_in_call()):
        voice = t("platform.tts_voice")
        speech = message.replace("\n", "，" if voice == "Tingting" else ", ")
        return subprocess.Popen(["say", "-v", voice, speech], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return None


# --------------- 媒体播放控制 ---------------

_BROWSERS = ["Firefox", "Google Chrome", "Safari", "Arc", "Brave Browser", "Microsoft Edge"]
_JS_BROWSERS = {"Google Chrome", "Arc", "Brave Browser", "Microsoft Edge"}
_VIDEO_JS = "document.querySelectorAll('video').forEach(v => v.paused ? v.play() : v.pause())"


def _detect_browser():
    """检测当前有可见窗口的浏览器。

    用 Quartz CGWindowList 读窗口所有者名，不走 System Events ——
    后者会触发 kTCCServiceAppleEvents 授权弹窗，且该授权按 python 解释器
    的完整路径记录，Homebrew 每次升级 python 都会失效（已重复 8 次）。
    kCGWindowOwnerName 是公开信息，不需要任何 TCC 权限。
    """
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGNullWindowID,
            kCGWindowListExcludeDesktopElements,
            kCGWindowListOptionOnScreenOnly,
        )
        windows = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        ) or []
    except Exception:
        # Quartz 不可用（非 mac / 依赖缺失）→ 放弃检测，媒体暂停是非关键功能
        return None

    owners = {w.get("kCGWindowOwnerName") for w in windows}
    owners.discard(None)
    owners_lower = {o.lower() for o in owners}
    for b in _BROWSERS:
        if b.lower() in owners_lower:
            return b
    return None


def _is_browser_playing_media():
    """通过 macOS 电源管理断言检查是否有浏览器在播放音视频。

    浏览器播放音视频时，coreaudiod 会代其创建 audio-out 资源断言，
    格式：Created for PID: <browser_pid> + Resources: audio-out ...
    只有当 audio-out 断言的 PID 属于浏览器进程时才返回 True。
    """
    try:
        result = subprocess.run(
            ["pmset", "-g", "assertions"],
            capture_output=True, text=True, timeout=3,
        )
        # 匹配 "Created for PID: NNN" 紧跟 "Resources: audio-out" 的断言
        audio_pids = set()
        for m in re.finditer(
            r'Created for PID:\s*(\d+)\.\s*\n\s*Resources:.*audio-out',
            result.stdout,
        ):
            audio_pids.add(m.group(1))

        if not audio_pids:
            return False

        # 检查这些 PID 是否属于浏览器
        for pid in audio_pids:
            ps_out = subprocess.run(
                ["ps", "-p", pid, "-o", "comm="],
                capture_output=True, text=True, timeout=2,
            ).stdout.strip().lower()
            if any(b.lower() in ps_out for b in _BROWSERS):
                return True

        return False
    except Exception:
        return True  # 检测失败时保守假设有播放


def media_play_pause(browser=None):
    """暂停/恢复浏览器视频。返回 True 表示实际执行了操作。

    Chrome 系用 JS 直控（无视频元素时自动跳过）；
    Firefox 等没有脚本 API，只能靠合成 activate + 空格键，而合成按键需要
    Accessibility 权限——这条路径默认关闭（见 media_pause_firefox_keystroke
    设置），默认情况下对 Firefox 直接放弃暂停，只记一条 debug 日志（见 §4.2）。
    """
    target = browser or _detect_browser()
    if not target:
        return False

    if target in _JS_BROWSERS:
        script = (
            f'tell application "{target}"\n'
            f'  repeat with w in windows\n'
            f'    repeat with t in tabs of w\n'
            f'      execute t javascript "{_VIDEO_JS}"\n'
            f'    end repeat\n'
            f'  end repeat\n'
            f'end tell'
        )
    elif target == "Safari":
        script = (
            f'tell application "Safari"\n'
            f'  repeat with d in documents\n'
            f'    do JavaScript "{_VIDEO_JS}" in d\n'
            f'  end repeat\n'
            f'end tell'
        )
    else:
        # Firefox 等无脚本 API：只能 activate + 空格键。
        # 合成按键需要 Accessibility 权限，默认不做（见 settings 注释）。
        if not _load_settings().media_pause_firefox_keystroke:
            log.debug(
                "放弃暂停 %s：media_pause_firefox_keystroke 关闭，"
                "合成按键路径未启用", target)
            return False
        if not _is_browser_playing_media():
            return False
        script = (
            f'tell application "{target}" to activate\n'
            'delay 0.3\n'
            'tell application "System Events" to key code 49'
        )

    subprocess.Popen(
        ["osascript", "-e", script],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return True
