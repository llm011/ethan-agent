"""归档库只读查询：浏览归档会话、归档会话详情、跨库搜索。

归档库是 sessions.db 的整库快照（schema 与主库一致），但**绝不能**对它们调
`SessionStore.init()`：init 会写 journal_mode、跑迁移、删 -wal/-shm。这里统一用
SQLite 只读 URI（`file:...?mode=ro`）+ `asyncio.to_thread` 打开，连接用完即关。

安全：文件名只能来自 `list_archived_dbs()` 的实际归档清单，不接受任意路径，
避免 `../` 目录穿越。
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

from .session_models import Session

logger = logging.getLogger(__name__)


def resolve_archive_file(file: str) -> Path | None:
    """把归档文件名解析成 archive 目录下的真实路径；不在清单里返回 None。"""
    from ethan.memory.session import list_archived_dbs

    for path, _start, _end in list_archived_dbs():
        if path.name == file:
            return path
    return None


def _connect_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _row_to_session(row: sqlite3.Row) -> Session:
    keys = row.keys()
    return Session(
        id=row["id"],
        title=row["title"],
        model=row["model"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        source=row["source"] if "source" in keys else "web",
        mode=row["mode"] if "mode" in keys else "",
        snippet=row["snippet"] if "snippet" in keys else None,
        pinned_at=row["pinned_at"] if "pinned_at" in keys else 0.0,
        last_read_at=row["last_read_at"] if "last_read_at" in keys else 0.0,
    )


def _session_columns_sql(cols: set[str]) -> str:
    """旧归档库缺列时用常量兜底，保证浏览/搜索不会因 ALTER 新增列失败。"""
    parts = ["s.id", "s.title", "s.model", "s.created_at", "s.updated_at"]
    for col, fallback in (
        ("source", "'web'"),
        ("mode", "''"),
        ("pinned_at", "0"),
        ("last_read_at", "0"),
    ):
        parts.append(
            f"COALESCE(s.{col}, {fallback}) AS {col}" if col in cols
            else f"{fallback} AS {col}"
        )
    return ", ".join(parts)


def _matches_sql(has_content: bool) -> str:
    return (
        "(s.title LIKE ? OR EXISTS (SELECT 1 FROM messages m "
        "WHERE m.session_id = s.id AND m.role IN ('user', 'assistant') "
        + ("AND m.content LIKE ?" if has_content else "AND 1 = 0")
        + "))"
    )


def _snippet_sql(has_content: bool, matched: bool) -> str:
    if not has_content:
        return "NULL AS snippet"
    role_sql = "m.role IN ('user', 'assistant')" if matched else "m.role = 'user'"
    filter_sql = "AND m.content LIKE ? " if matched else ""
    return (
        "(SELECT substr(m.content, 1, 80) FROM messages m "
        f"WHERE m.session_id = s.id AND {role_sql} {filter_sql}"
        "ORDER BY m.id LIMIT 1) AS snippet"
    )


def _query_filters(
    filter_fn, *, source: str, mode: str | None, exclude_title_prefixes: list[str] | None,
    title_prefixes: list[str] | None, has_images: bool, scheduled: bool | None,
) -> tuple[list[str], list]:
    clauses, params = filter_fn(
        source=source, mode=mode,
        exclude_title_prefixes=exclude_title_prefixes,
        include_title_prefixes=title_prefixes,
        has_images=has_images, scheduled=scheduled, alias="s",
    )
    return list(clauses), list(params)


def _list_sync(
    path: Path,
    *,
    limit: int,
    offset: int,
    query: str | None,
    clauses: list[str],
    params: list,
) -> tuple[list[Session], int]:
    conn = _connect_ro(path)
    try:
        s_cols = _table_columns(conn, "sessions")
        m_cols = _table_columns(conn, "messages")
        has_content = "content" in m_cols
        where = list(clauses)
        where_params = list(params)
        row_params: list = []
        if query:
            like = f"%{query}%"
            where.append(_matches_sql(has_content))
            where_params.extend([like, like] if has_content else [like])
            row_params.append(like)
        where_sql = (" WHERE " + " AND ".join(where)) if where else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM sessions s{where_sql}", tuple(where_params)
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT {_session_columns_sql(s_cols)}, "
            f"{_snippet_sql(has_content, bool(query))} "
            f"FROM sessions s{where_sql} ORDER BY s.updated_at DESC LIMIT ? OFFSET ?",
            tuple(row_params + where_params + [limit, offset]),
        ).fetchall()
        return [_row_to_session(r) for r in rows], int(total)
    finally:
        conn.close()


async def list_archive_sessions(
    path: Path,
    *,
    limit: int = 21,
    offset: int = 0,
    q: str | None = None,
    filter_fn,
    source: str = "",
    mode: str | None = None,
    exclude_title_prefixes: list[str] | None = None,
    title_prefixes: list[str] | None = None,
    has_images: bool = False,
    scheduled: bool | None = None,
) -> tuple[list[Session], int]:
    """读取指定归档库的会话列表（只读）。filter_fn 传主库同一套过滤 SQL 生成器。"""
    clauses, params = _query_filters(
        filter_fn, source=source, mode=mode,
        exclude_title_prefixes=exclude_title_prefixes,
        title_prefixes=title_prefixes, has_images=has_images, scheduled=scheduled,
    )
    return await asyncio.to_thread(
        _list_sync, path, limit=limit, offset=offset, query=q,
        clauses=clauses, params=params,
    )


def _get_sync(path: Path, session_id: str) -> dict | None:
    conn = _connect_ro(path)
    try:
        s_cols = _table_columns(conn, "sessions")
        s_parts = ["id", "title", "model", "created_at", "updated_at"]
        for col, fallback in (
            ("source", "'web'"),
            ("mode", "''"),
            ("pinned_at", "0"),
            ("pending_injected", "'[]'"),
            ("kernel_session_id", "''"),
            ("kernel_kind", "''"),
        ):
            s_parts.append(
                f"COALESCE({col}, {fallback}) AS {col}" if col in s_cols
                else f"{fallback} AS {col}"
            )
        row = conn.execute(
            f"SELECT {', '.join(s_parts)} FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            return None
        m_cols = _table_columns(conn, "messages")
        wanted = [
            ("id", "NULL"), ("role", "''"), ("content", "''"), ("created_at", "NULL"),
            ("usage", "NULL"), ("tool_steps", "NULL"), ("intermediate_blob_id", "0"),
            ("quote", "NULL"), ("a2ui", "NULL"), ("mcp_apps", "NULL"), ("cards", "NULL"),
            ("images", "NULL"), ("files", "NULL"), ("matched_skills", "NULL"),
            ("ttfb_ms", "NULL"), ("total_ms", "NULL"), ("model", "NULL"),
            ("status", "'completed'"), ("error", "''"),
        ]
        select_msgs = ", ".join(
            col if col in m_cols else f"{fallback} AS {col}"
            for col, fallback in wanted
        )
        msg_rows = conn.execute(
            f"SELECT {select_msgs} FROM messages WHERE session_id = ? "
            "AND role IN ('user', 'assistant') ORDER BY id",
            (session_id,),
        ).fetchall()
        return {"session": dict(row), "messages": [dict(r) for r in msg_rows]}
    finally:
        conn.close()


async def get_archive_session(path: Path, session_id: str) -> dict | None:
    """读取归档库里的单个会话（含全部消息，供详情/预览）。

    返回 {"session": {...}, "messages": [{...}]}；归档库里没有该会话返回 None。
    消息字段名保持数据库列名，序列化在路由层统一处理。
    """
    return await asyncio.to_thread(_get_sync, path, session_id)


def _hit_content_sql(has_content: bool) -> str:
    if not has_content:
        return "NULL AS hit_content"
    return (
        "(SELECT m.content FROM messages m WHERE m.session_id = s.id "
        "AND m.role IN ('user', 'assistant') AND m.content LIKE ? "
        "ORDER BY m.id LIMIT 1) AS hit_content"
    )


async def search_archive_sessions(
    path: Path,
    *,
    query: str,
    filter_fn,
    source: str = "",
    mode: str | None = None,
    exclude_title_prefixes: list[str] | None = None,
    title_prefixes: list[str] | None = None,
    has_images: bool = False,
    scheduled: bool | None = None,
    cap: int = 5000,
) -> tuple[list[dict], int]:
    """在单个归档库里搜索会话标题/消息内容，返回 (带 snippet 的命中, 总数)。"""
    clauses, params = _query_filters(
        filter_fn, source=source, mode=mode,
        exclude_title_prefixes=exclude_title_prefixes,
        title_prefixes=title_prefixes, has_images=has_images, scheduled=scheduled,
    )

    def run() -> tuple[list[dict], int]:
        conn = _connect_ro(path)
        try:
            s_cols = _table_columns(conn, "sessions")
            m_cols = _table_columns(conn, "messages")
            has_content = "content" in m_cols
            where = list(clauses)
            where_params = list(params)
            like = f"%{query}%"
            where.append(_matches_sql(has_content))
            where_params.extend([like, like] if has_content else [like])
            where_sql = " WHERE " + " AND ".join(where)
            total = conn.execute(
                f"SELECT COUNT(*) FROM sessions s{where_sql}", tuple(where_params)
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT {_session_columns_sql(s_cols)}, {_hit_content_sql(has_content)} "
                f"FROM sessions s{where_sql} ORDER BY s.updated_at DESC LIMIT ?",
                tuple([like] + where_params + [cap]),
            ).fetchall()
            result = []
            for r in rows:
                content = r["hit_content"] or ""
                idx = content.lower().find(query.lower())
                start = max(0, idx - 20)
                end = min(len(content), idx + len(query) + 20)
                snippet = (
                    ("..." if start else "")
                    + content[start:end].replace("\n", " ")
                    + ("..." if end < len(content) else "")
                ) if content else None
                result.append({
                    "id": r["id"], "title": r["title"], "model": r["model"],
                    "created_at": r["created_at"], "updated_at": r["updated_at"],
                    "source": r["source"], "mode": r["mode"],
                    "pinned_at": r["pinned_at"], "last_read_at": r["last_read_at"],
                    "snippet": snippet,
                })
            return result, int(total)
        finally:
            conn.close()

    return await asyncio.to_thread(run)


def merge_search_hits(
    main_hits: list[dict],
    archive_hits_by_file: list[tuple[str, list[dict]]],
) -> list[dict]:
    """合并主库与各归档命中：按会话 id 去重（主库优先、归档较新优先），
    updated_at DESC 排序；每条附 archive_file / is_archived 标识。"""
    seen: set[str] = set()
    merged: list[dict] = []
    for hit in main_hits:
        sid = hit.get("id")
        if sid in seen:
            continue
        seen.add(sid)
        merged.append({**hit, "archive_file": None, "is_archived": False})
    for file, hits in archive_hits_by_file:
        for hit in hits:
            sid = hit.get("id")
            if sid in seen:
                continue
            seen.add(sid)
            merged.append({**hit, "archive_file": file, "is_archived": True})
    merged.sort(key=lambda h: (h.get("updated_at") or 0), reverse=True)
    return merged


def _intermediate_sync(path: Path, session_id: str, message_id: int) -> dict | None:
    """归档会话某条消息的 intermediate blob 元数据（文件仍在原磁盘路径）。"""
    conn = _connect_ro(path)
    try:
        m_cols = _table_columns(conn, "messages")
        if "intermediate_blob_id" not in m_cols:
            return None
        row = conn.execute(
            "SELECT b.file_path, b.format FROM messages m "
            "JOIN message_intermediate_blobs b ON m.intermediate_blob_id = b.id "
            "WHERE m.id = ? AND m.session_id = ? AND m.role IN ('user', 'assistant') "
            "AND m.intermediate_blob_id IS NOT NULL AND m.intermediate_blob_id != 0",
            (message_id, session_id),
        ).fetchone()
        if not row:
            return None
        return {"file_path": row[0], "format": row[1]}
    except sqlite3.Error:
        return None
    finally:
        conn.close()


async def get_archive_intermediate(
    path: Path, session_id: str, message_id: int
) -> dict | None:
    """归档消息的过程记录：返回 {file_path, format} 或 None。"""
    return await asyncio.to_thread(_intermediate_sync, path, session_id, message_id)


def _tool_raw_sync(
    path: Path, session_id: str, message_id: int,
    index: int, tool_call_id: str | None, field: str,
) -> tuple[dict | None, str | None]:
    """在归档库里构造工具原始参数/结果；返回 (result, error)。

    error 取值: "session" | "message" | "no_tool_calls" | "index" | "result"。
    """
    conn = _connect_ro(path)
    try:
        row = conn.execute(
            "SELECT tool_calls, role FROM messages WHERE id = ? AND session_id = ? "
            "AND role IN ('user', 'assistant')",
            (message_id, session_id),
        ).fetchone()
        if row is None:
            return None, "message"
        import json as _json
        raw_calls = row[0]
        try:
            tool_calls = _json.loads(raw_calls) if raw_calls else []
        except (TypeError, ValueError):
            tool_calls = []
        if not tool_calls:
            return None, "no_tool_calls"
        tc = None
        if tool_call_id:
            tc = next((t for t in tool_calls if t.get("id") == tool_call_id), None)
        if tc is None:
            if index < 0 or index >= len(tool_calls):
                return None, "index"
            tc = tool_calls[index]
        result: dict = {}
        if field in ("args", "both"):
            args = tc.get("arguments")
            if args is None:
                result["args"] = "{}"
            elif isinstance(args, str):
                try:
                    result["args"] = _json.dumps(
                        _json.loads(args), ensure_ascii=False, indent=2
                    )
                except (ValueError, TypeError):
                    result["args"] = args
            else:
                result["args"] = _json.dumps(args, ensure_ascii=False, indent=2)
        if field in ("result", "both"):
            tc_id = tc.get("id")
            tool_msg = None
            if tc_id:
                m_cols = _table_columns(conn, "messages")
                if "tool_call_id" in m_cols:
                    tool_row = conn.execute(
                        "SELECT content FROM messages WHERE session_id = ? "
                        "AND role = 'tool' AND tool_call_id = ? ORDER BY id LIMIT 1",
                        (session_id, tc_id),
                    ).fetchone()
                    if tool_row is not None:
                        tool_msg = tool_row[0]
            if tool_msg is None:
                if field == "result":
                    return None, "result"
                result["result"] = None
            else:
                result["result"] = tool_msg
        if not result:
            return None, "field"
        return result, None
    except sqlite3.Error:
        return None, "message"
    finally:
        conn.close()


async def get_archive_tool_raw(
    path: Path, session_id: str, message_id: int,
    index: int = 0, tool_call_id: str | None = None, field: str = "args",
) -> tuple[dict | None, str | None]:
    """归档消息的工具原始参数/结果。"""
    return await asyncio.to_thread(
        _tool_raw_sync, path, session_id, message_id, index, tool_call_id, field
    )
