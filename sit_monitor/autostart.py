"""开机自启（macOS LaunchAgent）的读写。

从前这件事由 Homebrew formula 生成的 plist + `sit-monitor-service` wrapper 脚本负责。
迁到 Cask 分发后 formula 没了（Cask 不适合管 launchd），改由程序自己管。

label 刻意与 bundle identifier 相同：TCC 按 bundle 的 designated requirement 记授权，
launchd 直接拉 bundle 内的可执行文件，两边对得上，升级 Python 不再使授权失效。
"""

import os
import plistlib
import subprocess

LABEL = "com.zoubenjia.sitmonitor"

# 旧的 Homebrew formula 时代的 label。迁移期用来提示用户清理。
LEGACY_LABELS = ("homebrew.mxcl.sit-monitor",)

DEFAULT_EXE = "/Applications/SitMonitor.app/Contents/MacOS/SitMonitor"


def _launch_agents_dir():
    return os.path.expanduser("~/Library/LaunchAgents")


def _launchctl(*args):
    """所有 launchctl 调用的唯一出口 —— 单测打桩此处，避免真的动用户的 launchd。"""
    try:
        return subprocess.run(["launchctl", *args], capture_output=True,
                              text=True, timeout=10)
    except Exception:
        return None


def plist_path():
    return os.path.join(_launch_agents_dir(), f"{LABEL}.plist")


def is_enabled():
    return os.path.exists(plist_path())


def enable(exe_path=None) -> bool:
    """写 plist 并加载。exe_path 默认指向 /Applications 里的 bundle。

    返回值的两个含义：
    - Plist 文件的存在 = "自启已配置"
    - 返回值 True/False = "launchctl load -w 是否成功"（即是否在本次会话启动）

    注：launchctl load -w 写入 launchd 的 override 数据库。若此 label 曾被 unload -w
    禁用，仅靠 plist 文件存在不足以自启，必须重新 load -w。失败的 load 意味着自启
    可能实际不工作。
    """
    exe = exe_path or DEFAULT_EXE
    d = {
        "Label": LABEL,
        "ProgramArguments": [exe, "--tray"],
        "RunAtLoad": True,
        "KeepAlive": True,
        # 只限 Aqua session —— 菜单栏图标可见的必要条件（旧 formula 的结论）
        "LimitLoadToSessionType": "Aqua",
    }
    os.makedirs(_launch_agents_dir(), exist_ok=True)
    p = plist_path()
    with open(p, "wb") as f:
        plistlib.dump(d, f)
    result = _launchctl("load", "-w", p)
    # 返回 True 当且仅当 launchctl 成功（returncode == 0）
    return result is not None and result.returncode == 0


def disable():
    """卸载并删除 plist。不存在时静默返回（幂等）。"""
    p = plist_path()
    if os.path.exists(p):
        _launchctl("unload", p)
        os.remove(p)


def _launchctl_list():
    r = _launchctl("list")
    return r.stdout if r is not None else ""


def legacy_loaded():
    """返回当前已加载的旧 label，没有则 None。迁移期提示用清理。"""
    loaded = _launchctl_list()
    for label in LEGACY_LABELS:
        if label in loaded:
            return label
    return None
