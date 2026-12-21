"""Import finished chat sessions into the knowledge base as Markdown notes.

The sessions database is the source of truth; this module only reads it.  Each
imported conversation becomes one note under ``conversations/<source>/`` and
carries an inline ``<!-- conversation-meta ... -->`` marker so repeated imports
can find the note even when the backend (filesystem) ignores YAML frontmatter.
"""
from __future__ import annotations

import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ethan.knowledge.contracts import KnowledgeBase, KnowledgeItem
from ethan.memory.session import SessionStore
from ethan.memory.session_models import Session
from ethan.providers.base import Message

DEFAULT_LIMIT = 20
MAX_LIMIT = 200
MAX_SESSION_CHARS = 20_000
_SCAN_CAP = 2_000
_REMOTE_FETCH_CAP = 300
_META_RE = re.compile(r"<!--\s*conversation-meta\s+(\{.*?\})\s*-->", re.S)
_SOURCE_RE = re.compile(r"[^a-z0-9_-]+")
_FALLBACK_TITLES = {"", "新对话", "untitled", "new chat"}
_ROLE_LABELS = {"user": "用户", "assistant": "助手"}


def clamp_limit(limit: int | None) -> int:
    try:
        value = int(limit) if limit is not None else DEFAULT_LIMIT
    except (TypeError, ValueError):
        value = DEFAULT_LIMIT
    return max(1, min(value, MAX_LIMIT))


def _local_tz():
    from ethan.core.timezone import get_local_timezone

    try:
        return get_local_timezone()
    except Exception:
        return None


def _format_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, _local_tz()).strftime("%Y-%m-%d %H:%M")


def _parse_bound(value: str, *, end: bool) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    tz = _local_tz()
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        day = date.fromisoformat(text)
        moment = datetime(day.year, day.month, day.day, tzinfo=tz)
        if end:
            moment += timedelta(days=1)
        return moment.timestamp()
    try:
        moment = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError as exc:
        raise ValueError(f"无效的时间格式：{text}（支持 YYYY-MM-DD 或 ISO 时间）") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.timestamp()


def parse_range(start: str = "", end: str = "") -> tuple[float | None, float | None]:
    """Parse range bounds.  Date-only ``end`` is inclusive (next-day midnight)."""
    start_ts = _parse_bound(start, end=False)
    end_ts = _parse_bound(end, end=True)
    if start_ts is not None and end_ts is not None and end_ts <= start_ts:
        raise ValueError("开始时间必须早于结束时间")
    return start_ts, end_ts


def extract_meta(content: str) -> dict:
    match = _META_RE.search(content or "")
    if not match:
        return {}
    try:
        data = json.loads(match.group(1))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _slugify(title: str) -> str:
    slug = re.sub(r"[^\w]+", "-", title.lower())[:50].strip("-")
    return re.sub(r"-{2,}", "-", slug)


def _tag_for(session: Session) -> str:
    source = _SOURCE_RE.sub("-", (session.source or "web").lower()).strip("-") or "web"
    return f"conversations/{source}"


def _same_updated(existing_updated, updated_at: float) -> bool:
    try:
        return abs(float(existing_updated) - float(updated_at)) < 1e-6
    except (TypeError, ValueError):
        return False


def _index_existing(kb: KnowledgeBase, items: list[KnowledgeItem]) -> tuple[dict[str, dict], set[str], set[str]]:
    """Map imported session ids and collect used titles / local file stems.

    Some remote backends (Notion / external) return list entries without bodies;
    read those bodies lazily (bounded) so idempotency still works there.
    """
    by_session: dict[str, dict] = {}
    titles: set[str] = set()
    slugs: set[str] = set()
    # Collect entries whose list view has no body; fetch them concurrently.
    needs_body: list[tuple[KnowledgeItem, str]] = []
    getter = getattr(kb, "get", None) if callable(getattr(kb, "get", None)) else None

    def _consume(item: KnowledgeItem, content: str) -> None:
        meta = extract_meta(content)
        session_id = str(meta.get("session_id") or "")
        if session_id and session_id not in by_session:
            by_session[session_id] = {
                "source": item.source,
                "title": item.title,
                "updated_at": meta.get("updated_at"),
            }

    for item in items:
        title = (item.title or "").strip()
        if title:
            titles.add(title.casefold())
        source = item.source or ""
        if "://" not in source:
            stem = source.rsplit("/", 1)[-1].split("\\")[-1]
            if stem.endswith(".md"):
                stem = stem[:-3]
            if stem:
                slugs.add(stem.lower())
        content = item.content or ""
        if content or getter is None or len(needs_body) >= _REMOTE_FETCH_CAP:
            _consume(item, content)
        else:
            needs_body.append((item, content))

    if needs_body:
        def _fetch(pair: tuple[KnowledgeItem, str]) -> tuple[KnowledgeItem, str]:
            item, content = pair
            try:
                full = getter(item.source)
            except Exception:
                full = None
            if full is not None:
                content = full.content or ""
            return item, content

        workers = min(8, len(needs_body))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for item, content in pool.map(_fetch, needs_body):
                _consume(item, content)
    return by_session, titles, slugs


def _choose_title(base: str, session_id: str, titles: set[str], slugs: set[str]) -> str:
    short_id = session_id[:8]
    candidates = [base, f"{base[:40]} · {short_id}"]
    candidates.extend(f"{base[:40]} · {short_id}-{n}" for n in range(2, 50))
    for candidate in candidates:
        slug = _slugify(candidate)
        if candidate.casefold() in titles or (slug and slug in slugs):
            continue
        return candidate
    return f"{base[:40]} · {session_id}"


def _base_title(session: Session) -> str:
    title = re.sub(r"\s+", " ", session.title or "").strip()
    if title.casefold() in _FALLBACK_TITLES:
        snippet = re.sub(r"\s+", " ", getattr(session, "snippet", "") or "").strip()
        title = snippet[:30].strip() if snippet else f"对话 {_format_time(session.created_at)}"
    return title[:60].strip() or f"对话 {_format_time(session.created_at)}"


def _text_messages(session: Session) -> list[Message]:
    out = []
    for msg in session.messages:
        if msg.role not in _ROLE_LABELS:
            continue
        if not (msg.content or "").strip():
            continue
        out.append(msg)
    return out


@dataclass
class RenderedConversation:
    content: str
    meta: dict
    messages: int
    truncated: bool


def render_conversation(session: Session, *, max_chars: int = MAX_SESSION_CHARS) -> RenderedConversation:
    """Render one session as Markdown with a machine-readable meta marker."""
    messages = _text_messages(session)
    blocks: list[str] = []
    used = 0
    included = 0
    truncated = False
    for msg in messages:
        stamp = _format_time(msg.created_at or session.updated_at)
        header = f"## {_ROLE_LABELS[msg.role]}（{stamp}）"
        body = (msg.content or "").strip()
        block = f"{header}\n\n{body}"
        if used + len(block) > max_chars:
            remaining = max_chars - used
            if remaining > 80:
                blocks.append(f"{header}\n\n{body[:remaining]}")
                included += 1
            truncated = True
            break
        blocks.append(block)
        used += len(block) + 2
        included += 1
    if truncated:
        blocks.append(
            f"> 内容过长，已截断；仅导入前 {max_chars} 字符，"
            f"原会话共 {len(messages)} 条有效消息。"
        )
    meta = {
        "session_id": session.id,
        "updated_at": session.updated_at,
        "created_at": session.created_at,
        "source": session.source or "web",
        "mode": session.mode or "",
        "model": session.model or "",
        "title": session.title or "",
        "messages": included,
        "truncated": truncated,
    }
    meta_line = "<!-- conversation-meta " + json.dumps(
        meta, ensure_ascii=False, separators=(",", ":")
    ) + " -->"
    header_lines = [
        meta_line,
        "",
        f"- 来源：{meta['source']}",
    ]
    if session.mode:
        header_lines.append(f"- 模式：{session.mode}")
    if session.model:
        header_lines.append(f"- 模型：{session.model}")
    header_lines.append(
        f"- 时间：{_format_time(session.created_at)} ~ {_format_time(session.updated_at)}"
    )
    header_lines.append(f"- 原会话 ID：`{session.id}`")
    parts = ["\n".join(header_lines)]
    if blocks:
        parts.extend(blocks)
    content = "\n\n".join(parts).strip() + "\n"
    return RenderedConversation(
        content=content, meta=meta, messages=included, truncated=truncated
    )


def _frontmatter(session: Session, rendered: RenderedConversation) -> dict:
    return {
        "source_type": "conversation",
        "source_session_id": session.id,
        "session_updated_at": session.updated_at,
        "session_created_at": session.created_at,
        "source": session.source or "web",
        "import_truncated": rendered.truncated,
    }


async def _filter_sessions(
    store: SessionStore,
    *,
    source: str,
    mode: str | None,
    start_ts: float | None,
    end_ts: float | None,
    limit: int,
) -> list[Session]:
    """Select candidate sessions with SQL filters (bounded by ``limit``).

    Time range applies to ``created_at`` while ordering is by ``updated_at``
    descending.  Bulk selection ignores scheduled/heartbeat noise unless the
    caller explicitly targets those sources.
    """
    where: list[str] = []
    params: list = []
    if source:
        where.append("COALESCE(source, 'web') = ?")
        params.append(source)
    if mode is not None:
        where.append("COALESCE(mode, '') = ?")
        params.append(mode)
    if start_ts is not None:
        where.append("created_at >= ?")
        params.append(start_ts)
    if end_ts is not None:
        where.append("created_at < ?")
        params.append(end_ts)
    if source not in ("schedule", "heartbeat"):
        where.append(
            "NOT (COALESCE(source, 'web') IN ('schedule', 'heartbeat') "
            "OR COALESCE(title, '') LIKE '[定时]%' OR COALESCE(title, '') LIKE '[心跳]%')"
        )
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""
    db = getattr(store, "_db", None)
    if db is not None:
        sql = (
            "SELECT id, title, model, created_at, updated_at, "
            "COALESCE(source, 'web'), COALESCE(mode, ''), "
            "(SELECT substr(m.content, 1, 80) FROM messages m "
            " WHERE m.session_id = sessions.id AND m.role = 'user' ORDER BY m.id LIMIT 1) "
            f"FROM sessions{where_sql} ORDER BY updated_at DESC LIMIT ?"
        )
        try:
            async with db.execute(sql, tuple([*params, limit])) as cursor:
                rows = await cursor.fetchall()
            return [
                Session(
                    id=row[0], title=row[1], model=row[2],
                    created_at=row[3], updated_at=row[4],
                    source=row[5], mode=row[6], snippet=row[7],
                )
                for row in rows
            ]
        except Exception:
            pass  # fall through to the public API loop

    page_size = 100
    offset = 0
    scanned = 0
    matches: list[Session] = []
    exclude_sources = [] if source in ("schedule", "heartbeat") else ["schedule", "heartbeat"]
    exclude_prefixes = [] if source in ("schedule", "heartbeat") else ["[定时]", "[心跳]"]
    while len(matches) < limit and scanned < _SCAN_CAP:
        page = await store.list_recent(
            page_size, offset=offset, source=source, mode=mode,
            exclude_sources=exclude_sources or None,
            exclude_title_prefixes=exclude_prefixes or None,
        )
        if not page:
            break
        for session in page:
            scanned += 1
            created_at = session.created_at or 0
            if start_ts is not None and created_at < start_ts:
                continue
            if end_ts is not None and created_at >= end_ts:
                continue
            matches.append(session)
            if len(matches) >= limit:
                break
        total = getattr(page, "total", None)
        if len(page) < page_size or (isinstance(total, int) and offset + len(page) >= total):
            break
        offset += page_size
    return matches


async def _first_query(store: SessionStore, session_id: str) -> str:
    """First user message preview, mirroring list_recent's ``snippet``."""
    row = await _fetchone(
        store,
        "SELECT substr(content, 1, 80) FROM messages "
        "WHERE session_id = ? AND role = 'user' ORDER BY id LIMIT 1",
        (session_id,),
    )
    return (row[0] or "").strip() if row else ""


async def _count_exportable(store: SessionStore, session_id: str) -> int:
    row = await _fetchone(
        store,
        "SELECT COUNT(*) FROM messages WHERE session_id = ? "
        "AND role IN ('user', 'assistant') AND TRIM(COALESCE(content, '')) <> ''",
        (session_id,),
    )
    return int(row[0]) if row else 0


async def _fetchone(store: SessionStore, sql: str, params: tuple):
    db = getattr(store, "_db", None)
    if db is None:
        return None
    try:
        async with db.execute(sql, params) as cursor:
            return await cursor.fetchone()
    except Exception:
        return None


async def _select_metadata(
    store: SessionStore,
    *,
    session_ids: list[str] | None,
    source: str,
    mode: str | None,
    start_ts: float | None,
    end_ts: float | None,
    limit: int,
) -> tuple[list[Session], list[dict]]:
    if session_ids:
        seen: set[str] = set()
        selected: list[Session] = []
        missing: list[dict] = []
        for raw in session_ids:
            session_id = str(raw or "").strip()
            if not session_id or session_id in seen:
                continue
            seen.add(session_id)
            session = await store.load(session_id, limit=1)
            if session is None:
                missing.append({"session_id": session_id, "error": "会话不存在"})
                continue
            session.snippet = await _first_query(store, session_id)
            selected.append(session)
            # Explicit ids take precedence over the small default `limit`;
            # only the global single-run ceiling applies.
            if len(selected) >= MAX_LIMIT:
                break
        return selected, missing
    found = await _filter_sessions(
        store,
        source=source,
        mode=mode,
        start_ts=start_ts,
        end_ts=end_ts,
        limit=limit,
    )
    return found, []


async def preview_sessions(
    store: SessionStore,
    kb: KnowledgeBase,
    *,
    session_ids: list[str] | None = None,
    start: str = "",
    end: str = "",
    source: str = "",
    mode: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> dict:
    """List sessions that would be imported, with status and note title."""
    start_ts, end_ts = parse_range(start, end)
    limit = clamp_limit(limit)
    items = await asyncio.to_thread(kb.list_all)
    by_session, used_titles, used_slugs = await asyncio.to_thread(_index_existing, kb, items)
    fetch_limit = MAX_LIMIT if session_ids else limit + 1
    sessions, missing = await _select_metadata(
        store,
        session_ids=session_ids,
        source=(source or "").strip(),
        mode=(mode or None),
        start_ts=start_ts,
        end_ts=end_ts,
        limit=fetch_limit,
    )
    has_more = not session_ids and len(sessions) > limit
    if not session_ids:
        sessions = sessions[:limit]
    results = []
    for session in sessions:
        count = await _count_exportable(store, session.id)
        existing = by_session.get(session.id)
        if existing:
            title = existing["title"]
            status = "unchanged" if _same_updated(existing.get("updated_at"), session.updated_at) else "changed"
        else:
            title = _base_title(session)
            if count == 0:
                status = "empty"
            else:
                status = "new"
                title = _choose_title(title, session.id, used_titles, used_slugs)
                used_titles.add(title.casefold())
                slug = _slugify(title)
                if slug:
                    used_slugs.add(slug)
        results.append({
            "session_id": session.id,
            "title": title,
            "session_title": session.title or "",
            "snippet": getattr(session, "snippet", "") or "",
            "source": session.source or "web",
            "mode": session.mode or "",
            "model": session.model or "",
            "created_at": session.created_at,
            "updated_at": session.updated_at,
            "message_count": count,
            "status": status,
            "imported": bool(existing),
            "source_path": existing["source"] if existing else "",
        })
    return {
        "sessions": results,
        "missing": missing,
        "limit": limit,
        "has_more": has_more,
        "max_chars": MAX_SESSION_CHARS,
    }


async def import_sessions(
    store: SessionStore,
    kb: KnowledgeBase,
    *,
    session_ids: list[str] | None = None,
    start: str = "",
    end: str = "",
    source: str = "",
    mode: str | None = None,
    limit: int = DEFAULT_LIMIT,
    overwrite: bool = False,
) -> dict:
    """Import selected sessions.  Repeated runs skip unchanged sessions."""
    start_ts, end_ts = parse_range(start, end)
    limit = clamp_limit(limit)
    items = await asyncio.to_thread(kb.list_all)
    by_session, used_titles, used_slugs = await asyncio.to_thread(_index_existing, kb, items)
    metadata, missing = await _select_metadata(
        store,
        session_ids=session_ids,
        source=(source or "").strip(),
        mode=(mode or None),
        start_ts=start_ts,
        end_ts=end_ts,
        limit=MAX_LIMIT if session_ids else limit,
    )
    imported: list[dict] = []
    updated: list[dict] = []
    skipped: list[dict] = []
    errors: list[dict] = list(missing)

    for meta in metadata:
        existing = by_session.get(meta.id)
        # Decide skips from lightweight metadata before loading full messages;
        # re-running a bulk import should not re-read huge unchanged chats.
        if existing:
            if _same_updated(existing.get("updated_at"), meta.updated_at):
                skipped.append({
                    "session_id": meta.id,
                    "title": meta.title or existing.get("title") or "",
                    "reason": "unchanged",
                })
                continue
            if not overwrite:
                skipped.append({
                    "session_id": meta.id,
                    "title": meta.title or existing.get("title") or "",
                    "reason": "changed",
                })
                continue
        session = await store.load(meta.id)
        if session is None:
            errors.append({"session_id": meta.id, "error": "会话不存在"})
            continue
        rendered = await asyncio.to_thread(render_conversation, session)
        if rendered.messages == 0:
            skipped.append({
                "session_id": session.id,
                "title": session.title or "",
                "reason": "empty",
            })
            continue
        tag = _tag_for(session)
        if existing:
            try:
                await asyncio.to_thread(
                    kb.update,
                    existing["source"],
                    existing["title"],
                    rendered.content,
                    tags=[tag],
                    frontmatter=_frontmatter(session, rendered),
                )
            except Exception as exc:  # noqa: BLE001 - report per-session failure
                errors.append({
                    "session_id": session.id,
                    "title": existing["title"],
                    "error": str(exc)[:300],
                })
                continue
            updated.append({
                "session_id": session.id,
                "title": existing["title"],
                "source_path": existing["source"],
                "truncated": rendered.truncated,
            })
            continue
        title = _choose_title(
            _base_title(session), session.id, used_titles, used_slugs
        )
        used_titles.add(title.casefold())
        slug = _slugify(title)
        if slug:
            used_slugs.add(slug)
        try:
            path = await asyncio.to_thread(
                kb.add,
                title,
                rendered.content,
                tags=[tag],
                frontmatter=_frontmatter(session, rendered),
            )
        except Exception as exc:  # noqa: BLE001
            errors.append({
                "session_id": session.id,
                "title": title,
                "error": str(exc)[:300],
            })
            continue
        imported.append({
            "session_id": session.id,
            "title": title,
            "source_path": str(path),
            "truncated": rendered.truncated,
        })
    return {
        "imported": imported,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "total": len(metadata) + len(missing),
        "overwrite": bool(overwrite),
    }
