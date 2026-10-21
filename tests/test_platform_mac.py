"""platform_mac 的浏览器检测与媒体暂停（不依赖真实 macOS 窗口）"""

import sys
import types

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


def test_firefox_keystroke_disabled_logs_debug(monkeypatch, caplog):
    """spec §4.2：关闭时直接放弃暂停并记一条 debug 日志（而不是静默返回）"""
    monkeypatch.setattr(platform_mac, "_detect_browser", lambda: "Firefox")
    monkeypatch.setattr(platform_mac, "_is_browser_playing_media", lambda: True)

    from sit_monitor.settings import Settings
    monkeypatch.setattr(platform_mac, "_load_settings", lambda: Settings())

    with caplog.at_level("DEBUG", logger="sit_monitor.platform_mac"):
        assert platform_mac.media_play_pause() is False
    assert any("Firefox" in r.message or "放弃暂停" in r.message
               for r in caplog.records), caplog.text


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
