"""session maintenance responsibilities; public facade: memory.session."""
from __future__ import annotations

from pathlib import Path

# 轮转时保留最近 N 天活跃会话与全部置顶会话；更早的未置顶会话归档进独立库。
ROTATE_KEEP_DAYS = 7

# 终态检查点/运行数据清理：检查点只剩续跑必需的小字段，图片 base64 载荷变引用。
_TERMINAL_STATUSES = ("completed", "stopped")
_COMPACT_MARKER = '"compacted"'
_SHOT_URL_PREFIX = "browser/shot/"


def _is_shot_url(url) -> bool:
    return isinstance(url, str) and url.startswith(_SHOT_URL_PREFIX)


def _remember_shot(url, names: set[str]) -> None:
    if isinstance(url, str) and url.startswith(_SHOT_URL_PREFIX):
        name = url[len(_SHOT_URL_PREFIX):]
        if name and "/" not in name and "\\" not in name:
            names.add(name)


def _mark_shot_cards(data, changed_list: list[int], names: set[str]):
    """递归把 cards / tool_steps 里指向临时截图的图片卡片标记 expired。"""
    if isinstance(data, dict):
        if data.get("type") == "image" and _is_shot_url(data.get("url")):
            _remember_shot(data.get("url"), names)
            if not data.get("expired"):
                data["expired"] = True
                changed_list[0] += 1
        for value in data.values():
            if isinstance(value, (dict, list)):
                _mark_shot_cards(value, changed_list, names)
    elif isinstance(data, list):
        for item in data:
            _mark_shot_cards(item, changed_list, names)
    return data


def _compact_terminal_checkpoint(
    raw: str, fallback_phase: str = ""
) -> tuple[str, bool, int]:
    """终态检查点只保留 open_questions 等续跑后仍被引用的字段。

    返回 (compact JSON 或空字符串, 是否有未解决的 open_questions, 释放字节数)。
    没有未解决项时返回空字符串，调用方据此删除行/清空列。
    """
    import json

    try:
        state = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return raw, True, 0
    if not isinstance(state, dict):
        return raw, True, 0
    gaps = [
        gap for gap in (state.get("open_questions") or [])
        if isinstance(gap, dict) and not gap.get("resolved")
    ][-5:]
    if not gaps:
        return "", False, len(raw)
    compact = {
        "version": 2,
        "phase": state.get("phase") or fallback_phase,
        "open_questions": gaps,
        "compacted": True,
    }
    encoded = json.dumps(compact, ensure_ascii=False)
    return encoded, True, max(0, len(raw) - len(encoded))


def _strip_state_media(raw: str) -> tuple[str, int, int]:
    """把 wire/checkpoint state 里 transcript 的图片 base64 换成引用。

    保留 path 格式图片与其余协议结构；返回 (新字符串, 释放字节数, 替换图片数)。
    """
    import json

    from ethan.core.wire_transcript import image_reference

    try:
        state = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return raw, 0, 0
    if not isinstance(state, dict):
        return raw, 0, 0
    changed = 0
    for message in state.get("transcript") or []:
        if not isinstance(message, dict):
            continue
        images = message.get("images") or []
        stripped = []
        for image in images:
            if isinstance(image, dict) and image.get("data"):
                stripped.append(image_reference(image))
                changed += 1
            else:
                stripped.append(image)
        if images:
            message["images"] = stripped
    if not changed:
        return raw, 0, 0
    encoded = json.dumps(state, ensure_ascii=False)
    return encoded, max(0, len(raw) - len(encoded)), changed


class SessionMaintenanceMixin:
    async def cleanup_empty(self) -> int:
        """删除没有任何消息的空 session，返回删除数量。"""
        cursor = await self._db.execute(
            "DELETE FROM sessions WHERE id NOT IN (SELECT DISTINCT session_id FROM messages)"
        )
        await self._db.commit()
        return cursor.rowcount


    async def cleanup_trivial(self) -> tuple[int, list[str]]:
        """删除无意义会话：空会话 + 只含试探性消息的会话 + 无回复的单条会话，返回 (deleted_count, deleted_ids)。"""
        import re

        trivial_patterns = re.compile(
            r"^(h[ei]|hi|hello|hey|yo|test|测试|你好|你是谁|谁|在吗|在不在|你是什么|什么|哈喽|嗨|ok|okay|嗯|哦|喂|1|11|111|aaa|啊|哈|嘿|\.+|。+|…+|\?+|？+|!+|！+)$",
            re.IGNORECASE,
        )
        max_msg_count = 4
        deleted_ids: list[str] = []

        # 1) 空会话（无任何消息）
        async with self._db.execute(
            "SELECT id FROM sessions WHERE id NOT IN (SELECT DISTINCT session_id FROM messages)"
        ) as cursor:
            deleted_ids.extend(row[0] for row in await cursor.fetchall())

        # 2) 只有 user 消息且 assistant 回复为空的会话（发了但没得到回复，abandoned）
        async with self._db.execute(
            """
            SELECT s.id
            FROM sessions s
            JOIN messages m ON m.session_id = s.id
            GROUP BY s.id
            HAVING COUNT(m.id) <= 2
               AND SUM(CASE WHEN m.role = 'assistant' AND length(trim(m.content)) > 0 THEN 1 ELSE 0 END) = 0
            """,
        ) as cursor:
            for row in await cursor.fetchall():
                if row[0] not in deleted_ids:
                    deleted_ids.append(row[0])

        # 3) 消息内容全为试探性的会话
        async with self._db.execute(
            """
            SELECT s.id, GROUP_CONCAT(m.content, '\x1f') as contents, COUNT(m.id) as cnt
            FROM sessions s
            JOIN messages m ON m.session_id = s.id
            WHERE m.role IN ('user', 'assistant')
            GROUP BY s.id
            HAVING cnt <= ?
            """,
            (max_msg_count,),
        ) as cursor:
            rows = await cursor.fetchall()

        for sid, contents_concat, _ in rows:
            if sid in deleted_ids:
                continue
            msgs = contents_concat.split("\x1f") if contents_concat else []
            if all(trivial_patterns.match(m.strip()) for m in msgs if m.strip()):
                deleted_ids.append(sid)

        if deleted_ids:
            placeholders = ",".join("?" * len(deleted_ids))
            await self._db.execute(f"DELETE FROM sessions WHERE id IN ({placeholders})", deleted_ids)
            await self._db.commit()

        return len(deleted_ids), deleted_ids


    SESSION_DB_SIZE_THRESHOLD = (
        500 * 1024 * 1024
    )  # 500 MB — SQLite 可轻松处理 GB 级数据，10MB 阈值过于激进导致频繁清空用户数据

    async def rotate_if_needed(
        self,
        threshold: int = SESSION_DB_SIZE_THRESHOLD,
        keep_days: int = ROTATE_KEEP_DAYS,
    ) -> bool:
        """如果 sessions.db 超过 threshold，把 keep_days 前的未置顶会话归档并移出主库。

        保留：最近 keep_days 天内活跃（updated_at >= cutoff）或置顶（pinned_at > 0）的会话。
        只归档更早的未置顶会话，归档文件名按被归档会话的时间跨度命名：
        sessions.{start}~{end}.db（重名加序号）。

        步骤：VACUUM INTO 快照整库到临时文件 → 在副本里删掉要保留的会话（只留归档部分）
        → 主库按同一谓词删除（期间重新活跃/置顶的会话自动留下，宁重勿丢）→ 重命名落位。
        使用 VACUUM INTO 做原子快照（不受并发连接影响），最后 VACUUM 回收空间。
        返回 True 表示执行了轮转。
        """
        if keep_days < 1:
            raise ValueError(f"keep_days 必须 >= 1，收到 {keep_days}")
        if not self._db_path.exists():
            return False
        size = self._db_path.stat().st_size
        if size < threshold:
            return False

        import time
        from datetime import datetime

        cutoff = time.time() - keep_days * 86400
        async with self._db.execute(
            "SELECT COUNT(*), MIN(created_at), MAX(updated_at) FROM sessions "
            "WHERE updated_at < ? AND pinned_at = 0",
            (cutoff,),
        ) as cursor:
            row = await cursor.fetchone()
        if not row or not row[0]:
            return False  # 没有可轮转的旧会话，不产出空归档

        def _fmt(ts: float) -> str:
            return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

        start_date = _fmt(row[1])
        end_date = _fmt(row[2])

        from ethan.core.paths import user_session_archive_dir

        archive_dir = user_session_archive_dir()
        archive_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = archive_dir / f".rotate-tmp-{int(time.time() * 1000)}.db"

        archived_sessions = 0
        archived_messages = 0
        remove_sql = "updated_at < ? AND pinned_at = 0"
        try:
            # ── 1. 原子快照整库到临时文件（VACUUM INTO 不能在事务内跑） ──
            # 清除可能残留的旧 tmp（同毫秒极少见，删掉保证 VACUUM INTO 目标不存在）
            tmp_path.unlink(missing_ok=True)
            quoted = str(tmp_path).replace("'", "''")
            await self._db.execute(f"VACUUM INTO '{quoted}'")

            # ── 2. 副本里删掉要保留的会话 → 只留归档部分 ──
            import aiosqlite

            arch = await aiosqlite.connect(str(tmp_path))
            try:
                await arch.execute("PRAGMA foreign_keys=ON")
                async with arch.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inline_image_migration_skipped'"
                ) as cur:
                    has_skipped = await cur.fetchone() is not None
                if has_skipped:
                    await arch.execute(
                        "DELETE FROM inline_image_migration_skipped WHERE message_id IN "
                        "(SELECT id FROM messages WHERE session_id IN "
                        "(SELECT id FROM sessions WHERE updated_at >= ? OR pinned_at > 0))",
                        (cutoff,),
                    )
                await arch.execute(
                    "DELETE FROM sessions WHERE updated_at >= ? OR pinned_at > 0",
                    (cutoff,),
                )
                await arch.commit()
                async with arch.execute("SELECT COUNT(*) FROM sessions") as cur:
                    archived_sessions = (await cur.fetchone())[0]
                async with arch.execute("SELECT COUNT(*) FROM messages") as cur:
                    archived_messages = (await cur.fetchone())[0]
            finally:
                await arch.close()

            if not archived_sessions:
                tmp_path.unlink(missing_ok=True)
                return False

            # ── 3. 主库按同一谓词删除（期间重新活跃/置顶的会话自动留下） ──
            async with self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inline_image_migration_skipped'"
            ) as cur:
                main_has_skipped = await cur.fetchone() is not None
            if main_has_skipped:
                await self._db.execute(
                    "DELETE FROM inline_image_migration_skipped WHERE message_id IN "
                    "(SELECT id FROM messages WHERE session_id IN "
                    f"(SELECT id FROM sessions WHERE {remove_sql}))",
                    (cutoff,),
                )
            await self._db.execute(
                f"DELETE FROM sessions WHERE {remove_sql}", (cutoff,)
            )
            await self._db.commit()

            # ── 4. 命名 + 落位：sessions.{start}~{end}.db，重名加序号 ──
            archive_path = archive_dir / f"sessions.{start_date}~{end_date}.db"
            counter = 1
            while archive_path.exists():
                archive_path = archive_dir / f"sessions.{start_date}~{end_date}.{counter}.db"
                counter += 1
            tmp_path.rename(archive_path)
        except Exception:
            # 任一步失败：回滚主库残留事务，清理临时快照（回滚失败时保留快照记日志）
            try:
                await self._db.rollback()
            except Exception:
                import logging

                logging.getLogger(__name__).exception(
                    "[SessionStore] 轮转失败且主库回滚失败，临时快照保留在 %s", tmp_path
                )
                raise
            try:
                tmp_path.unlink(missing_ok=True)
                for ext in ("-wal", "-shm", "-journal"):
                    Path(str(tmp_path) + ext).unlink(missing_ok=True)
            except OSError:
                pass
            raise

        # 回收空间（VACUUM 需要无事务，可能因并发连接失败 — 失败也无妨，空页会被复用）
        try:
            await self._db.execute("VACUUM")
        except Exception:
            pass

        import logging

        logging.getLogger(__name__).info(
            "[SessionStore] Rotated sessions.db (%.1f MB → %s): archived %d sessions / %d messages, archive: %s",
            size / 1024 / 1024,
            archive_path.name,
            archived_sessions,
            archived_messages,
            archive_path,
        )
        return True


    async def cleanup_terminal_runs(
        self,
        *,
        vacuum_min_bytes: int = 5 * 1024 * 1024,
    ) -> dict[str, int | bool]:
        """清理终态运行检查点与 wire/checkpoint 中残留的 base64 图片载荷。

        - 终态（completed/stopped）消息：已有 message_wire_transcripts 时把
          run_checkpoints.state 与 messages.run_checkpoint 压成只含
          version/phase/open_questions/compacted 的小对象（schedule 仍能读到
          未解决的 open_questions）；没有 wire 行的老数据只剥离图片载荷，保留
          transcript 供 load_wire_transcripts 回退。
        - 所有 message_wire_transcripts（含 interrupted/running）：只把
          transcript 里的 images[].data 换成 omitted 引用，保留 path 图片与
          协议结构，续聊/恢复仍可用。
        - 未定稿检查点：保留全部结构化字段与 transcript，仅剥离其中图片载荷。
        幂等：二次运行无变化；释放足够空间时 best-effort VACUUM。
        """
        import logging

        stats: dict[str, int | bool] = {
            "wire_rows": 0,
            "wire_images": 0,
            "terminal_checkpoints": 0,
            "checkpoint_images": 0,
            "freed_bytes": 0,
            "changed": False,
            "vacuumed": False,
        }
        freed = 0

        # ── 1. 所有 wire transcript：base64 图片 → omitted 引用 ──
        async with self._db.execute(
            "SELECT message_id FROM message_wire_transcripts WHERE instr(state, '\"data\"') > 0"
        ) as cur:
            wire_ids = [row[0] for row in await cur.fetchall()]
        for index, mid in enumerate(wire_ids, 1):
            async with self._db.execute(
                "SELECT state FROM message_wire_transcripts WHERE message_id=?", (mid,)
            ) as cur:
                row = await cur.fetchone()
            if not row:
                continue
            new_state, saved, count = _strip_state_media(row[0])
            if count:
                await self._db.execute(
                    "UPDATE message_wire_transcripts SET state=? WHERE message_id=?",
                    (new_state, mid),
                )
                stats["wire_rows"] = int(stats["wire_rows"]) + 1
                stats["wire_images"] = int(stats["wire_images"]) + count
                freed += saved
            if index % 20 == 0:
                await self._db.commit()
        await self._db.commit()

        # ── 2. 终态检查点：压缩；无 wire 回退行时仅剥离图片 ──
        async with self._db.execute(
            "SELECT rc.message_id FROM run_checkpoints rc "
            "JOIN messages m ON m.id = rc.message_id "
            "WHERE m.status IN ('completed', 'stopped') AND ("
            "instr(rc.state, '\"transcript\"') > 0 OR "
            "(length(COALESCE(m.run_checkpoint, '')) > 0 "
            "AND instr(m.run_checkpoint, '\"compacted\"') = 0)) "
            "UNION "
            "SELECT id FROM messages WHERE status IN ('completed', 'stopped') "
            "AND length(COALESCE(run_checkpoint, '')) > 0 "
            "AND instr(run_checkpoint, '\"compacted\"') = 0"
        ) as cur:
            terminal_ids = [row[0] for row in await cur.fetchall()]

        for index, mid in enumerate(terminal_ids, 1):
            async with self._db.execute(
                "SELECT status, COALESCE(run_checkpoint, '') FROM messages WHERE id=?",
                (mid,),
            ) as cur:
                msg_row = await cur.fetchone()
            if not msg_row:
                continue
            status, legacy = msg_row
            async with self._db.execute(
                "SELECT state FROM run_checkpoints WHERE message_id=?", (mid,)
            ) as cur:
                rc_row = await cur.fetchone()
            rc_state = rc_row[0] if rc_row else ""
            async with self._db.execute(
                "SELECT 1 FROM message_wire_transcripts WHERE message_id=?", (mid,)
            ) as cur:
                has_wire = await cur.fetchone() is not None

            if has_wire:
                # 有 wire 回退时不依赖 transcript；压成续跑后仍被引用的字段，
                # 没有未解决 open_questions 时整行删除（messages 列清空）。
                source = rc_state or legacy
                if not source:
                    continue
                compact, keep, saved = _compact_terminal_checkpoint(source, status)
                changed_here = False
                if keep:
                    if rc_state and compact != rc_state:
                        await self._db.execute(
                            "UPDATE run_checkpoints SET state=? WHERE message_id=?",
                            (compact, mid),
                        )
                        changed_here = True
                    if legacy and compact != legacy:
                        await self._db.execute(
                            "UPDATE messages SET run_checkpoint=? WHERE id=?",
                            (compact, mid),
                        )
                        changed_here = True
                else:
                    if rc_state:
                        await self._db.execute(
                            "DELETE FROM run_checkpoints WHERE message_id=?", (mid,)
                        )
                        changed_here = True
                    if legacy:
                        await self._db.execute(
                            "UPDATE messages SET run_checkpoint='' WHERE id=?", (mid,)
                        )
                        changed_here = True
                if changed_here:
                    stats["terminal_checkpoints"] = int(stats["terminal_checkpoints"]) + 1
                    freed += saved
            else:
                for table, column, current in (
                    ("run_checkpoints", "state", rc_state),
                    ("messages", "run_checkpoint", legacy),
                ):
                    if not current:
                        continue
                    new_value, saved, count = _strip_state_media(current)
                    if not count:
                        continue
                    where = "message_id" if table == "run_checkpoints" else "id"
                    await self._db.execute(
                        f"UPDATE {table} SET {column}=? WHERE {where}=?", (new_value, mid)
                    )
                    stats["checkpoint_images"] = int(stats["checkpoint_images"]) + count
                    freed += saved
            if index % 20 == 0:
                await self._db.commit()
        await self._db.commit()

        # ── 3. 未定稿检查点：保留结构与 transcript，只剥离 base64 图片 ──
        async with self._db.execute(
            "SELECT rc.message_id FROM run_checkpoints rc "
            "JOIN messages m ON m.id = rc.message_id "
            "WHERE m.status NOT IN ('completed', 'stopped') "
            "AND instr(rc.state, '\"data\"') > 0 "
            "UNION "
            "SELECT id FROM messages WHERE status NOT IN ('completed', 'stopped') "
            "AND instr(COALESCE(run_checkpoint, ''), '\"data\"') > 0"
        ) as cur:
            pending_ids = [row[0] for row in await cur.fetchall()]

        for mid in pending_ids:
            async with self._db.execute(
                "SELECT COALESCE(run_checkpoint, '') FROM messages WHERE id=?", (mid,)
            ) as cur:
                legacy_row = await cur.fetchone()
            legacy = legacy_row[0] if legacy_row else ""
            async with self._db.execute(
                "SELECT state FROM run_checkpoints WHERE message_id=?", (mid,)
            ) as cur:
                rc_row = await cur.fetchone()
            rc_state = rc_row[0] if rc_row else ""
            for table, column, current in (
                ("run_checkpoints", "state", rc_state),
                ("messages", "run_checkpoint", legacy),
            ):
                if not current:
                    continue
                new_value, saved, count = _strip_state_media(current)
                if not count:
                    continue
                where = "message_id" if table == "run_checkpoints" else "id"
                await self._db.execute(
                    f"UPDATE {table} SET {column}=? WHERE {where}=?", (new_value, mid)
                )
                stats["checkpoint_images"] = int(stats["checkpoint_images"]) + count
                freed += saved
        await self._db.commit()

        stats["freed_bytes"] = freed
        stats["changed"] = any(
            int(stats[key]) > 0
            for key in ("wire_rows", "wire_images", "terminal_checkpoints", "checkpoint_images")
        )
        if freed >= vacuum_min_bytes:
            try:
                await self._db.execute("VACUUM")
                stats["vacuumed"] = True
            except Exception:
                logging.getLogger(__name__).debug(
                    "[SessionStore] cleanup_terminal_runs VACUUM skipped", exc_info=True
                )
        if stats["changed"]:
            logging.getLogger(__name__).info(
                "[SessionStore] cleanup_terminal_runs: wire=%s rows/%s images, "
                "terminal_checkpoints=%s, checkpoint_images=%s, freed=%.1f MB, vacuum=%s",
                stats["wire_rows"], stats["wire_images"],
                stats["terminal_checkpoints"], stats["checkpoint_images"],
                freed / 1024 / 1024, stats["vacuumed"],
            )
        return stats

    async def cleanup_session_shot_assets(self, session_id: str) -> dict[str, int]:
        """会话结论时清理本会话的浏览器截图引用（browser/shot/shot-*）。

        截图本身是临时文件（30min / 200 张自动清理），file_read 不再把它复制进
        长期资产。这里在会话收尾时把 messages.cards / tool_steps 中指向
        `browser/shot/shot-*` 的图片卡片标记 `expired=True`，避免历史过程记录
        长期保留破图引用；同时删除对应的 browser-shots 文件。

        幂等：已标记 expired 的卡片跳过。返回 {"cards": 处理张数, "files": 删除文件数}。
        """
        import json as _json
        import logging

        logger = logging.getLogger(__name__)
        stats = {"cards": 0, "files": 0}
        shot_names: set[str] = set()

        async with self._db.execute(
            "SELECT id, cards, tool_steps FROM messages WHERE session_id = ? "
            "AND (instr(COALESCE(cards, ''), 'browser/shot/') > 0 "
            "  OR instr(COALESCE(tool_steps, ''), 'browser/shot/') > 0)",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()

        for row_id, cards_raw, steps_raw in rows:
            for column, raw in (("cards", cards_raw), ("tool_steps", steps_raw)):
                if not raw:
                    continue
                try:
                    data = _json.loads(raw)
                except (ValueError, TypeError):
                    continue
                changed_list = [0]
                new_data = _mark_shot_cards(data, changed_list, shot_names)
                changed = changed_list[0]
                if changed:
                    await self._db.execute(
                        f"UPDATE messages SET {column} = ? WHERE id = ?",
                        (_json.dumps(new_data, ensure_ascii=False), row_id),
                    )
                    stats["cards"] += changed
        await self._db.commit()

        if shot_names:
            try:
                from ethan.core.paths import user_data_dir

                shots = user_data_dir() / "browser-shots"
                for name in shot_names:
                    # 其他会话可能还引用同一个临时截图：仍被引用时只标记失效，
                    # 不删文件（等最后一个引用它的会话收尾或 30min 自动清理）。
                    if await self._shot_referenced_by_other_session(name, session_id):
                        continue
                    try:
                        p = shots / name
                        if p.is_file():
                            p.unlink()
                            stats["files"] += 1
                    except OSError:
                        logger.debug("remove shot failed: %s", name, exc_info=True)
            except Exception:
                logger.debug("shot dir resolution failed", exc_info=True)
        return stats

    async def _shot_referenced_by_other_session(self, name: str, session_id: str) -> bool:
        """检查 browser/shot/<name> 是否还被其他会话的消息引用。"""
        needle = f"browser/shot/{name}"
        try:
            async with self._db.execute(
                "SELECT 1 FROM messages WHERE session_id != ? "
                "AND (instr(COALESCE(cards, ''), ?) > 0 "
                "  OR instr(COALESCE(tool_steps, ''), ?) > 0) LIMIT 1",
                (session_id, needle, needle),
            ) as cur:
                return await cur.fetchone() is not None
        except Exception:
            # 查询失败时保守处理：视为仍被引用，不删文件（文件 30min 后会自动清）
            return True
