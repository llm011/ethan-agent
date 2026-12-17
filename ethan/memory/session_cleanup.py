"""会话库孤儿清理的共享 SQL 辅助（同步连接；运行期 aiosqlite 删除路径在
session_archive / session_maintenance 内联，谓词与这里保持一致）。

背景：`messages` / `sessions` 的子表里，多数带 `ON DELETE CASCADE` 外键，但
`inline_image_migration_skipped` 只有 `message_id` 主键、没有外键约束（老库甚至
可能没有这张表）。因此删除会话/消息前必须显式清掉该表中对应的行，否则会留下
永不回收的孤儿；归档副本连接也必须开 `PRAGMA foreign_keys=ON`，否则级联不生效。

这里的同步函数给「离线归档清理」用。
"""
from __future__ import annotations

import sqlite3

# messages 子表：按 message_id 级联（存在才删）
_MESSAGE_CHILD_TABLES = (
    "message_wire_transcripts",
    "run_checkpoints",
    "run_recovery",
    "schedule_message_attribution",
    "message_intermediate_blobs",
)
# sessions 子表：按 session_id 级联
_SESSION_CHILD_TABLES = (
    "message_wire_transcripts",
    "run_checkpoints",
    "run_recovery",
    "schedule_message_attribution",
    "message_intermediate_blobs",
    "background_tasks",
    "session_memory_snapshots",
)


def has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def cleanup_orphans_in_conn(conn: sqlite3.Connection) -> dict[str, int]:
    """同步连接：清理所有按 session_id/message_id 引用但父行已不存在的孤儿。

    返回 {table: deleted_rows}。不依赖外键是否开启；对缺失的旧表自动跳过。
    需要外键开启才会级联的子表在这里会被显式清理（按 message_id/session_id）。
    """
    deleted: dict[str, int] = {}

    def _count(sql: str, params: tuple = ()) -> int:
        cur = conn.execute(sql, params)
        n = cur.rowcount
        return n if n and n > 0 else 0

    # 无外键的 skipped 表
    if has_table(conn, "inline_image_migration_skipped"):
        n = _count(
            "DELETE FROM inline_image_migration_skipped WHERE message_id NOT IN "
            "(SELECT id FROM messages)"
        )
        if n:
            deleted["inline_image_migration_skipped"] = n

    # 任何带 message_id 子表里 message 已不存在的行
    for table in _MESSAGE_CHILD_TABLES:
        if not has_table(conn, table):
            continue
        n = _count(
            f'DELETE FROM "{table}" WHERE message_id NOT IN (SELECT id FROM messages)'
        )
        if n:
            deleted[table] = deleted.get(table, 0) + n

    # 任何带 session_id 子表里 session 已不存在的行
    for table in _SESSION_CHILD_TABLES:
        if not has_table(conn, table):
            continue
        n = _count(
            f'DELETE FROM "{table}" WHERE session_id NOT IN (SELECT id FROM sessions)'
        )
        if n:
            deleted[table] = deleted.get(table, 0) + n

    # 孤儿消息（session 不存在）——消息本身不应脱离会话存在
    n = _count(
        "DELETE FROM messages WHERE session_id NOT IN (SELECT id FROM sessions)"
    )
    if n:
        deleted["messages"] = n
    return deleted
