"""开机自启（macOS LaunchAgent）的读写。

从前这件事由 Homebrew formula 生成的 plist + `sit-monitor-service` wrapper 脚本负责。
迁到 Cask 分发后 formula 没了（Cask 不适合管 launchd），改由程序自己管。

label 刻意与 bundle identifier 相同：TCC 按 bundle 的 designated requirement 记授权，
launchd 直接拉 bundle 内的可执行文件，两边对得上，升级 Python 不再使授权失效。
"""

import os
import plistlib
import subprocess
import sys

from sit_monitor import paths

LABEL = "com.zoubenjia.sitmonitor"

# 旧的 Homebrew formula 时代的 label。迁移期用来提示用户清理。
LEGACY_LABELS = ("homebrew.mxcl.sit-monitor",)

# 回退常量：源码跑（非打包）或 paths.is_bundled() 探测不到时用这个。
_FALLBACK_EXE = "/Applications/SitMonitor.app/Contents/MacOS/SitMonitor"


def _default_exe():
    """plist 里写的可执行文件路径。

    打包运行（Cask 装的 .app）时，用 sys.executable ——它就是实际在跑的那个
    二进制，不管装在哪个目录；这样从非 /Applications 位置安装的 bundle，或者
    以后装到别处，都不会被硬编码路径指向一个不存在的文件。源码跑（开发模式）
    时 sys.executable 是 python 解释器本身，不是我们要的东西，退回常量。
    """
    if paths.is_bundled():
        return sys.executable
    return _FALLBACK_EXE


# 保留旧名字做兼容：模块级常量，仍指向开发模式下的默认值；
# enable() 不再用它做默认值，而是调用 _default_exe()。
DEFAULT_EXE = _FALLBACK_EXE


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


def _domain_target():
    """`launchctl enable/disable` 用的 gui/<uid>/<label> 目标。"""
    return f"gui/{os.getuid()}/{LABEL}"


def enable(exe_path=None) -> bool:
    """写 plist 并加载。exe_path 默认指向 /Applications 里的 bundle。

    返回值的两个含义：
    - Plist 文件的存在 = "自启已配置"
    - 返回值 True/False = "launchctl load -w 是否成功"（即是否在本次会话启动）

    注：launchctl load -w 写入 launchd 的 override 数据库。若此 label 曾被 unload -w
    禁用，仅靠 plist 文件存在不足以自启，必须重新 load -w。失败的 load 意味着自启
    可能实际不工作。

    注2：disable() 可能曾用 `launchctl disable gui/$UID/<label>` 把这个 label 标记
    为禁用（见 disable() 的注释）。那个禁用标记独立于 plist 文件和 override 数据库
    存在，load -w 不会清掉它——下次登录 launchd 仍不会启动。所以这里先 enable 再
    load，确保真的会在下次登录启动。
    """
    exe = exe_path or _default_exe()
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
    # 清掉 disable() 可能留下的禁用标记，否则下次登录 launchd 仍不会启动这个 label。
    _launchctl("enable", _domain_target())
    result = _launchctl("load", "-w", p)
    # 返回 True 当且仅当 launchctl 成功（returncode == 0）
    return result is not None and result.returncode == 0


def disable():
    """阻止下次登录自启，但不杀掉当前正在跑的进程。

    不能用 `launchctl unload`：plist 里 KeepAlive=true，而且如果当前正在运行的
    托盘进程本身就是这个 launchd job（开机自启启动的那个），unload 会直接把
    执行这个回调的进程 SIGTERM 掉——菜单栏图标在回调执行到一半时消失，姿势检测
    静默停止，用户毫无提示。

    也不能只删 plist 文件再指望它"自然不启动"：job 还在 launchd 里 load 着，
    KeepAlive=true 意味着哪怕进程退出 launchd 也会按内存里的旧 copy 重新拉起，
    跟文件是否还在磁盘上无关。

    改用 `launchctl disable gui/$UID/<label>`：只在 launchd 的 override 数据库里
    标记这个 label 禁用，不发任何信号给当前进程。下次登录 launchd 处理
    RunAtLoad 时会看到禁用标记而跳过，达到"不再自启"的效果；而本次会话里
    已经 load 在跑的实例完全不受影响，继续活着。
    之后删除 plist 文件（纯粹是让 is_enabled()/配置视图干净，不影响已禁用状态）。
    不存在时静默返回（幂等）。
    """
    _launchctl("disable", _domain_target())
    p = plist_path()
    if os.path.exists(p):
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
