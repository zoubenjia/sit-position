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
