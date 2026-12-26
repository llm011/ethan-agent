"""Ethan — Personal AI Agent."""
from __future__ import annotations

import importlib.metadata
from pathlib import Path

_FALLBACK_VERSION = "unknown (install via pip or uv sync)"


def _read_pyproject_version(pyproject: Path) -> str | None:
    """从给定的 pyproject.toml 读取 ``[project] version``。

    读不到 / 解析失败 / 没有该字段都返回 None，绝不抛异常——版本号解析不能
    把整个包导入搞挂。
    """
    try:
        if not pyproject.is_file():
            return None
        import tomllib

        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except Exception:
        return None
    version = (data.get("project") or {}).get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return None


def _version_from_pyproject() -> str | None:
    """源码树里的 pyproject.toml 版本。

    editable 安装的 dist-info 元数据在安装那一刻就固定了，之后 bump
    pyproject.toml 不会同步，导致版本号永远落后（实测卡在 1.0.36）。
    所以从源码树运行（能找到 pyproject.toml）时以它为准。
    """
    return _read_pyproject_version(Path(__file__).resolve().parent.parent / "pyproject.toml")


def _resolve_version() -> str:
    # 1) 源码树（editable / 直接跑仓库）：以 pyproject.toml 为唯一版本源
    version = _version_from_pyproject()
    if version:
        return version
    # 2) 真正的 wheel / 安装环境：读 dist-info 元数据
    try:
        return importlib.metadata.version("ethan-agent")
    except importlib.metadata.PackageNotFoundError:
        pass
    # 3) 都拿不到：保留原来的提示
    return _FALLBACK_VERSION


__version__ = _resolve_version()
