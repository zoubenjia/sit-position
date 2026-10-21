# SitMonitor Cask + Developer ID 签名 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 sit-monitor 的 macOS 隐私授权一次给定、永久有效，不再因 Homebrew 升级 python@3.12 而反复弹窗。

**Architecture:** 两块互不依赖的工作。B 把 `platform_mac.py` 里的 System Events 调用换成无需权限的 Quartz CGWindowList，并把必然需要 Accessibility 的 Firefox 按键暂停改为默认关闭的开关——这消除 AppleEvents 弹窗本身。A 把分发形态从 Homebrew venv（进程身份是 Cellar 里的 python3.12，路径每次升级都变）换成 Developer ID 签名的 .app bundle 经 Homebrew Cask 安装（进程身份是稳定的 bundle designated requirement）——这消除路径轮换。B 可独立先发，A 不依赖 B。

**Tech Stack:** Python 3.12 / rumps / pyobjc-framework-Quartz / PyInstaller / codesign / Homebrew Cask / pytest

**Spec:** `docs/superpowers/specs/2026-10-22-sitmonitor-cask-tcc-design.md`

## Global Constraints

- 签名身份固定为 `Developer ID Application: Benjia Zou (Z7GYVJPHBQ)`，私钥**不出本机**（不进 CI、不进 GitHub Secrets）。
- 公证（notarize）**不做**：`xcrun notarytool` 返回 `403 A required agreement is missing or has expired`。签名有效即满足 TCC 需求。
- 包未公证，Gatekeeper 会拦。Homebrew 7 起 `--no-quarantine` **已被移除**（实测 7.0.10 报 `invalid option`）， 隔离属性无条件施加。改为安装后执行一次 `xattr -dr com.apple.quarantine /Applications/SitMonitor.app`； 此后 `brew upgrade --cask` 会延续未隔离状态并校验签名身份未变，无需重做。
- bundle identifier 固定 `com.zoubenjia.sitmonitor`；LaunchAgent label 固定 `com.zoubenjia.sitmonitor`。
- 版本唯一真相源是 `pyproject.toml`。任何其他地方不得硬编码版本号。
- 数据目录固定 `~/Library/Application Support/SitMonitor/`，**任何步骤不得清空或迁移它**（2026-09-08 曾丢过历史）。
- 涉及两个 git 仓库：代码在 `~/personal-projects/sit-position`，Cask 在 `/opt/homebrew/Library/Taps/zoubenjia/homebrew-tap`（remote `github.com/zoubenjia/homebrew-tap`）。
- 验收判据：`brew reinstall python@3.12` 之后 Camera 与 AppleEvents 均不弹窗。

---

# Phase B —— 消除 System Events 调用

## Task 1: `_detect_browser()` 换成 Quartz CGWindowList

**Files:**
- Modify: `sit_monitor/platform_mac.py:82-93`
- Test: `tests/test_platform_mac.py`（新建）

**Interfaces:**
- Consumes: 无（Phase B 第一个 task）
- Produces: `_detect_browser() -> str | None`，签名不变。返回 `_BROWSERS` 里的浏览器显示名，或 `None`。

**背景（实施者需要知道）:** 现有实现用 `osascript` 问 System Events 要前台进程名单，这触发
`kTCCServiceAppleEvents` 授权弹窗（目标 `com.apple.systemevents`），而 TCC 按 python3.12 的
Cellar 路径记授权，每次 brew 升级就失效。`CGWindowListCopyWindowInfo` 的
`kCGWindowOwnerName` 是公开信息，**不需要任何权限**（只有窗口标题和画面内容才要 Screen
Recording）。`pyobjc-framework-Quartz` 已是显式依赖（`pyproject.toml:36`、`requirements.txt:7`），
已在 brew venv 实测可用并正确返回 `['Firefox', 'Google Chrome']`。

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_platform_mac.py`：

```python
"""platform_mac 的浏览器检测与媒体暂停（不依赖真实 macOS 窗口）"""

import sys
import types

import pytest

from sit_monitor import platform_mac


def _fake_quartz(owner_names):
    """伪造一个 Quartz 模块，CGWindowListCopyWindowInfo 返回给定的 owner 名单"""
    mod = types.ModuleType("Quartz")
    mod.kCGWindowListOptionOnScreenOnly = 1
    mod.kCGWindowListExcludeDesktopElements = 16
    mod.kCGNullWindowID = 0
    mod.CGWindowListCopyWindowInfo = lambda opts, wid: [
        {"kCGWindowOwnerName": n} for n in owner_names
    ]
    return mod


def test_detect_browser_finds_firefox(monkeypatch):
    monkeypatch.setitem(sys.modules, "Quartz", _fake_quartz(["Finder", "Firefox"]))
    assert platform_mac._detect_browser() == "Firefox"


def test_detect_browser_returns_none_when_no_browser(monkeypatch):
    monkeypatch.setitem(sys.modules, "Quartz", _fake_quartz(["Finder", "Terminal"]))
    assert platform_mac._detect_browser() is None


def test_detect_browser_never_shells_out(monkeypatch):
    """回归：不得再调用 osascript/subprocess —— 那会触发 AppleEvents 授权弹窗"""
    monkeypatch.setitem(sys.modules, "Quartz", _fake_quartz(["Google Chrome"]))

    def boom(*a, **kw):
        raise AssertionError("_detect_browser 不应调用 subprocess")

    monkeypatch.setattr(platform_mac.subprocess, "run", boom)
    monkeypatch.setattr(platform_mac.subprocess, "Popen", boom)
    assert platform_mac._detect_browser() == "Google Chrome"


def test_detect_browser_survives_quartz_failure(monkeypatch):
    """Quartz 不可用时返回 None，不得抛异常（媒体暂停是非关键功能）"""
    broken = types.ModuleType("Quartz")
    monkeypatch.setitem(sys.modules, "Quartz", broken)  # 缺函数 → AttributeError
    assert platform_mac._detect_browser() is None


def test_detect_browser_ignores_none_owner(monkeypatch):
    """CGWindowList 的条目可能没有 kCGWindowOwnerName"""
    mod = _fake_quartz([])
    mod.CGWindowListCopyWindowInfo = lambda opts, wid: [
        {}, {"kCGWindowOwnerName": None}, {"kCGWindowOwnerName": "Safari"},
    ]
    monkeypatch.setitem(sys.modules, "Quartz", mod)
    assert platform_mac._detect_browser() == "Safari"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_platform_mac.py -v`

Expected: `test_detect_browser_never_shells_out` FAIL（现实现会调 subprocess.run，
被 `boom` 断言拦下）。其余可能偶然通过——因为旧实现真去问了 System Events。

- [ ] **Step 3: 替换实现**

把 `sit_monitor/platform_mac.py:82-93` 的 `_detect_browser` 整体替换为：

```python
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
```

注意：旧实现用的是子串匹配（`b.lower() in running_lower`，整个字符串里找）。
新实现改为**集合精确匹配**（`b.lower() in owners_lower`）。这是有意的收紧——
旧写法会把 "Brave Browser" 误判成 "Brave Browser" 和 "Browser" 之类的子串噪音。
`_BROWSERS` 里的名字就是 app 的真实 owner name，精确匹配更准。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_platform_mac.py -v`
Expected: 5 passed

- [ ] **Step 5: 跑全量测试确认没踩坏别的**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/ -q`
Expected: 原有测试全部仍通过（基线：实施前先跑一次记下数字）

- [ ] **Step 6: 提交**

```bash
cd ~/personal-projects/sit-position
git add sit_monitor/platform_mac.py tests/test_platform_mac.py
git commit -m "fix: _detect_browser 改用 Quartz CGWindowList，不再触发 AppleEvents 授权"
```

---

## Task 2: Firefox 按键暂停改为默认关闭的开关

**Files:**
- Modify: `sit_monitor/settings.py`（Settings dataclass 加字段）
- Modify: `sit_monitor/platform_mac.py:160-176`（`media_play_pause` 的 else 分支）
- Test: `tests/test_platform_mac.py`（追加）

**Interfaces:**
- Consumes: Task 1 的 `_detect_browser() -> str | None`
- Produces: `Settings.media_pause_firefox_keystroke: bool = False`；
  `media_play_pause(browser=None) -> bool` 签名不变。

**背景:** `platform_mac.py:168` 的 `tell application "System Events" to key code 49`
是第二处 System Events 调用。合成按键**本质上**需要 Accessibility 权限，换任何 API 都
一样——所以这里不是技术替换，而是功能取舍：默认不做，留开关。现有代码在
`_is_browser_playing_media()` 为假时本就 `return False`，该功能对 Firefox 一直是
"尽力而为"。Chrome/Safari 分支走各自 app 的 `do JavaScript`（对那些 app 的 Automation，
不碰 System Events，TCC 里无记录说明从未执行过），**保持不动**。

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_platform_mac.py`：

```python
def test_firefox_keystroke_disabled_by_default(monkeypatch):
    """默认配置下，Firefox 分支不得发按键（会要 Accessibility 权限）"""
    monkeypatch.setattr(platform_mac, "_detect_browser", lambda: "Firefox")
    monkeypatch.setattr(platform_mac, "_is_browser_playing_media", lambda: True)

    # 打桩成全新 Settings()，不读真实用户的 settings.json —— 测试必须 hermetic
    from sit_monitor.settings import Settings
    monkeypatch.setattr(platform_mac, "_load_settings", lambda: Settings())

    def boom(*a, **kw):
        raise AssertionError("默认配置下不应调用 osascript 发按键")

    monkeypatch.setattr(platform_mac.subprocess, "Popen", boom)
    assert platform_mac.media_play_pause() is False


def test_firefox_keystroke_when_opted_in(monkeypatch):
    """开关打开后恢复原行为：activate + key code 49"""
    monkeypatch.setattr(platform_mac, "_detect_browser", lambda: "Firefox")
    monkeypatch.setattr(platform_mac, "_is_browser_playing_media", lambda: True)

    from sit_monitor.settings import Settings
    s = Settings()
    s.media_pause_firefox_keystroke = True
    monkeypatch.setattr(platform_mac, "_load_settings", lambda: s)

    calls = []
    monkeypatch.setattr(platform_mac.subprocess, "Popen",
                        lambda *a, **kw: calls.append(a) or None)
    assert platform_mac.media_play_pause() is True
    assert "key code 49" in calls[0][0][2]


def test_chrome_branch_unchanged(monkeypatch):
    """Chrome 走 do JavaScript，不受本开关影响"""
    monkeypatch.setattr(platform_mac, "_detect_browser", lambda: "Google Chrome")
    calls = []
    monkeypatch.setattr(platform_mac.subprocess, "Popen",
                        lambda *a, **kw: calls.append(a) or None)
    assert platform_mac.media_play_pause() is True
    assert "System Events" not in calls[0][0][2]


def test_settings_default_is_false():
    from sit_monitor.settings import Settings
    assert Settings().media_pause_firefox_keystroke is False
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_platform_mac.py -v -k "firefox or chrome or settings_default"`
Expected: FAIL —— `AttributeError: 'Settings' object has no attribute 'media_pause_firefox_keystroke'`
以及 `test_firefox_keystroke_disabled_by_default` 被 `boom` 拦下。

- [ ] **Step 3: 加 settings 字段**

在 `sit_monitor/settings.py` 的 `Settings` dataclass 里，紧跟 `auto_pause: bool = False`
之后插入（保持该区块的分组风格）：

```python
    # 媒体暂停：Firefox 等无脚本 API 的浏览器靠合成按键，需 Accessibility 权限。
    # 默认关——开启后首次使用会弹授权框。Chrome/Safari 走 JS 直控，不受此开关影响。
    media_pause_firefox_keystroke: bool = False
```

- [ ] **Step 4: 改 `media_play_pause` 的 else 分支**

在 `sit_monitor/platform_mac.py` 顶部的 import 区（`from sit_monitor.i18n import t` 之后）加：

```python


def _load_settings():
    """延迟导入+读取设置（避免模块级循环依赖，也便于测试替换）"""
    from sit_monitor.settings import Settings
    return Settings.load()
```

然后把 `media_play_pause` 的 `else:` 分支（原 `platform_mac.py:160-168`）替换为：

```python
    else:
        # Firefox 等无脚本 API：只能 activate + 空格键。
        # 合成按键需要 Accessibility 权限，默认不做（见 settings 注释）。
        if not _load_settings().media_pause_firefox_keystroke:
            return False
        if not _is_browser_playing_media():
            return False
        script = (
            f'tell application "{target}" to activate\n'
            'delay 0.3\n'
            'tell application "System Events" to key code 49'
        )
```

注意顺序：**开关判断放在 `_is_browser_playing_media()` 之前**。后者要 fork 一次
`pmset -g assertions`，默认关的情况下没必要付这个代价。

- [ ] **Step 5: 确认 `Settings.load()` 存在**

Run: `cd ~/personal-projects/sit-position && grep -n "def load" sit_monitor/settings.py`
Expected: 有一个 `load` classmethod/staticmethod。若实际名字不同（例如 `load_settings()`
模块函数），把 Step 4 的 `_load_settings` 改成调用真实名字，并同步 Step 1 测试里的
`monkeypatch.setattr(platform_mac, "_load_settings", ...)` 保持不变（测试打的是
`_load_settings` 这个间接层，不受底层改名影响）。

- [ ] **Step 6: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_platform_mac.py -v`
Expected: 9 passed

- [ ] **Step 7: 提交**

```bash
cd ~/personal-projects/sit-position
git add sit_monitor/settings.py sit_monitor/platform_mac.py tests/test_platform_mac.py
git commit -m "feat: Firefox 按键暂停改默认关的开关，默认路径零 AppleEvents"
```

---

## Task 3: 源码回归闸——默认路径不得出现 System Events

**Files:**
- Test: `tests/test_platform_mac.py`（追加）

**Interfaces:**
- Consumes: Task 1、Task 2 的成果
- Produces: 无（纯测试）

**背景:** Task 1/2 修掉了当前的两处调用，但这个坑容易复发——下次有人要"看前台 app"
时很可能又顺手写 osascript。这个测试把约束钉在源码层面。

- [ ] **Step 1: 写测试**

追加到 `tests/test_platform_mac.py`：

```python
def test_no_system_events_outside_optin_branch():
    """回归闸：System Events 只允许出现在 Firefox 按键暂停这一处（默认关）。

    这是个源码级断言。放宽它之前请先想清楚：每一处 System Events 调用都会让
    macOS 弹 AppleEvents 授权框，而该授权按 Python 解释器的完整路径记录，
    Homebrew 每次升级 python 都会失效（历史上已重复 8 次）。
    """
    import pathlib
    src = pathlib.Path(platform_mac.__file__).read_text(encoding="utf-8")
    # 只数真实的 AppleScript 调用形态，不数散文——docstring 里解释"为什么不走
    # System Events"是有价值的文档，不该为了迁就 grep 而把话说拧。
    hits = [ln.strip() for ln in src.splitlines()
            if 'tell application "System Events"' in ln]
    # 唯一允许的一处：key code 49（受 media_pause_firefox_keystroke 开关保护）
    assert len(hits) == 1, f"新增了 System Events 调用: {hits}"
    assert "key code 49" in hits[0]
```

- [ ] **Step 2: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_platform_mac.py::test_no_system_events_outside_optin_branch -v`
Expected: PASS（Task 1 已删掉 `_detect_browser` 那处，只剩 `key code 49`）

- [ ] **Step 3: 全量测试 + 提交**

```bash
cd ~/personal-projects/sit-position
.venv/bin/python -m pytest tests/ -q
git add tests/test_platform_mac.py
git commit -m "test: 加 System Events 回归闸，防止 AppleEvents 弹窗复发"
```

---

## Task 4: Phase B 实机验证

**Files:** 无（验证 task）

**Interfaces:**
- Consumes: Task 1-3
- Produces: 一个"B 已生效"的事实判定，决定是否继续 Phase A

- [ ] **Step 1: 从源码起一个托盘实例**

```bash
cd ~/personal-projects/sit-position
SITMONITOR_ALLOW_DUP=1 .venv/bin/python -m sit_monitor --tray
```

（`SITMONITOR_ALLOW_DUP=1` 是为了绕过 `_warn_if_brew_service_installed()`——
brew 版此刻还在跑，Task 11 才会停它。）

- [ ] **Step 2: 触发一次媒体暂停路径**

打开 Firefox 播一个视频，等到久坐提醒触发（或在托盘菜单手动触发休息提醒）。

Expected: **不弹任何授权框**。视频不会被暂停（Firefox 按键暂停已默认关），这是预期行为。

- [ ] **Step 3: 确认没有新的 AppleEvents 授权记录**

```bash
sqlite3 ~/Library/Application\ Support/com.apple.TCC/TCC.db "select datetime(last_modified,'unixepoch','localtime') from access where service='kTCCServiceAppleEvents' and client like '%python%' order by last_modified desc limit 1;"
```

Expected: 最新一条时间戳仍是 `2026-10-22 07:55:46`（Phase B 之前那次），没有新增。

- [ ] **Step 4: 停掉测试实例**

Ctrl-C。

Phase B 到此结束，可以独立停在这里——弹窗已经少一半（AppleEvents 不再弹，Camera 仍会）。
Camera 那半需要 Phase A。

---

# Phase A —— 迁到 Developer ID 签名的 .app + Cask

## Task 5: `SitMonitor.spec` 版本号改为从 pyproject 动态读

**Files:**
- Modify: `SitMonitor.spec:112-117`
- Test: `tests/test_spec_version.py`（新建）

**Interfaces:**
- Consumes: 无
- Produces: 构建产物的 `CFBundleVersion` / `CFBundleShortVersionString` == `pyproject.toml` 的 version

**背景:** `SitMonitor.spec:116-117` 硬编码 `"1.5.2"`，而 `pyproject.toml:7` 是 `1.5.8`。
`sit_monitor/version.py:4` 的注释记录了这个坑咬人的原样："v1.5.3 发版漏改后者 →
运行中报 1.5.2、磁盘是 1.5.3 → app 反复弹"。`/Applications/SitMonitor.app` 那个
1.5.2 的废包就是它的产物。

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_spec_version.py`：

```python
"""PyInstaller spec 的版本号必须跟 pyproject 一致（唯一真相源）"""

import pathlib
import re
import tomllib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _pyproject_version():
    with open(ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["project"]["version"]


def test_spec_does_not_hardcode_version():
    """spec 里不得出现硬编码的 x.y.z 字面量作为 bundle 版本"""
    spec = (ROOT / "SitMonitor.spec").read_text(encoding="utf-8")
    for key in ("CFBundleVersion", "CFBundleShortVersionString"):
        m = re.search(rf'"{key}":\s*(.+?),', spec)
        assert m, f"spec 里找不到 {key}"
        value = m.group(1).strip()
        assert not re.fullmatch(r'"\d+\.\d+\.\d+"', value), \
            f"{key} 仍是硬编码字面量 {value}，应从 pyproject 读"


def test_spec_version_matches_pyproject():
    """实际执行 spec 里的 _read_version()，返回值须等于 pyproject 的 version"""
    import ast
    import os

    spec_src = (ROOT / "SitMonitor.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_src)
    fn = next((n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "_read_version"), None)
    assert fn, "spec 应定义 _read_version()"

    ns = {"os": os, "ROOT": str(ROOT)}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "<spec>", "exec"), ns)
    assert ns["_read_version"]() == _pyproject_version()


def test_spec_uses_app_version_for_both_keys():
    spec = (ROOT / "SitMonitor.spec").read_text(encoding="utf-8")
    assert '"CFBundleVersion": _APP_VERSION,' in spec
    assert '"CFBundleShortVersionString": _APP_VERSION,' in spec
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_spec_version.py -v`
Expected: `test_spec_does_not_hardcode_version` FAIL —— `CFBundleVersion 仍是硬编码字面量 "1.5.2"`

- [ ] **Step 3: 改 spec**

在 `SitMonitor.spec` 顶部的 import 区之后（`ROOT` 定义附近）加入：

```python
def _read_version():
    """版本唯一真相源是 pyproject.toml。

    历史教训（version.py:4）：spec 和 pyproject 各写一份版本号，v1.5.3 发版时
    漏改 spec → 运行中报 1.5.2、磁盘是 1.5.3 → 自更新逻辑反复提示有新版。
    """
    import tomllib
    with open(os.path.join(ROOT, "pyproject.toml"), "rb") as f:
        return tomllib.load(f)["project"]["version"]


_APP_VERSION = _read_version()
```

然后把 `info_plist` 里的两行改为：

```python
        "CFBundleVersion": _APP_VERSION,
        "CFBundleShortVersionString": _APP_VERSION,
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_spec_version.py -v`
Expected: 3 passed

- [ ] **Step 5: 提交**

```bash
cd ~/personal-projects/sit-position
git add SitMonitor.spec tests/test_spec_version.py
git commit -m "fix: spec 版本号从 pyproject 动态读，消除 1.5.2/1.5.8 漂移"
```

---

## Task 6: 新建 `autostart.py` —— 开机自启的纯逻辑模块

**Files:**
- Create: `sit_monitor/autostart.py`
- Test: `tests/test_autostart.py`（新建）

**Interfaces:**
- Consumes: 无
- Produces:
  - `LABEL = "com.zoubenjia.sitmonitor"`
  - `LEGACY_LABELS = ("homebrew.mxcl.sit-monitor",)`
  - `plist_path() -> str`
  - `is_enabled() -> bool`
  - `enable(exe_path: str | None = None) -> None`
  - `disable() -> None`
  - `legacy_loaded() -> str | None`（返回已加载的旧 label，没有则 None）

**背景:** 现在自启靠 formula 生成的 `homebrew.mxcl.sit-monitor.plist` + wrapper 脚本
`sit-monitor-service`。废掉 formula 后这套没了，改由程序自己管。`tray.py` 已有 1441 行，
不宜再塞逻辑进去——把可测的纯逻辑独立成模块，tray 只做接线（Task 7）。

`LimitLoadToSessionType = Aqua` 必须保留：现有 formula 的注释说明这是菜单栏图标可见的
必要条件。

- [ ] **Step 1: 写失败的测试**

创建 `tests/test_autostart.py`：

```python
"""开机自启 plist 的读写（全部在 tmp_path 里，不碰真实 LaunchAgents）"""

import plistlib

import pytest

from sit_monitor import autostart


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(autostart, "_launch_agents_dir", lambda: str(agents))
    # 零真实副作用：不得真的动用户的 launchd
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: None)
    return agents


def test_disabled_when_no_plist(fake_home):
    assert autostart.is_enabled() is False


def test_enable_writes_plist(fake_home):
    autostart.enable("/Applications/SitMonitor.app/Contents/MacOS/SitMonitor")
    p = fake_home / "com.zoubenjia.sitmonitor.plist"
    assert p.exists()
    with open(p, "rb") as f:
        d = plistlib.load(f)
    assert d["Label"] == "com.zoubenjia.sitmonitor"
    assert d["ProgramArguments"] == [
        "/Applications/SitMonitor.app/Contents/MacOS/SitMonitor", "--tray"]
    # 菜单栏图标可见的必要条件（沿用旧 formula 的结论）
    assert d["LimitLoadToSessionType"] == "Aqua"
    assert d["RunAtLoad"] is True


def test_enable_then_is_enabled(fake_home):
    autostart.enable("/x/SitMonitor")
    assert autostart.is_enabled() is True


def test_disable_removes_plist(fake_home):
    autostart.enable("/x/SitMonitor")
    autostart.disable()
    assert autostart.is_enabled() is False
    assert not (fake_home / "com.zoubenjia.sitmonitor.plist").exists()


def test_disable_is_idempotent(fake_home):
    autostart.disable()   # 不存在时也不该抛
    autostart.disable()


def test_label_is_bundle_id():
    """plist label 必须跟 bundle identifier 一致，TCC 与 launchd 才对得上"""
    assert autostart.LABEL == "com.zoubenjia.sitmonitor"


def test_legacy_label_recognised(monkeypatch):
    monkeypatch.setattr(autostart, "_launchctl_list",
                        lambda: "123\t0\thomebrew.mxcl.sit-monitor\n")
    assert autostart.legacy_loaded() == "homebrew.mxcl.sit-monitor"


def test_legacy_absent(monkeypatch):
    monkeypatch.setattr(autostart, "_launchctl_list", lambda: "123\t0\tcom.apple.foo\n")
    assert autostart.legacy_loaded() is None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_autostart.py -v`
Expected: FAIL —— `ModuleNotFoundError: No module named 'sit_monitor.autostart'`

- [ ] **Step 3: 写实现**

创建 `sit_monitor/autostart.py`：

```python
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


def enable(exe_path=None):
    """写 plist 并加载。exe_path 默认指向 /Applications 里的 bundle。"""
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
    _launchctl("load", "-w", p)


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
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_autostart.py -v`
Expected: 8 passed

- [ ] **Step 5: 提交**

```bash
cd ~/personal-projects/sit-position
git add sit_monitor/autostart.py tests/test_autostart.py
git commit -m "feat: 新增 autostart 模块，自启不再依赖 brew formula 生成的 plist"
```

---

## Task 7: 托盘菜单接线「开机自启」开关

**Files:**
- Modify: `sit_monitor/tray.py`（`_menu_advanced` 构建处 + 新增回调）
- Modify: `sit_monitor/i18n/zh.py`、`sit_monitor/i18n/en.py`
- Test: `tests/test_autostart.py`（追加 i18n 键存在性测试）

**Interfaces:**
- Consumes: Task 6 的 `autostart.is_enabled() / enable() / disable()`
- Produces: 托盘进阶菜单里一个带勾选态的「开机自启」项

**背景:** `tray.py` 的菜单项写法见 `tray.py:138`（`rumps.MenuItem(t("tray.menu.advanced_mode"), callback=self._toggle_mode)`），
回调写法见 `_toggle_mode`。i18n 键放 `sit_monitor/i18n/{zh,en}.py`，格式见两文件的第 74 行。
放进 `_menu_advanced`（不放精简菜单——这是低频设置项）。

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_autostart.py`：

```python
def test_i18n_keys_exist_in_both_languages():
    from sit_monitor.i18n import en, zh
    for key in ("tray.menu.autostart", "tray.autostart.enabled",
                "tray.autostart.disabled"):
        assert key in zh.STRINGS, f"zh 缺 {key}"
        assert key in en.STRINGS, f"en 缺 {key}"
```

（字典名已核实：`i18n/zh.py:3` 与 `i18n/en.py` 都是 `STRINGS: dict[str, str]`，
`i18n/__init__.py:18` 通过 `mod.STRINGS` 读取。）

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_autostart.py::test_i18n_keys_exist_in_both_languages -v`
Expected: FAIL —— `zh 缺 tray.menu.autostart`

- [ ] **Step 3: 加 i18n 键**

`sit_monitor/i18n/zh.py`（放在 `tray.menu.advanced_mode` 附近）：

```python
    "tray.menu.autostart": "🚀 开机自启",
    "tray.autostart.enabled": "已开启开机自启",
    "tray.autostart.disabled": "已关闭开机自启",
```

`sit_monitor/i18n/en.py`：

```python
    "tray.menu.autostart": "\U0001F680 Start at Login",
    "tray.autostart.enabled": "Start at login enabled",
    "tray.autostart.disabled": "Start at login disabled",
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_autostart.py -v`
Expected: 9 passed

- [ ] **Step 5: 接线菜单项**

在 `tray.py` 的 `_menu_advanced` 里，紧邻 `rumps.MenuItem(t("tray.menu.advanced_mode"), ...)`
的位置插入：

```python
            self._mi_autostart,
```

并在 `_menu_advanced` 构建 MenuItem 的区块里（与 `self._mi_refresh = ...` 同处）加：

```python
        self._mi_autostart = rumps.MenuItem(
            t("tray.menu.autostart"), callback=self._toggle_autostart)
        self._mi_autostart.state = autostart.is_enabled()
```

在 `tray.py` 顶部 import 区加 `from sit_monitor import autostart`。

新增回调（放在 `_toggle_mode` 旁边，保持风格一致）：

```python
    def _toggle_autostart(self, sender):
        """开/关开机自启（写 ~/Library/LaunchAgents/com.zoubenjia.sitmonitor.plist）"""
        if autostart.is_enabled():
            autostart.disable()
            msg = t("tray.autostart.disabled")
        else:
            autostart.enable()
            msg = t("tray.autostart.enabled")
        sender.state = autostart.is_enabled()
        rumps.notification("Sit Monitor", msg, "")
```

- [ ] **Step 6: 实机验证菜单项**

```bash
cd ~/personal-projects/sit-position
SITMONITOR_ALLOW_DUP=1 .venv/bin/python -m sit_monitor --tray
```

在托盘菜单切到进阶模式，点「开机自启」两次（开→关），确认：
- 勾选态跟着变
- `ls ~/Library/LaunchAgents/com.zoubenjia.sitmonitor.plist` 出现又消失
- 结束时**保持关闭**（真正开启放在 Task 11 的迁移步骤里做）

- [ ] **Step 7: 提交**

```bash
cd ~/personal-projects/sit-position
git add sit_monitor/tray.py sit_monitor/i18n/zh.py sit_monitor/i18n/en.py tests/test_autostart.py
git commit -m "feat: 托盘加开机自启开关，替代 sit-monitor-service 脚本"
```

---

## Task 8: `__main__.py` 去掉硬编码的 brew plist 名

**Files:**
- Modify: `sit_monitor/__main__.py:178-209`
- Test: `tests/test_autostart.py`（追加）

**Interfaces:**
- Consumes: Task 6 的 `autostart.legacy_loaded()`
- Produces: `_warn_if_brew_service_installed()` 改名为 `_warn_if_other_service_running()`，行为不变但 label 来源改为 `autostart` 模块

**背景:** `__main__.py:203` 硬编码 `"homebrew.mxcl.sit-monitor"`。该函数的历史教训值得保留
（注释说：源码实例抢锁挡住自启版，僵死过 9 天用户却以为在监控）。现在 label 有两个来源
（新的 `com.zoubenjia.sitmonitor`、旧的 brew label），判断逻辑收到 `autostart` 模块里。

- [ ] **Step 1: 写失败的测试**

追加到 `tests/test_autostart.py`：

```python
def test_main_has_no_hardcoded_brew_label():
    """回归：plist label 的真相源只能是 autostart 模块"""
    import pathlib
    from sit_monitor import __main__ as m
    src = pathlib.Path(m.__file__).read_text(encoding="utf-8")
    assert "homebrew.mxcl.sit-monitor" not in src, \
        "__main__.py 不应硬编码 brew label，用 autostart.legacy_loaded()"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/test_autostart.py::test_main_has_no_hardcoded_brew_label -v`
Expected: FAIL

- [ ] **Step 3: 改实现**

把 `sit_monitor/__main__.py:178-209` 的 `_warn_if_brew_service_installed` 整体替换为：

```python
def _warn_if_other_service_running():
    """源码实例抢锁会挡住自启版，这里主动拦一道。

    历史教训：登录时被终端会话恢复拉起的源码实例先占了单实例锁，
    自启的 LaunchAgent(KeepAlive) 每次启动都被挡下（日志刷"已在运行"），
    而那个源码实例还僵死过 9 天——用户以为程序在跑，其实早就没监控了。
    设 SITMONITOR_ALLOW_DUP=1 可跳过（明确知道自己在做什么时）。
    """
    from sit_monitor import autostart
    from sit_monitor.paths import is_bundled
    if is_bundled() or os.environ.get("SITMONITOR_ALLOW_DUP"):
        return
    # 只有从项目源码跑才检查（装好的可执行文件不在项目目录下）
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.exists(os.path.join(here, "pyproject.toml")):
        return

    legacy = autostart.legacy_loaded()
    if legacy:
        print(f"检测到旧的 Homebrew 版服务正在运行（{legacy}）。")
        print("从源码再起一个实例会抢占单实例锁、两边互相挡。")
        print(f"请先停掉它：launchctl unload ~/Library/LaunchAgents/{legacy}.plist")
        print("（或设 SITMONITOR_ALLOW_DUP=1 跳过此检查）")
        sys.exit(1)

    if autostart.LABEL in autostart._launchctl_list():
        print(f"检测到已安装的版本正在运行（{autostart.LABEL}）。")
        print("从源码再起一个实例会抢占单实例锁、两边互相挡。")
        print("请先在托盘菜单里关掉「开机自启」，或设 SITMONITOR_ALLOW_DUP=1 跳过。")
        sys.exit(1)
```

同时把 `_acquire_lock()` 里的调用（原 `__main__.py:219`）从
`_warn_if_brew_service_installed()` 改为 `_warn_if_other_service_running()`。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd ~/personal-projects/sit-position && .venv/bin/python -m pytest tests/ -q`
Expected: 全部通过

- [ ] **Step 5: 提交**

```bash
cd ~/personal-projects/sit-position
git add sit_monitor/__main__.py tests/test_autostart.py
git commit -m "refactor: 单实例检查的 label 来源收到 autostart 模块，去掉硬编码"
```

---

## Task 9: 改造 `build_signed.sh` —— 跳过公证、加验证闸、发 Release

**Files:**
- Modify: `build_signed.sh`

**Interfaces:**
- Consumes: Task 5 的 `_APP_VERSION`（构建产物版本正确）
- Produces: `dist/SitMonitor-macOS.dmg`（Developer ID 签名）+ 打印到 stdout 的 sha256，供 Task 10 的 Cask 使用

**背景:** 现有 `build_signed.sh` 已经做了九成：逐个重签 `.so`/`.dylib`（由内向外）、
用 `build-resources/entitlements.plist`、调 `build_app.sh` 和 `build_dmg.sh`。
需要改三处：① 公证已被 Apple 协议过期堵死（`403 A required agreement is missing or
has expired`），加 `SKIP_NOTARIZE` 并默认跳过；② 加实跑验证（见下）；③ 末尾输出 sha256
并可选上传 Release。

**为什么必须实跑验证：** `Formula/sit-monitor.rb` 的注释记录过——对 wheel 里的 dylib
做 relocation 会破坏签名 → macOS AMFI 拒绝加载 → 一 import 就 SIGKILL
（`launchctl status=-9`），表现为菜单栏图标反复闪退。2026-09-08 实测需重签全部约 97 个库。
PyInstaller 自己也改 dylib 的 `install_name`，所以 `codesign --verify` 通过**不等于**跑得起来。

- [ ] **Step 1: 读现有脚本，确认改造点**

Run: `cd ~/personal-projects/sit-position && cat build_signed.sh`

记下：公证步骤是第几步、`build_dmg.sh` 在哪一步调用、脚本有几个 step 标号需要重编号。

- [ ] **Step 2: 加公证开关**

把脚本里的公证步骤（`xcrun notarytool submit` 及其后的 `stapler`）整段包进：

```bash
if [ "${SKIP_NOTARIZE:-1}" = "1" ]; then
    echo "[skip] 跳过公证（Apple 开发者协议过期：403 A required agreement is missing）"
    echo "       签名有效即满足 TCC 需求；装后需一次 xattr -dr com.apple.quarantine。"
else
    # ... 原有的 notarytool / stapler 步骤 ...
fi
```

注意默认值是 `1`（默认跳过）。

- [ ] **Step 3: 加验证闸**

在 `build_dmg.sh` 调用**之前**插入：

```bash
echo "[verify] 签名校验..."
codesign --verify --strict --deep --verbose=2 "$APP" || { echo "[!] 签名校验失败"; exit 1; }

# 必须是 Developer ID，不能是 adhoc —— adhoc 的 TCC 授权按 cdhash 记，
# 每次重建就失效，等于没解决问题。
if codesign -dv "$APP" 2>&1 | grep -q "Signature=adhoc"; then
    echo "[!] 产物是 adhoc 签名，TCC 授权不会稳定。检查 IDENTITY 是否生效。"
    exit 1
fi

echo "[verify] Gatekeeper 评估（预期报 notarization 缺失，签名本身须有效）..."
spctl -a -vv "$APP" 2>&1 | sed 's/^/        /' || true

echo "[verify] 实跑 60 秒，确认 AMFI 没杀进程、姿势检测线程活着..."
# 用隔离的 TMPDIR：单实例锁走 tempfile.gettempdir()，而 macOS 上那是 $TMPDIR
# (/var/folders/.../T/) 而非 /tmp。若沿用默认 TMPDIR，已在运行的那个实例(迁移前是
# brew 版)会持锁，新进程立刻 print("sit_monitor 已在运行") 并 **sys.exit(0)**，
# 闸门会误判为"进程死亡 → 疑似 AMFI"，白查一轮签名。
VERIFY_TMP=$(mktemp -d)
VERIFY_LOG="$VERIFY_TMP/run.log"
TMPDIR="$VERIFY_TMP" "$APP/Contents/MacOS/SitMonitor" --tray >"$VERIFY_LOG" 2>&1 &
RUN_PID=$!
sleep 60
if kill -0 "$RUN_PID" 2>/dev/null; then
    kill "$RUN_PID" 2>/dev/null || true
    echo "[verify] 实跑通过（存活 60s）。"
else
    wait "$RUN_PID" 2>/dev/null
    RC=$?
    echo "[!] 进程在 60 秒内退出，退出码 $RC"
    echo "--- 运行日志 ---"; cat "$VERIFY_LOG"; echo "--- 日志结束 ---"
    case "$RC" in
      137|-9)
        echo "[!] SIGKILL —— 极可能是 AMFI 拒载。检查是否所有 .so/.dylib 都重签了"
        echo "    (2026-09-08 实测需重签 cv2/.dylibs/ 下约 97 个库，只签主 .so 无效)"
        exit 1 ;;
      0)
        if grep -q "已在运行" "$VERIFY_LOG"; then
            echo "[!] 闸门不确定：撞上了单实例锁（TMPDIR 隔离没生效？）"
            echo "    请先停掉正在运行的实例再重跑，不要据此判断签名有问题"
        else
            echo "[!] 干净退出但不该退出——读上面日志"
        fi
        exit 1 ;;
      *)
        echo "[!] 非预期退出码，读上面日志判断"
        exit 1 ;;
    esac
fi
```

- [ ] **Step 4: 末尾输出 sha256 与上传提示**

在脚本最后加：

```bash
# 发布用的文件名必须是 SitMonitor-macOS.dmg —— 从 v1.5.2 起每个 Release 的资产都叫
# 这个名字，Cask 的 url 和 updater.py 的下载链接都依赖它。而 build_dmg.sh 产出的是
# dist/SitMonitor.dmg，两者不一致，必须在此改名，否则 Cask 的 url 404。
RELEASE_DMG="dist/SitMonitor-macOS.dmg"
mv -f "$DMG" "$RELEASE_DMG"

SHA=$(shasum -a 256 "$RELEASE_DMG" | awk '{print $1}')
VER=$(python3 -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
echo
echo "=== 构建完成 ==="
echo "DMG:     $RELEASE_DMG"
echo "版本:    $VER"
echo "sha256:  $SHA"
echo
echo "下一步（手工，确认无误后执行）："
echo "  gh release upload v$VER $RELEASE_DMG --clobber"
echo "  然后把 sha256 填进 tap 的 Casks/sit-monitor.rb"
```

**刻意不自动上传** —— 发 Release 是对外动作，留给人确认。

- [ ] **Step 5: 跑一次完整构建**

```bash
cd ~/personal-projects/sit-position
bash build_signed.sh
```

Expected: 走完构建→签名→校验→实跑 60s→出 DMG，最后打印 sha256。
耗时估计 5-15 分钟（PyInstaller 打 189M + 签 ~97 个库 + 实跑 60s）。

若实跑步骤失败且退出码是 -9：说明仍有二进制没签到。检查签名循环的 `find` 范围是否
覆盖了 `Contents/Resources` 下的 `.dylib`（那里有近百个）。

- [ ] **Step 6: 确认产物文件名与签名身份**

```bash
ls -l /Users/zoubenjia/personal-projects/sit-position/dist/SitMonitor-macOS.dmg
```

Expected: 文件存在。名字必须是 `SitMonitor-macOS.dmg`（不是 `SitMonitor.dmg`）——
Cask 的 `url` 与历史 Release 资产名都是这个，不一致会让 Cask 下载 404。

- [ ] **Step 6b: 确认产物是 Developer ID 而非 adhoc**

```bash
codesign -dv /Users/zoubenjia/personal-projects/sit-position/dist/SitMonitor.app 2>&1 | grep -E "Authority|TeamIdentifier|Signature"
```

Expected: 出现 `Authority=Developer ID Application: Benjia Zou (Z7GYVJPHBQ)`
和 `TeamIdentifier=Z7GYVJPHBQ`，**不**出现 `Signature=adhoc`。

- [ ] **Step 7: 提交**

```bash
cd ~/personal-projects/sit-position
git add build_signed.sh
git commit -m "build: 跳过失效的公证、加签名与实跑验证闸、输出 sha256"
```

---

## Task 10: 新建 Cask，删除 Formula

**Files:**
- Create: `/opt/homebrew/Library/Taps/zoubenjia/homebrew-tap/Casks/sit-monitor.rb`
- Delete: `/opt/homebrew/Library/Taps/zoubenjia/homebrew-tap/Formula/sit-monitor.rb`

**Interfaces:**
- Consumes: Task 9 输出的 DMG + sha256，以及已上传的 GitHub Release asset
- Produces: `brew install --cask zoubenjia/tap/sit-monitor` 可用（装后需一次 xattr 去隔离）

**背景:** 这是**另一个 git 仓库**（remote `github.com/zoubenjia/homebrew-tap`，分支 main）。
Cask 的 `binary` stanza 负责 CLI 入口；`zap` 负责彻底清理。`uninstall launchctl:` 让
`brew uninstall` 自动停掉自启。

**前置：Task 9 的 DMG 必须已经上传到对应 tag 的 Release。**

- [ ] **Step 1: 确认 Release asset 已就位并取 sha256**

```bash
cd ~/personal-projects/sit-position
VER=$(python3 -c "import tomllib;print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])")
gh release view "v$VER" --json assets -q '.assets[].name'
shasum -a 256 dist/SitMonitor-macOS.dmg
```

Expected: asset 列表含 `SitMonitor-macOS.dmg`，且其 sha256 与本地一致。

- [ ] **Step 2: 写 Cask**

```bash
mkdir -p /opt/homebrew/Library/Taps/zoubenjia/homebrew-tap/Casks
```

创建 `Casks/sit-monitor.rb`（把 `<VERSION>` 和 `<SHA256>` 换成 Step 1 的实际值）：

```ruby
cask "sit-monitor" do
  version "<VERSION>"
  sha256 "<SHA256>"

  url "https://github.com/zoubenjia/sit-position/releases/download/v#{version}/SitMonitor-macOS.dmg"
  name "Sit Monitor"
  desc "Posture monitor using MacBook camera with MediaPipe Pose detection"
  homepage "https://github.com/zoubenjia/sit-position"

  # 从 Formula 迁来的原因（2026-10-22）：
  # formula 用 Homebrew venv 跑，进程身份是 Cellar 里的 python3.12，TCC 按完整
  # 路径记授权 → 每次 brew 升级 python@3.12 都换路径 → 摄像头/自动化授权失效，
  # 反复弹窗（已重复 8 次）。改为装 Developer ID 签名的 .app：TCC 按 bundle 的
  # designated requirement 记授权，稳定不变。
  #
  # 另一个消失的坑：formula 时代 brew 对 wheel 里的 dylib 做 relocation 破坏签名，
  # 被 AMFI 拒载导致闪退，需要 post_install 重签约 97 个库。Cask 装预构建包，
  # brew 完全不碰二进制，该故障模式不存在。
  depends_on macos: ">= :big_sur"

  app "SitMonitor.app"
  binary "#{appdir}/SitMonitor.app/Contents/MacOS/SitMonitor", target: "sit-monitor"

  uninstall launchctl: "com.zoubenjia.sitmonitor",
            quit:      "com.zoubenjia.sitmonitor"

  # 刻意不 zap 数据目录的 history：2026-09-08 曾因数据放在 Cellar 被 cleanup
  # 删除而丢过历史，靠 APFS 快照救回。只清缓存与日志，history 留给用户自己决定。
  zap trash: [
    "~/Library/LaunchAgents/com.zoubenjia.sitmonitor.plist",
    "~/Library/Logs/SitMonitor",
  ]

  caveats <<~EOS
    本包用 Developer ID 签名但**未公证**（Apple 开发者协议过期，notarytool 返回 403）。
    Homebrew 会无条件给下载的包打上隔离属性，Gatekeeper 随后会拒绝启动。
    （Homebrew 7 起已移除 --no-quarantine，传它会报 invalid option。）

    安装后执行一次：

      xattr -dr com.apple.quarantine /Applications/SitMonitor.app

    只需一次。此后 brew upgrade --cask 会延续未隔离状态并校验签名身份未变。

    首次运行需授权摄像头：系统设置 > 隐私与安全性 > 摄像头。
    开机自启在托盘菜单里开启（进阶模式 > 开机自启）。
  EOS
end
```

- [ ] **Step 3: 删 Formula**

```bash
cd /opt/homebrew/Library/Taps/zoubenjia/homebrew-tap
git rm Formula/sit-monitor.rb
```

- [ ] **Step 4: 本地校验 Cask 语法**

```bash
brew audit --cask --new zoubenjia/tap/sit-monitor 2>&1 | tail -20
brew info --cask zoubenjia/tap/sit-monitor
```

Expected: `brew info` 正确显示版本与 URL。`brew audit` 可能对 `--new` 的
第三方 tap 报一些风格建议，**只要没有 error 即可**（这是私有 tap，不投 homebrew-cask）。

- [ ] **Step 5: 提交 tap**

```bash
cd /opt/homebrew/Library/Taps/zoubenjia/homebrew-tap
git add Casks/sit-monitor.rb
git commit -m "sit-monitor: 改为 Cask 装签名 .app（根治 TCC 授权随 python 升级失效）"
git push
```

---

## Task 11: CI 的 macOS job 降级为不发布的烟雾测试

**Files:**
- Modify: `.github/workflows/build.yml:51-80`

**Interfaces:**
- Consumes: 无
- Produces: CI 不再产出可能被误当正式版的 adhoc 包

**背景:** 现在 CI 的 macOS job 跑 PyInstaller + hdiutil 后 `upload-artifact`。由于
`SitMonitor.spec:89` 是 `codesign_identity=None` 且 CI 无 codesign 步骤，产物是 adhoc 签名
——这正是 Releases 上 v1.5.8 那个 DMG 的来历。Developer ID 签名改为本机做（私钥不出本机），
所以 CI 不该再产出发布件，但保留编译检查有价值。Windows job **不动**。

- [ ] **Step 1: 改 job**

把 `.github/workflows/build.yml` 里 macOS job 的 `Create DMG` 与 `upload-artifact`
两步删掉，并把 job 名与 `Build macOS app` 步骤改为：

```yaml
      # 只验证能编译通过，不产出发布件。
      # macOS 正式包改为本机构建+Developer ID 签名（私钥不出本机），见 build_signed.sh。
      # CI 产出的是 adhoc 签名包，TCC 授权按 cdhash 记、每次重建失效，不能当正式版发。
      - name: Build macOS app (smoke test only, no release artifact)
        run: python -m PyInstaller SitMonitor.spec --noconfirm

      - name: Verify bundle exists
        run: test -d dist/SitMonitor.app && echo "bundle OK"
```

- [ ] **Step 2: 确认没有别的 job 依赖这个 artifact**

Run: `cd ~/personal-projects/sit-position && grep -n "SitMonitor-macOS\|download-artifact\|needs:" .github/workflows/build.yml`
Expected: 确认 `release` job（若有）不再引用 `SitMonitor-macOS` artifact。
若有引用，把该引用一并删掉，并在 release job 的说明里写明 macOS 包改为手工上传。

- [ ] **Step 3: 提交**

```bash
cd ~/personal-projects/sit-position
git add .github/workflows/build.yml
git commit -m "ci: macOS job 降级为烟雾测试，不再产出 adhoc 签名的发布件"
```

---

## Task 12: 一次性迁移与验收

**Files:** 无（运维 task）

**Interfaces:**
- Consumes: Task 1-11 全部
- Produces: 验收判据的实测结果

**本 task 全是对真实环境的破坏性操作，必须由人逐条确认后执行。**
执行者是 AI 时：**只输出命令，不自动执行**，每条之间等用户确认。

- [ ] **Step 1: 记录迁移前状态（出问题时的回退依据）**

```bash
brew list --versions sit-monitor > /tmp/sitmon-before.txt
launchctl list | grep -i sit >> /tmp/sitmon-before.txt
ls -l ~/Library/Application\ Support/SitMonitor/ >> /tmp/sitmon-before.txt
cat /tmp/sitmon-before.txt
```

- [ ] **Step 2: 停旧的 brew 自启**

```bash
launchctl unload ~/Library/LaunchAgents/homebrew.mxcl.sit-monitor.plist
rm ~/Library/LaunchAgents/homebrew.mxcl.sit-monitor.plist
```

- [ ] **Step 3: 卸载 formula 版**

```bash
brew uninstall sit-monitor
```

Expected: 成功。数据目录 `~/Library/Application Support/SitMonitor/` **不受影响**
（数据从来不在 Cellar 里，见 formula 注释与 `paths.py:27-30`）。

- [ ] **Step 4: 删掉 2026-07-09 那个 adhoc 废包**

```bash
ls -ld /Applications/SitMonitor.app
```

确认是 189M / 1.5.2 的旧包之后：

```bash
rm -rf /Applications/SitMonitor.app
```

- [ ] **Step 5: 装 Cask**

```bash
brew untap zoubenjia/tap && brew tap zoubenjia/tap
brew install --cask zoubenjia/tap/sit-monitor
xattr -dr com.apple.quarantine /Applications/SitMonitor.app
```

（先 untap/tap 是为了让 brew 忘掉已删除的 formula，避免 "sit-monitor 既是 formula
又是 cask" 的歧义报错。）

- [ ] **Step 6: 确认装好的是 Developer ID 签名**

```bash
codesign -dv /Applications/SitMonitor.app 2>&1 | grep -E "Authority|TeamIdentifier"
```

Expected: `Authority=Developer ID Application: Benjia Zou (Z7GYVJPHBQ)`、`TeamIdentifier=Z7GYVJPHBQ`

- [ ] **Step 7: 首次运行并授权摄像头**

```bash
open -a SitMonitor
```

弹摄像头授权框时点允许。确认菜单栏图标出现。

- [ ] **Step 8: 确认 TCC 这次记的是 bundle id**

```bash
sqlite3 ~/Library/Application\ Support/com.apple.TCC/TCC.db "select service,client,client_type,auth_value from access where client like '%sitmonitor%';"
```

Expected: 出现 `kTCCServiceCamera|com.zoubenjia.sitmonitor|0|2`。
`client_type=0` 表示按 bundle id 记——**这正是整件事的目标**。
若 client 仍是某个文件路径，说明签名的 designated requirement 有问题，停下来排查。

- [ ] **Step 9: 开启开机自启**

托盘菜单 > 进阶模式 > 开机自启。然后确认：

```bash
launchctl list | grep sitmonitor
ls -l ~/Library/LaunchAgents/com.zoubenjia.sitmonitor.plist
```

- [ ] **Step 10: 验收 —— 升级 python 不再使授权失效**

这是 spec 第 2 节的判据：

```bash
brew reinstall python@3.12
```

然后重启 SitMonitor（托盘退出 → `open -a SitMonitor`），确认：
- **不弹任何授权框**
- 摄像头正常工作、姿势检测在跑

- [ ] **Step 11: 确认 TCC 没有新增条目**

```bash
sqlite3 ~/Library/Application\ Support/com.apple.TCC/TCC.db "select service,client,datetime(last_modified,'unixepoch','localtime') from access where client like '%sitmonitor%' or client like '%python3.12%' order by last_modified desc limit 5;"
```

Expected: `com.zoubenjia.sitmonitor` 的条目时间戳是 Step 7 那次，**没有因为
`brew reinstall python@3.12` 而新增或变化**。python3.12 的老条目保持不动（惰性垃圾，
路径已不存在，不影响）。

**到这一步，验收判据达成。**

- [ ] **Step 12: 合并分支**

```bash
cd ~/personal-projects/sit-position
.venv/bin/python -m pytest tests/ -q
git checkout main && git merge --no-ff design/sitmonitor-cask-tcc
```

是否 push 由用户决定。

---

## 范围外（不在本计划内）

- 修复 Apple 开发者协议 / 恢复公证能力（见 spec 6.1）。不修则 Cask 安装永远需要
  一次 `xattr -dr com.apple.quarantine`。要分发给他人时才变成阻塞项。
- Windows 侧打包（`SitMonitor_win.spec`、CI windows job）。
- 仓库里 70+ 个 `CLAUDE.md.backup.*` 的清理。
- TCC 里 11 条 python3.12 残留记录的清除（`tccutil` 不支持按路径删单条，
  整个 service 重置代价更大；路径已不存在，留着无害）。
