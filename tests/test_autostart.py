"""开机自启 plist 的读写（全部在 tmp_path 里，不碰真实 LaunchAgents）"""

import plistlib
from unittest.mock import Mock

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
    # 默认 fixture 的 _launchctl 返回 None，所以 enable() 返回 False
    result = autostart.enable("/Applications/SitMonitor.app/Contents/MacOS/SitMonitor")
    assert result is False  # launchctl 失败了
    p = fake_home / "com.zoubenjia.sitmonitor.plist"
    assert p.exists()  # 但 plist 仍然被写入
    with open(p, "rb") as f:
        d = plistlib.load(f)
    assert d["Label"] == "com.zoubenjia.sitmonitor"
    assert d["ProgramArguments"] == [
        "/Applications/SitMonitor.app/Contents/MacOS/SitMonitor", "--tray"]
    # 菜单栏图标可见的必要条件（沿用旧 formula 的结论）
    assert d["LimitLoadToSessionType"] == "Aqua"
    assert d["RunAtLoad"] is True


def test_enable_then_is_enabled(fake_home):
    # 即使 launchctl 失败，plist 仍然被写入
    result = autostart.enable("/x/SitMonitor")
    assert result is False  # launchctl 失败了（fixture 的 _launchctl 返回 None）
    assert autostart.is_enabled() is True  # 但 is_enabled() 看 plist 文件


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


def test_enable_returns_true_when_launchctl_succeeds(fake_home, monkeypatch):
    """launchctl load -w 成功时，enable() 返回 True"""
    success_result = Mock(returncode=0)
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: success_result)

    result = autostart.enable("/x/SitMonitor")
    assert result is True
    # plist 也应该被写入
    assert (fake_home / "com.zoubenjia.sitmonitor.plist").exists()


def test_enable_returns_false_when_launchctl_fails_with_nonzero(fake_home, monkeypatch):
    """launchctl load -w 返回非零 returncode 时，enable() 返回 False"""
    failed_result = Mock(returncode=1)
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: failed_result)

    result = autostart.enable("/x/SitMonitor")
    assert result is False
    # plist 仍然应该被写入（启用配置，但 load 失败）
    assert (fake_home / "com.zoubenjia.sitmonitor.plist").exists()


def test_enable_returns_false_when_launchctl_returns_none(fake_home, monkeypatch):
    """launchctl 返回 None（异常）时，enable() 返回 False"""
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: None)

    result = autostart.enable("/x/SitMonitor")
    assert result is False
    # plist 仍然应该被写入
    assert (fake_home / "com.zoubenjia.sitmonitor.plist").exists()


def test_i18n_keys_exist_in_both_languages():
    from sit_monitor.i18n import en, zh
    for key in ("tray.menu.autostart", "tray.autostart.enabled",
                "tray.autostart.enabled_not_loaded", "tray.autostart.disabled"):
        assert key in zh.STRINGS, f"zh 缺 {key}"
        assert key in en.STRINGS, f"en 缺 {key}"


def test_disable_does_not_unload(fake_home, monkeypatch):
    """FIX1 回归：disable() 绝不能调用 unload / bootout ——那会杀掉当前正在跑的
    进程（如果它本身就是这个 launchd job）。只能用 launchctl disable 标记禁用。"""
    calls = []
    monkeypatch.setattr(autostart, "_launchctl",
                        lambda *a: calls.append(a) or None)

    autostart.enable("/x/SitMonitor")
    calls.clear()
    autostart.disable()

    for call in calls:
        assert call[0] != "unload", f"disable() 不该调用 unload: {call}"
        assert call[0] != "bootout", f"disable() 不该调用 bootout: {call}"


def test_disable_calls_launchctl_disable_with_domain_target(fake_home, monkeypatch):
    """disable() 必须调用 `launchctl disable gui/$UID/<label>`，
    真正阻止下次登录自启（而不仅仅是删掉 plist 文件）。"""
    import os as _os
    calls = []
    monkeypatch.setattr(autostart, "_launchctl",
                        lambda *a: calls.append(a) or None)

    autostart.enable("/x/SitMonitor")
    calls.clear()
    autostart.disable()

    expected = ("disable", f"gui/{_os.getuid()}/com.zoubenjia.sitmonitor")
    assert expected in calls, f"未见 {expected}，实际调用: {calls}"


def test_disable_removes_plist_file(fake_home, monkeypatch):
    """disable() 仍然要删掉 plist 文件（配置视图应显示未启用）。"""
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: None)
    autostart.enable("/x/SitMonitor")
    autostart.disable()
    assert not (fake_home / "com.zoubenjia.sitmonitor.plist").exists()
    assert autostart.is_enabled() is False


def test_enable_calls_launchctl_enable_with_domain_target(fake_home, monkeypatch):
    """enable() 必须调用 `launchctl enable gui/$UID/<label>` 清掉 disable() 可能
    留下的禁用标记，否则哪怕 plist 重新写入、load -w 成功，下次登录 launchd 仍可能
    因为 override 数据库里的禁用标记而跳过启动。"""
    import os as _os
    calls = []
    monkeypatch.setattr(autostart, "_launchctl",
                        lambda *a: calls.append(a) or None)

    autostart.enable("/x/SitMonitor")

    expected = ("enable", f"gui/{_os.getuid()}/com.zoubenjia.sitmonitor")
    assert expected in calls, f"未见 {expected}，实际调用: {calls}"


def test_enable_still_calls_load_w(fake_home, monkeypatch):
    """enable() 除了清禁用标记，仍要 load -w 让本次会话也启动。"""
    calls = []
    monkeypatch.setattr(autostart, "_launchctl",
                        lambda *a: calls.append(a) or None)

    autostart.enable("/x/SitMonitor")

    assert any(c[0] == "load" and c[1] == "-w" for c in calls), calls


def test_disable_then_enable_round_trip_argv(fake_home, monkeypatch):
    """完整往返的参数向量：disable 用 disable+gui 目标，enable 用
    enable+gui 目标 加 load -w + plist 路径。"""
    import os as _os
    calls = []
    monkeypatch.setattr(autostart, "_launchctl",
                        lambda *a: calls.append(a) or None)

    autostart.enable("/x/SitMonitor")
    calls.clear()
    autostart.disable()
    assert calls == [("disable", f"gui/{_os.getuid()}/com.zoubenjia.sitmonitor")]

    calls.clear()
    autostart.enable("/x/SitMonitor")
    assert calls[0] == ("enable", f"gui/{_os.getuid()}/com.zoubenjia.sitmonitor")
    assert calls[1][0] == "load"
    assert calls[1][1] == "-w"
    assert calls[1][2] == str(fake_home / "com.zoubenjia.sitmonitor.plist")


def test_default_exe_bundled_uses_sys_executable(monkeypatch):
    """FIX4：打包运行时，plist 里的可执行文件路径应该是 sys.executable，
    不是硬编码的 /Applications 路径——这样从别处安装的 bundle 也不会写错路径。"""
    monkeypatch.setattr(autostart.paths, "is_bundled", lambda: True)
    monkeypatch.setattr(autostart.sys, "executable",
                        "/Users/x/custom/SitMonitor.app/Contents/MacOS/SitMonitor")
    assert autostart._default_exe() == \
        "/Users/x/custom/SitMonitor.app/Contents/MacOS/SitMonitor"


def test_default_exe_dev_mode_uses_fallback_constant(monkeypatch):
    """FIX4：源码跑（非打包）时退回常量，不要用 sys.executable
    （那会是 python 解释器本身，不是我们要启动的东西）。"""
    monkeypatch.setattr(autostart.paths, "is_bundled", lambda: False)
    assert autostart._default_exe() == autostart._FALLBACK_EXE


def test_enable_default_exe_path_when_bundled(fake_home, monkeypatch):
    """enable() 不传 exe_path 时，打包模式下 plist 里写的是 sys.executable。"""
    monkeypatch.setattr(autostart, "_launchctl", lambda *a: None)
    monkeypatch.setattr(autostart.paths, "is_bundled", lambda: True)
    monkeypatch.setattr(autostart.sys, "executable",
                        "/opt/custom/SitMonitor.app/Contents/MacOS/SitMonitor")

    autostart.enable()

    with open(autostart.plist_path(), "rb") as f:
        d = plistlib.load(f)
    assert d["ProgramArguments"][0] == \
        "/opt/custom/SitMonitor.app/Contents/MacOS/SitMonitor"


def test_main_has_no_hardcoded_brew_label():
    """回归：plist label 的真相源只能是 autostart 模块"""
    import pathlib
    from sit_monitor import __main__ as m
    src = pathlib.Path(m.__file__).read_text(encoding="utf-8")
    assert "homebrew.mxcl.sit-monitor" not in src, \
        "__main__.py 不应硬编码 brew label，用 autostart.legacy_loaded()"
