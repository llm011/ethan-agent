"""归档库重叠消息与孤儿行的离线清理。

背景：历史轮转/恢复把已归档会话又复制回主库或新归档，导致多个库出现同 id
消息与会话副本（主库头部携带旧归档消息、旧归档带已进新归档的整段会话）。
这里提供一个默认 dry-run 的离线清理工具：

优先级：**主库 > 较新的归档**（归档按 ``list_archived_dbs`` 的日期顺序升序，
后出现的视为更新）。对同 id 消息，只把「高优先级库已有且核心内容一致」的
低优先级副本删掉——核心内容比较忽略终态清理会改写的 ``run_checkpoint`` /
``status`` / ``error`` 三列；内容不一致的同 id 消息视为冲突，两边都保留并
在报告里计数，绝不静默覆盖。

会话处理：
- 低优先级会话若所有消息都是可删重复副本，且高优先级库已有同会话、低优先级
  元数据未被证明更新（时间戳更旧或相等，且 title/model/source/mode 等非时间
  字段一致）→ 删掉整个会话行及其子表行。
- 若还有独有消息（例如跨时间段续写的分段会话）或元数据冲突 → 只删重复消息，
  保留会话与独有消息，绝不把两段历史并成一段。
- 孤儿行（父会话/消息不存在）在所有归档库里清理；``inline_image_migration_
  skipped`` 无外键，按 message_id 显式清理。**主库只做只读扫描并报告孤儿，
  apply 不修改主库**（主库有常驻服务在写，且是当前会话历史的权威来源）。

仅处理 ``archive/sessions.{start}~{end}[.n].db`` 清单内文件，不碰临时快照、
WAL/SHM 和其他文件。apply 前调用方应确认没有常驻服务在写 sessions.db。
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from ethan.memory.session_cleanup import (
    _MESSAGE_CHILD_TABLES,
    _SESSION_CHILD_TABLES,
    cleanup_orphans_in_conn,
    has_table,
)

logger = logging.getLogger(__name__)

_ARCHIVE_NAME_RE = re.compile(
    r"sessions\.(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.db"
)
# 终态清理会重写的列，不算内容冲突
_MUTABLE_MESSAGE_COLS = {"run_checkpoint", "status", "error"}
_TS_COLS = {"created_at", "updated_at", "last_read_at", "pinned_at"}
_CHUNK = 400


def _chunks(items: list[Any], size: int = _CHUNK) -> Iterable[list[Any]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)


def _connect_rw(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.isolation_level = None  # 手动 BEGIN/COMMIT，便于 VACUUM
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _archive_files(archive_dir: Path) -> list[Path]:
    """按 list_archived_dbs 相同顺序返回归档文件（旧 → 新）。"""
    if not archive_dir.is_dir():
        return []
    items: list[tuple[str, str, int, str, Path]] = []
    for path in archive_dir.iterdir():
        if not path.is_file():
            continue
        m = _ARCHIVE_NAME_RE.match(path.name)
        if not m:
            continue
        suffix = int(m.group(3)) if m.group(3) else 0
        items.append((m.group(1), m.group(2), suffix, path.name, path))
    items.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
    return [x[4] for x in items]


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    if not has_table(conn, table):
        return []
    return [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]


def _scan_db(conn: sqlite3.Connection) -> dict[str, Any]:
    """读取会话元数据、消息归属和孤儿计数（不读取消息正文）。"""
    sess_cols = _table_columns(conn, "sessions")
    sessions: dict[str, dict[str, Any]] = {}
    if sess_cols:
        cols_sql = ", ".join(f'"{c}"' for c in sess_cols)
        id_pos = sess_cols.index("id")
        for row in conn.execute(f'SELECT {cols_sql} FROM sessions'):
            sessions[row[id_pos]] = dict(zip(sess_cols, row))
    msg_cols = _table_columns(conn, "messages")
    msg_session: dict[int, str] = {}
    msgs_by_session: dict[str, list[int]] = {}
    if msg_cols:
        for mid, sid in conn.execute("SELECT id, session_id FROM messages"):
            msg_session[mid] = sid
            msgs_by_session.setdefault(sid, []).append(mid)
    return {
        "sessions": sessions,
        "msg_cols": msg_cols,
        "session_cols": sess_cols,
        "msg_session": msg_session,
        "msgs_by_session": msgs_by_session,
        "orphans": _orphan_counts(conn),
    }


def _orphan_counts(conn: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    if has_table(conn, "messages"):
        n = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id NOT IN (SELECT id FROM sessions)"
        ).fetchone()[0]
        if n:
            counts["messages"] = n
    if has_table(conn, "inline_image_migration_skipped"):
        n = conn.execute(
            "SELECT COUNT(*) FROM inline_image_migration_skipped "
            "WHERE message_id NOT IN (SELECT id FROM messages)"
        ).fetchone()[0]
        if n:
            counts["inline_image_migration_skipped"] = n
    for table in _SESSION_CHILD_TABLES:
        cols = _table_columns(conn, table)
        if not cols:
            continue
        conds = []
        if "session_id" in cols:
            conds.append("session_id NOT IN (SELECT id FROM sessions)")
        if "message_id" in cols:
            conds.append("message_id NOT IN (SELECT id FROM messages)")
        if not conds:
            continue
        n = conn.execute(
            f'SELECT COUNT(*) FROM "{table}" WHERE ' + " OR ".join(conds)
        ).fetchone()[0]
        if n:
            counts[table] = n
    return counts


def _message_digests(
    conn: sqlite3.Connection, core_cols: list[str], ids: list[int]
) -> dict[int, bytes]:
    result: dict[int, bytes] = {}
    if not core_cols or not ids:
        return result
    cols_sql = ", ".join(f'"{c}"' for c in core_cols)
    for chunk in _chunks(ids):
        placeholders = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"SELECT id, {cols_sql} FROM messages WHERE id IN ({placeholders})", chunk
        )
        for row in rows:
            result[row[0]] = hashlib.sha256(repr(row[1:]).encode("utf-8")).digest()
    return result


def _meta_blocks_session_delete(
    low_meta: dict[str, Any],
    high_meta: dict[str, Any],
    common_cols: list[str],
) -> bool:
    """低优先级会话元数据是否包含「不能丢」的信息。

    时间戳只有低优先级更新（更大）时才阻止删除；其余列只要不一致就保守保留。
    """
    for col in common_cols:
        if col == "id":
            continue
        low, high = low_meta.get(col), high_meta.get(col)
        if low == high:
            continue
        if col in _TS_COLS and isinstance(low, (int, float)) and isinstance(high, (int, float)):
            if low > high:
                return True
            continue
        return True
    return False


def _payload_by_ids(
    conn: sqlite3.Connection, table: str, key_col: str, keys: list[Any]
) -> int:
    cols = _table_columns(conn, table)
    if not cols or not keys:
        return 0
    expr = " + ".join(f'COALESCE(LENGTH(CAST("{c}" AS BLOB)),0)' for c in cols)
    total = 0
    for chunk in _chunks(keys):
        placeholders = ",".join("?" * len(chunk))
        total += conn.execute(
            f'SELECT COALESCE(SUM({expr}),0) FROM "{table}" WHERE "{key_col}" IN ({placeholders})',
            chunk,
        ).fetchone()[0]
    return int(total or 0)


def _payload_where(conn: sqlite3.Connection, table: str, where_sql: str) -> int:
    cols = _table_columns(conn, table)
    if not cols:
        return 0
    expr = " + ".join(f'COALESCE(LENGTH(CAST("{c}" AS BLOB)),0)' for c in cols)
    row = conn.execute(f'SELECT COALESCE(SUM({expr}),0) FROM "{table}" WHERE {where_sql}').fetchone()
    return int(row[0] or 0)


def _estimate_reclaim(
    conn: sqlite3.Connection,
    del_msg_ids: list[int],
    removed_sessions: list[str],
    orphans: dict[str, int],
) -> int:
    """按待删行的列值字节数估算可回收内容量（apply 后以 VACUUM 实际大小为准）。"""
    total = 0
    if del_msg_ids:
        total += _payload_by_ids(conn, "messages", "id", del_msg_ids)
        if has_table(conn, "inline_image_migration_skipped"):
            total += _payload_by_ids(conn, "inline_image_migration_skipped", "message_id", del_msg_ids)
        for table in _MESSAGE_CHILD_TABLES:
            total += _payload_by_ids(conn, table, "message_id", del_msg_ids)
    if removed_sessions:
        total += _payload_by_ids(conn, "sessions", "id", removed_sessions)
        # 消息子表按 message_id 计过；这里只补纯 session 子表
        for table in ("background_tasks", "session_memory_snapshots"):
            total += _payload_by_ids(conn, table, "session_id", removed_sessions)
    # 孤儿行（父行已不存在）
    if orphans:
        if orphans.get("messages"):
            total += _payload_where(
                conn, "messages", "session_id NOT IN (SELECT id FROM sessions)"
            )
        if orphans.get("inline_image_migration_skipped"):
            total += _payload_where(
                conn,
                "inline_image_migration_skipped",
                "message_id NOT IN (SELECT id FROM messages)",
            )
        for table in _SESSION_CHILD_TABLES:
            if not orphans.get(table):
                continue
            cols = _table_columns(conn, table)
            conds = []
            if "session_id" in cols:
                conds.append("session_id NOT IN (SELECT id FROM sessions)")
            if "message_id" in cols:
                conds.append("message_id NOT IN (SELECT id FROM messages)")
            if conds:
                total += _payload_where(conn, table, " OR ".join(conds))
    return total


def _plan_profile(profile_name: str, profile_dir: Path) -> dict[str, Any]:
    main_path = profile_dir / "db" / "sessions.db"
    archive_paths = _archive_files(profile_dir / "archive")
    db_paths: list[Path] = list(archive_paths)
    has_main = main_path.is_file()
    if has_main:
        db_paths.append(main_path)

    scans: list[dict[str, Any]] = []
    scans_error: list[str | None] = []
    for path in db_paths:
        conn = None
        try:
            conn = _connect_ro(path)
            scans.append(_scan_db(conn))
            scans_error.append(None)
        except sqlite3.Error as exc:
            scans.append({})
            scans_error.append(str(exc))
        finally:
            if conn is not None:
                conn.close()

    n_arch = len(archive_paths)
    main_idx = n_arch if has_main else -1

    # 所有库 messages 表的公共核心列（跨库一致才可比）
    all_cols: list[list[str]] = [s.get("msg_cols", []) for s in scans if s]
    common_msg_cols: list[str] = []
    if all_cols:
        common = set(all_cols[0])
        for cols in all_cols[1:]:
            common &= set(cols)
        common.discard("id")
        common -= _MUTABLE_MESSAGE_COLS
        common_msg_cols = sorted(common)

    # 消息 id 出现在哪些库
    occurrences: dict[int, list[int]] = {}
    for idx, scan in enumerate(scans):
        for mid in scan.get("msg_session", {}):
            occurrences.setdefault(mid, []).append(idx)
    overlap_ids = {mid for mid, where in occurrences.items() if len(where) > 1}

    # 只为重叠消息计算摘要
    digests: list[dict[int, bytes]] = [{} for _ in db_paths]
    for idx, path in enumerate(db_paths):
        ids = [mid for mid in scans[idx].get("msg_session", {}) if mid in overlap_ids]
        if not ids:
            continue
        conn = None
        try:
            conn = _connect_ro(path)
            digests[idx] = _message_digests(conn, common_msg_cols, ids)
        except sqlite3.Error:
            digests[idx] = {}
        finally:
            if conn is not None:
                conn.close()

    # 最高优先级库的摘要（主库 > 较新归档 > 较旧归档）
    canonical: dict[int, tuple[bytes, int]] = {}
    for idx in range(len(db_paths) - 1, -1, -1):
        for mid, digest in digests[idx].items():
            canonical.setdefault(mid, (digest, idx))

    archive_results: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    for i, path in enumerate(archive_paths):
        scan = scans[i]
        error = scans_error[i]
        if error or not scan:
            archive_results.append(
                {
                    "profile": profile_name,
                    "file": path.name,
                    "path": str(path),
                    "size_bytes": path.stat().st_size if path.is_file() else 0,
                    "sessions": 0,
                    "messages": 0,
                    "overlap_sessions": 0,
                    "duplicate_messages": 0,
                    "conflict_messages": 0,
                    "removed_sessions": 0,
                    "kept_sessions_meta": 0,
                    "orphans": {},
                    "orphan_total": 0,
                    "reclaim_bytes": 0,
                    "deleted": None,
                    "size_after_bytes": None,
                    "vacuumed": False,
                    "error": error,
                }
            )
            plans.append({})
            continue

        higher_indices = [j for j in range(i + 1, len(db_paths))]
        higher_session_ids: set[str] = set()
        for j in higher_indices:
            if scans[j]:
                higher_session_ids.update(scans[j].get("sessions", {}).keys())

        dup_ids: set[int] = set()
        conflict_ids: set[int] = set()
        for mid, digest in digests[i].items():
            canon = canonical.get(mid)
            if canon is None or canon[1] <= i:
                continue
            if canon[0] == digest:
                dup_ids.add(mid)
            else:
                conflict_ids.add(mid)

        session_ids = set(scan["sessions"])
        msg_session = scan["msg_session"]
        msgs_by_session = scan["msgs_by_session"]
        orphan_msg_ids = {mid for mid, sid in msg_session.items() if sid not in session_ids}
        del_msg_ids = dup_ids | orphan_msg_ids

        removed_sessions: set[str] = set()
        kept_sessions_meta = 0
        meta_blocked_sessions: set[str] = set()
        for sid, meta in scan["sessions"].items():
            if sid not in higher_session_ids:
                continue
            mids = set(msgs_by_session.get(sid, []))
            if mids - dup_ids:
                # 有独有消息或内容冲突消息：保留会话与元数据
                continue
            high_meta: dict[str, Any] | None = None
            high_scan: dict[str, Any] | None = None
            for j in reversed(higher_indices):
                if scans[j] and sid in scans[j].get("sessions", {}):
                    high_meta = scans[j]["sessions"][sid]
                    high_scan = scans[j]
                    break
            common_sess_cols = list(scan.get("session_cols", []))
            if high_scan is not None:
                high_cols = set(high_scan.get("session_cols", []))
                common_sess_cols = [c for c in common_sess_cols if c in high_cols]
            if high_meta is not None and _meta_blocks_session_delete(
                meta, high_meta, common_sess_cols
            ):
                kept_sessions_meta += 1
                meta_blocked_sessions.add(sid)
                continue
            removed_sessions.add(sid)

        # 元数据有冲突的会话整段保留（删掉全部消息会留下无内容的空壳会话）
        if meta_blocked_sessions:
            blocked_ids = {
                mid for sid in meta_blocked_sessions for mid in msgs_by_session.get(sid, [])
            }
            dup_ids -= blocked_ids
            del_msg_ids -= blocked_ids

        orphans = scan["orphans"]
        conn = None
        try:
            conn = _connect_ro(path)
            reclaim = _estimate_reclaim(
                conn, sorted(del_msg_ids), sorted(removed_sessions), orphans
            )
        except sqlite3.Error:
            reclaim = 0
        finally:
            if conn is not None:
                conn.close()

        overlap_sessions = len(session_ids & higher_session_ids)
        archive_results.append(
            {
                "profile": profile_name,
                "file": path.name,
                "path": str(path),
                "size_bytes": path.stat().st_size,
                "sessions": len(session_ids),
                "messages": len(msg_session),
                "overlap_sessions": overlap_sessions,
                "duplicate_messages": len(dup_ids),
                "conflict_messages": len(conflict_ids),
                "removed_sessions": len(removed_sessions),
                "kept_sessions_meta": kept_sessions_meta,
                "kept_meta_sessions": sorted(meta_blocked_sessions),
                "orphans": orphans,
                "orphan_total": sum(orphans.values()),
                "reclaim_bytes": reclaim,
                "deleted": None,
                "size_after_bytes": None,
                "vacuumed": False,
                "error": None,
            }
        )
        plans.append(
            {
                "del_msg_ids": sorted(del_msg_ids),
                "removed_sessions": sorted(removed_sessions),
                "has_work": bool(del_msg_ids or removed_sessions or orphans),
            }
        )

    main_result: dict[str, Any] | None = None
    if has_main and main_idx >= 0 and scans[main_idx]:
        main_scan = scans[main_idx]
        main_result = {
            "profile": profile_name,
            "file": str(main_path),
            "size_bytes": main_path.stat().st_size,
            "sessions": len(main_scan["sessions"]),
            "messages": len(main_scan["msg_session"]),
            "orphans": main_scan["orphans"],
            "orphan_total": sum(main_scan["orphans"].values()),
        }
    elif has_main and scans_error[main_idx]:
        main_result = {
            "profile": profile_name,
            "file": str(main_path),
            "size_bytes": main_path.stat().st_size if main_path.is_file() else 0,
            "sessions": 0,
            "messages": 0,
            "orphans": {},
            "orphan_total": 0,
            "error": scans_error[main_idx],
        }

    return {
        "name": profile_name,
        "path": str(profile_dir),
        "archives": archive_results,
        "plans": plans,
        "main": main_result,
    }


def _apply_archive(
    path: Path, plan: dict[str, Any], *, vacuum: bool
) -> dict[str, Any]:
    del_msg_ids: list[int] = plan.get("del_msg_ids", [])
    removed_sessions: list[str] = plan.get("removed_sessions", [])
    if not plan.get("has_work"):
        return {"deleted": None, "size_after_bytes": path.stat().st_size, "vacuumed": False, "error": None}

    conn = _connect_rw(path)
    in_txn = False
    orphan_deleted: dict[str, int] = {}
    try:
        conn.execute("BEGIN IMMEDIATE")
        in_txn = True
        conn.execute("CREATE TEMP TABLE _del_msgs(id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TEMP TABLE _del_sessions(id TEXT PRIMARY KEY)")
        if del_msg_ids:
            conn.executemany(
                "INSERT OR IGNORE INTO _del_msgs(id) VALUES(?)",
                [(mid,) for mid in del_msg_ids],
            )
        if removed_sessions:
            conn.executemany(
                "INSERT OR IGNORE INTO _del_sessions(id) VALUES(?)",
                [(sid,) for sid in removed_sessions],
            )

        for table in _MESSAGE_CHILD_TABLES:
            if not has_table(conn, table):
                continue
            conn.execute(
                f'DELETE FROM "{table}" WHERE message_id IN (SELECT id FROM _del_msgs)'
            )
        for table in _SESSION_CHILD_TABLES:
            if not has_table(conn, table):
                continue
            conn.execute(
                f'DELETE FROM "{table}" WHERE session_id IN (SELECT id FROM _del_sessions)'
            )
        if has_table(conn, "inline_image_migration_skipped"):
            conn.execute(
                "DELETE FROM inline_image_migration_skipped "
                "WHERE message_id IN (SELECT id FROM _del_msgs)"
            )
        conn.execute("DELETE FROM messages WHERE id IN (SELECT id FROM _del_msgs)")
        conn.execute(
            "DELETE FROM messages WHERE session_id IN (SELECT id FROM _del_sessions)"
        )
        conn.execute("DELETE FROM sessions WHERE id IN (SELECT id FROM _del_sessions)")
        orphan_deleted = cleanup_orphans_in_conn(conn)
        conn.execute("COMMIT")
        in_txn = False
    except Exception:
        if in_txn:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        conn.close()
        raise

    vacuumed = False
    error: str | None = None
    if vacuum:
        try:
            conn.execute("VACUUM")
            vacuumed = True
        except sqlite3.Error as exc:
            error = str(exc)
    size_after = path.stat().st_size
    conn.close()
    return {
        "deleted": {
            "messages": len(del_msg_ids),
            "sessions": len(removed_sessions),
            "orphan_rows": sum(orphan_deleted.values()),
            "orphans": orphan_deleted,
        },
        "size_after_bytes": size_after,
        "vacuumed": vacuumed,
        "error": error,
    }


def _profile_dirs_default() -> list[tuple[str, Path]]:
    from ethan.core.config import CONFIG_DIR

    result = [("default", CONFIG_DIR)]
    profiles_root = CONFIG_DIR / "profiles"
    if profiles_root.is_dir():
        result.extend((p.name, p) for p in sorted(profiles_root.iterdir()) if p.is_dir())
    return result


def cleanup_archive_overlaps(
    profile_dirs: list[Path] | None = None,
    *,
    dry_run: bool = True,
    vacuum: bool = True,
) -> dict[str, Any]:
    """扫描并（可选）清理各 profile 归档库的重叠消息、重叠会话与孤儿行。

    默认 dry-run：只读扫描，不修改任何文件。``apply``（dry_run=False）只修改
    归档库（按 ``sessions.{start}~{end}[.n].db`` 清单），不修改主库；每个归档
    单文件事务提交后再 VACUUM（失败仅记录 error，不回滚已提交删除）。
    """
    named: list[tuple[str, Path]]
    if profile_dirs is None:
        named = _profile_dirs_default()
    else:
        named = [
            ("default" if i == 0 else d.name, d)
            for i, d in enumerate(profile_dirs)
        ]

    profile_results: list[dict[str, Any]] = []
    totals = {
        "archives": 0,
        "overlap_sessions": 0,
        "duplicate_messages": 0,
        "conflict_messages": 0,
        "removed_sessions": 0,
        "kept_sessions_meta": 0,
        "orphan_rows": 0,
        "reclaim_bytes": 0,
        "deleted_messages": 0,
        "deleted_sessions": 0,
        "changed_files": 0,
        "size_before_bytes": 0,
        "size_after_bytes": 0,
    }
    for name, profile_dir in named:
        planned = _plan_profile(name, profile_dir)
        plans = planned.pop("plans")
        for arch, plan in zip(planned["archives"], plans):
            if not dry_run and plan.get("has_work"):
                try:
                    applied = _apply_archive(Path(arch["path"]), plan, vacuum=vacuum)
                except Exception as exc:  # 单文件失败不拖垮其他文件
                    logger.exception("[ArchiveCleanup] 清理 %s 失败", arch["path"])
                    arch["error"] = str(exc)
                    continue
                arch["deleted"] = applied["deleted"]
                arch["size_after_bytes"] = applied["size_after_bytes"]
                arch["vacuumed"] = applied["vacuumed"]
                if applied["error"]:
                    arch["error"] = applied["error"]
        profile_results.append(planned)

    archive_rows = [
        arch
        for profile in profile_results
        for arch in profile["archives"]
    ]
    totals["archives"] = len(archive_rows)
    for arch in archive_rows:
        totals["overlap_sessions"] += arch["overlap_sessions"]
        totals["duplicate_messages"] += arch["duplicate_messages"]
        totals["conflict_messages"] += arch["conflict_messages"]
        totals["removed_sessions"] += arch["removed_sessions"]
        totals["kept_sessions_meta"] += arch["kept_sessions_meta"]
        totals["orphan_rows"] += arch["orphan_total"]
        totals["reclaim_bytes"] += arch["reclaim_bytes"]
        totals["size_before_bytes"] += arch["size_bytes"]
        totals["size_after_bytes"] += arch.get("size_after_bytes") or arch["size_bytes"]
        deleted = arch.get("deleted")
        if deleted:
            totals["deleted_messages"] += deleted["messages"]
            totals["deleted_sessions"] += deleted["sessions"]
            totals["changed_files"] += 1
    return {
        "dry_run": dry_run,
        "profiles": profile_results,
        "totals": totals,
    }
