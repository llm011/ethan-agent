"""存量图片资产清理：删除孤儿与内容重复文件，并重写引用。

背景：file_read 曾把每次浏览器截图都复制进长期资产 assets/images，同一张图
多次读取还会生成多份字节完全相同的副本；session 删除后目录也没清。这里提供
一个可先 dry-run 的离线清理工具：

- 引用来源：每个 profile 的主库 + 全部归档库的文本列（含 cards / tool_steps /
  messages.images / wire / checkpoint），以及 intermediate 目录里的过程记录。
- 保护目录：`_profile`（头像）、`no_session`（无会话上下文）。
- 孤儿：未被任何引用指向的文件。
- 重复：按 sha256 分组，保留一份（优先保留被引用次数多的，其次路径最短的），
  删除其余文件并把所有引用改写到保留路径。

默认 dry-run，只统计不改动；`--apply` 才真正写库/删文件。
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

# 匹配相对路径（任意文本列、intermediate 里的绝对路径包含同样子串）
_ASSET_REF_RE = re.compile(r"assets/images/([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+)")
# messages.images / wire checkpoint 等处的 {"path": "<sid>/<file>"} 引用
_JSON_PATH_RE = re.compile(r'"path"\s*:\s*"([A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+)"')

_PROTECTED_DIRS = {"_profile", "no_session"}


def _iter_dbs(user_data_dir: Path) -> list[Path]:
    """主库 + 归档库，主库在前。"""
    dbs: list[Path] = []
    main_db = user_data_dir / "db" / "sessions.db"
    if main_db.is_file():
        dbs.append(main_db)
    archive_dir = user_data_dir / "archive"
    if archive_dir.is_dir():
        dbs.extend(sorted(archive_dir.glob("sessions.*.db")))
    return dbs


def _iter_text_columns(conn: sqlite3.Connection):
    """遍历所有表的文本列，产出 (表名, 列名, rowid, 值)。只产出可能含引用的行。"""
    try:
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
    except sqlite3.Error:
        return
    for table in tables:
        try:
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
        except sqlite3.Error:
            continue
        if not cols:
            continue
        quoted = ", ".join(f'"{c}"' for c in cols)
        try:
            rows = conn.execute(f'SELECT rowid, {quoted} FROM "{table}"').fetchall()
        except sqlite3.Error:
            continue
        for row in rows:
            rowid = row[0]
            for name, value in zip(cols, row[1:]):
                if not isinstance(value, str):
                    continue
                if "assets/images/" in value or '"media_type"' in value:
                    yield table, name, rowid, value


def _extract_refs(value: str) -> list[str]:
    refs = [m.group(1) for m in _ASSET_REF_RE.finditer(value)]
    if '"media_type"' in value:
        # 仅图片对象里的 path 才算引用，避免误把普通工具参数里的 "path" 当资产
        refs.extend(m.group(1) for m in _JSON_PATH_RE.finditer(value))
    return refs


def collect_references(
    db_paths: list[Path], intermediate_dirs: list[Path]
) -> dict[str, int]:
    """收集所有资产引用，返回 relpath -> 引用次数。"""
    counts: dict[str, int] = {}
    for db in db_paths:
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        except sqlite3.Error:
            continue
        try:
            for _table, _col, _rowid, value in _iter_text_columns(conn):
                for rel in _extract_refs(value):
                    counts[rel] = counts.get(rel, 0) + 1
        finally:
            conn.close()

    for inter in intermediate_dirs:
        if not inter.is_dir():
            continue
        for md in inter.rglob("*.md"):
            try:
                text = md.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "assets/images/" not in text:
                continue
            for m in _ASSET_REF_RE.finditer(text):
                rel = m.group(1)
                counts[rel] = counts.get(rel, 0) + 1
    return counts


def _list_asset_files(images_dir: Path) -> list[Path]:
    if not images_dir.is_dir():
        return []
    files: list[Path] = []
    for sub in images_dir.iterdir():
        if not sub.is_dir() or sub.name in _PROTECTED_DIRS or sub.name.startswith("."):
            continue
        for f in sub.rglob("*"):
            if f.is_file() and not f.name.startswith("."):
                files.append(f)
    return files


def plan_cleanup(images_dir: Path, references: dict[str, int]) -> dict[str, object]:
    """计算清理计划：孤儿列表、重复映射（被删 rel -> 保留 rel）。"""
    files = _list_asset_files(images_dir)
    by_hash: dict[str, list[Path]] = {}
    for f in files:
        try:
            digest = hashlib.sha256(f.read_bytes()).hexdigest()
        except OSError:
            continue
        by_hash.setdefault(digest, []).append(f)

    duplicates: dict[str, str] = {}
    duplicate_bytes = 0
    for group in by_hash.values():
        if len(group) < 2:
            continue
        rels = [str(p.relative_to(images_dir)) for p in group]
        referenced = [r for r in rels if r in references]
        if referenced:
            canonical = max(referenced, key=lambda r: (references.get(r, 0), -len(r), r))
        else:
            canonical = min(rels, key=lambda r: (len(r), r))
        for r in rels:
            if r != canonical:
                duplicates[r] = canonical
                duplicate_bytes += (images_dir / r).stat().st_size

    orphans: list[str] = []
    orphan_bytes = 0
    for f in files:
        rel = str(f.relative_to(images_dir))
        if rel in references or rel in duplicates:
            continue
        orphans.append(rel)
        orphan_bytes += f.stat().st_size

    return {
        "orphans": sorted(orphans),
        "duplicates": duplicates,
        "orphan_bytes": orphan_bytes,
        "duplicate_bytes": duplicate_bytes,
        "total_files": len(files),
    }


def _rewrite_text(text: str, duplicates: dict[str, str]) -> tuple[str, int]:
    """把文本里的重复引用改写到保留路径，返回 (新文本, 改写次数)。"""
    changed = 0
    for old, new in duplicates.items():
        # 只替换完整路径片段，避免 s_1/ab.png 误伤 s_1/ab.png2；
        # 左侧允许 `/`（intermediate 过程记录里是绝对路径 .../assets/images/<old>）
        pattern = re.compile(rf"(?<![A-Za-z0-9_.\-]){re.escape(old)}(?![A-Za-z0-9_.\-])")
        new_text, n = pattern.subn(new, text)
        if n:
            text = new_text
            changed += n
    return text, changed


def apply_cleanup(
    *,
    db_paths: list[Path],
    intermediate_dirs: list[Path],
    images_dir: Path,
    plan: dict[str, object],
    dry_run: bool,
) -> dict[str, int]:
    """执行清理：先改写引用再删除文件。返回统计。"""
    duplicates: dict[str, str] = plan.get("duplicates", {})  # type: ignore[assignment]
    orphans: list[str] = plan.get("orphans", [])  # type: ignore[assignment]
    stats = {"db_rows": 0, "md_files": 0, "refs_rewritten": 0, "files_deleted": 0}

    if not dry_run and duplicates:
        for db in db_paths:
            try:
                conn = sqlite3.connect(db)
            except sqlite3.Error:
                continue
            try:
                for table, col, rowid, value in list(_iter_text_columns(conn)):
                    new_value, n = _rewrite_text(value, duplicates)
                    if n:
                        conn.execute(
                            f'UPDATE "{table}" SET "{col}" = ? WHERE rowid = ?',
                            (new_value, rowid),
                        )
                        stats["db_rows"] += 1
                        stats["refs_rewritten"] += n
                conn.commit()
            except sqlite3.Error:
                logger.warning("asset cleanup: rewrite failed for %s", db, exc_info=True)
            finally:
                conn.close()

        for inter in intermediate_dirs:
            if not inter.is_dir():
                continue
            for md in inter.rglob("*.md"):
                try:
                    text = md.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "assets/images/" not in text:
                    continue
                new_text, n = _rewrite_text(text, duplicates)
                if n:
                    try:
                        md.write_text(new_text, encoding="utf-8")
                        stats["md_files"] += 1
                        stats["refs_rewritten"] += n
                    except OSError:
                        pass

    if not dry_run:
        for rel in [*orphans, *duplicates]:
            try:
                (images_dir / rel).unlink(missing_ok=True)
                stats["files_deleted"] += 1
            except OSError:
                pass
    return stats


def cleanup_assets(
    *,
    images_dir: Path,
    profile_dirs: list[Path],
    dry_run: bool = True,
) -> dict[str, object]:
    """组合流程：收集全部 profile 的引用 → 计算计划 →（可选）执行。"""
    db_paths: list[Path] = []
    intermediate_dirs: list[Path] = []
    for d in profile_dirs:
        db_paths.extend(_iter_dbs(d))
        intermediate_dirs.append(d / "intermediate")

    refs = collect_references(db_paths, intermediate_dirs)
    plan = plan_cleanup(images_dir, refs)
    stats = apply_cleanup(
        db_paths=db_paths,
        intermediate_dirs=intermediate_dirs,
        images_dir=images_dir,
        plan=plan,
        dry_run=dry_run,
    )
    return {
        "db_count": len(db_paths),
        "referenced": len(refs),
        "orphans": len(plan["orphans"]),  # type: ignore[arg-type]
        "duplicates": len(plan["duplicates"]),  # type: ignore[arg-type]
        "orphan_bytes": plan["orphan_bytes"],
        "duplicate_bytes": plan["duplicate_bytes"],
        "total_files": plan["total_files"],
        "stats": stats,
    }
