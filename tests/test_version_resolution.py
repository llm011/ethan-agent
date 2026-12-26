r"""`ethan.__version__` 解析契约。

## 真实症状

本机是 editable 安装（``.venv/lib/.../ethan_agent-1.0.36.dist-info``），
拉代码 + 重启后代码立刻生效，但 dist-info 的版本号永远停在安装那一刻。
``/api/health`` 返回的 version 来自 ``ethan.__version__``，
所以网页角标永远显示 1.0.36，而 pyproject.toml 已经 1.0.53。

## 契约

1. 从源码树运行（能找到 pyproject.toml）→ 以 pyproject.toml 的
   ``[project] version`` 为唯一版本源（editable / 直接跑仓库）。
2. 真正的 wheel / 安装环境（找不到 pyproject）→ 回退
   ``importlib.metadata.version("ethan-agent")``。
3. 两者都拿不到 → 回退原来的 "unknown (install via pip or uv sync)" 提示。
"""
from __future__ import annotations

import importlib.metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"


def _pyproject_version() -> str:
    import tomllib

    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]


# ── 源码树：以 pyproject.toml 为准 ─────────────────────────────


def test_source_tree_uses_pyproject_version():
    """真实工作树里导入 ethan，版本必须等于 pyproject.toml 的版本。

    这就是用户看到的那条路：editable 安装 + 拉代码重启，角标必须跟上。
    """
    import ethan

    assert ethan.__version__ == _pyproject_version()


def test_resolve_version_prefers_pyproject(monkeypatch):
    """pyproject 能读出东西时，优先级高于 dist-info 元数据。"""
    import ethan

    monkeypatch.setattr(ethan, "_version_from_pyproject", lambda: "9.9.9")
    monkeypatch.setattr(
        importlib.metadata, "version", lambda name: "0.0.1-stale"
    )
    assert ethan._resolve_version() == "9.9.9"


def test_pre_release_version_is_preserved(monkeypatch):
    """预发布版本（1.0.0b1）原样保留，不在这里改写。"""
    import ethan

    monkeypatch.setattr(ethan, "_version_from_pyproject", lambda: "1.0.0b1")
    assert ethan._resolve_version() == "1.0.0b1"


# ── 无 pyproject：回退 dist-info 元数据 ────────────────────────


def test_falls_back_to_metadata_when_no_pyproject(monkeypatch):
    """wheel 安装环境（找不到 pyproject.toml）→ 读 dist-info 元数据。"""
    import ethan

    monkeypatch.setattr(ethan, "_version_from_pyproject", lambda: None)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "3.2.1")
    assert ethan._resolve_version() == "3.2.1"


def test_falls_back_to_unknown_when_nothing_available(monkeypatch):
    """两者都拿不到 → 保留原来的安装提示。"""
    import ethan

    def _raise(name: str):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(ethan, "_version_from_pyproject", lambda: None)
    monkeypatch.setattr(importlib.metadata, "version", _raise)
    assert ethan._resolve_version() == "unknown (install via pip or uv sync)"


# ── 读 pyproject 的健壮性（顶层的 _read_pyproject_version 直接受测）──


def test_read_pyproject_version_returns_project_version():
    """正常 pyproject 能读出 [project] version。"""
    import ethan

    assert ethan._read_pyproject_version(PYPROJECT) == _pyproject_version()


def test_read_pyproject_version_handles_missing_file():
    """文件不存在 → None，不抛异常。"""
    import ethan

    assert ethan._read_pyproject_version(Path("/nonexistent/pyproject.toml")) is None


def test_read_pyproject_version_handles_malformed_toml(tmp_path):
    """坏 TOML → None，导入不能挂。"""
    import ethan

    bad = tmp_path / "pyproject.toml"
    bad.write_text("this is not toml = [", encoding="utf-8")
    assert ethan._read_pyproject_version(bad) is None


def test_read_pyproject_version_handles_missing_project_field(tmp_path):
    """pyproject 没有 [project] version 字段 → None。"""
    import ethan

    empty = tmp_path / "pyproject.toml"
    empty.write_text('[tool.x]\nfoo = "bar"\n', encoding="utf-8")
    assert ethan._read_pyproject_version(empty) is None


def test_malformed_pyproject_falls_back_to_metadata(monkeypatch, tmp_path):
    """真实场景下：pyproject 坏了要静默回退到元数据，而不是让导入失败。"""
    import ethan

    bad = tmp_path / "pyproject.toml"
    bad.write_text("this is not toml = [", encoding="utf-8")
    monkeypatch.setattr(ethan, "_version_from_pyproject",
                        lambda: ethan._read_pyproject_version(bad))
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "3.2.1")
    assert ethan._resolve_version() == "3.2.1"
