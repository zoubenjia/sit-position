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
