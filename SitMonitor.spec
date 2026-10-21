# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec — SitMonitor.app"""

import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None
ROOT = os.path.abspath(".")


def _read_version():
    """版本唯一真相源是 pyproject.toml。

    历史教训（version.py:4）：spec 和 pyproject 各写一份版本号，v1.5.3 发版时
    漏改 spec → 运行中报 1.5.2、磁盘是 1.5.3 → 自更新逻辑反复提示有新版。
    """
    import tomllib
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        return tomllib.load(f)["project"]["version"]


_APP_VERSION = _read_version()

# ML 模型文件
datas = [
    (os.path.join(ROOT, "pose_landmarker_lite.task"), "models"),
    (os.path.join(ROOT, "face_landmarker.task"), "models"),
    (os.path.join(ROOT, "sit_monitor", "assets"), "assets"),
    (os.path.join(ROOT, "sit_monitor", "i18n"), "sit_monitor/i18n"),
]

# cloud_config.json 可选
cloud_cfg = os.path.join(ROOT, "cloud_config.json")
if os.path.exists(cloud_cfg):
    datas.append((cloud_cfg, "."))

# mediapipe 的核心推理库不是 import 出来的，是 importlib.resources.files()
# 在运行时按包名现翻的文件——mediapipe/tasks/c/libmediapipe.dylib，55MB 的原生库。
# PyInstaller 的静态分析看不到这种动态资源读取，只靠 hiddenimports 里一条
# "mediapipe" 不会把它的 data files 收进 bundle；bundle 里整个 mediapipe/tasks/
# 目录都是空的。结果不是崩溃——是姿态检测线程在 _build_landmarkers 里炸了之后
# 静默死掉，摄像头永远不会打开，托盘图标（另一个线程）照样正常显示，看起来一切
# 正常，实际什么都没做。collect_submodules 保证 mediapipe.tasks.c 这个动态子模块
# 被当成普通模块收录，collect_data_files(..., include_py_files=True) 把
# libmediapipe.dylib 等数据文件一起拷进 Resources/mediapipe/。
mediapipe_datas = collect_data_files("mediapipe", include_py_files=True)
mediapipe_hiddenimports = collect_submodules("mediapipe")

# 排除不需要的模块
excludes = [
    "sit_monitor.tray_win",
    "sit_monitor.platform_win",
    "pystray",
    "sit_monitor.mcp_server",
    "tkinter",
]

a = Analysis(
    [os.path.join(ROOT, "sit_monitor", "__main__.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas + mediapipe_datas,
    hiddenimports=[
        "rumps",
        "cv2",
        "mediapipe",
        "numpy",
        "httpx",
        "sit_monitor.core",
        "sit_monitor.tray",
        "sit_monitor.paths",
        "sit_monitor.settings",
        "sit_monitor.report",
        "sit_monitor.posture",
        "sit_monitor.stats",
        "sit_monitor.debug",
        "sit_monitor.tts",
        "sit_monitor.platform",
        "sit_monitor.platform_mac",
        "sit_monitor.i18n",
        "sit_monitor.exercise",
        "sit_monitor.exercise.base",
        "sit_monitor.exercise.pushup",
        "sit_monitor.exercise.voice_coach",
        "sit_monitor.cloud",
        "sit_monitor.cloud.client",
        "sit_monitor.cloud.models",
        "sit_monitor.cloud.achievements",
        "sit_monitor.cloud.sync",
    ]
    + mediapipe_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SitMonitor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SitMonitor",
)

# 图标路径（可选）
icns_path = os.path.join(ROOT, "build-resources", "SitMonitor.icns")
icon_arg = icns_path if os.path.exists(icns_path) else None

app = BUNDLE(
    coll,
    name="SitMonitor.app",
    icon=icon_arg,
    bundle_identifier="com.zoubenjia.sitmonitor",
    info_plist={
        "LSUIElement": True,                      # 不在 Dock 显示
        "CFBundleName": "SitMonitor",
        "CFBundleDisplayName": "Sit Monitor",
        "CFBundleVersion": _APP_VERSION,
        "CFBundleShortVersionString": _APP_VERSION,
        "NSCameraUsageDescription": "Sit Monitor 需要摄像头来检测您的坐姿。",
        "NSMicrophoneUsageDescription": "Sit Monitor 需要检测通话状态以静音语音播报。",
        "NSHighResolutionCapable": True,
    },
)
