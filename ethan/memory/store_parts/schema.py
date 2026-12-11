"""MemoryStore 的 schema 分组（mixin）。

由 store.py 按职责机械拆分，方法体保持原样；MemoryStore 在 store.py 组合这些 mixin。
"""
from __future__ import annotations

import logging
import sqlite3

from ethan.memory.records import (
    MemoryStatus,
)

logger = logging.getLogger(__name__)

_SCHEMA_VERSION = "4"
DAILY_SUMMARY_DATES_MAX = 3660


class SchemaMixin:
    def _init_schema(self) -> None:
        conn = self._conn
        assert conn is not None
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS structured_memory_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                memory_type TEXT NOT NULL,
                dimension TEXT NOT NULL,
                memory_key TEXT NOT NULL,
                content TEXT NOT NULL,
                structured_data TEXT NOT NULL DEFAULT '{}',
                scope_type TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                memory_domain TEXT NOT NULL DEFAULT 'general',
                memory_role TEXT NOT NULL DEFAULT 'task_context',
                status TEXT NOT NULL,
                evidence_level TEXT NOT NULL,
                confidence REAL NOT NULL,
                importance REAL NOT NULL,
                sensitivity TEXT NOT NULL DEFAULT 'normal',
                valid_from REAL,
                valid_until REAL,
                source_session_id TEXT,
                source_message_id TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                last_recalled_at REAL,
                superseded_by TEXT,
                forgotten_at REAL,
                dormant_at REAL,
                FOREIGN KEY (superseded_by) REFERENCES memories(id)
            );
            CREATE INDEX IF NOT EXISTS idx_memories_status_domain_type
                ON memories(status, memory_domain, memory_type);
            CREATE INDEX IF NOT EXISTS idx_memories_scope
                ON memories(scope_type, scope_id, status);
            CREATE INDEX IF NOT EXISTS idx_memories_key_scope
                ON memories(memory_key, scope_type, scope_id, memory_domain);
            CREATE INDEX IF NOT EXISTS idx_memories_validity
                ON memories(valid_until, status);
            CREATE INDEX IF NOT EXISTS idx_memories_updated
                ON memories(updated_at DESC);
            -- idx_memories_role_status 在下方 v3 migration 补列后建，不在这里——
            -- 旧库此列尚不存在，executescript 会因引用未定义列整体回滚。

            CREATE TABLE IF NOT EXISTS memory_evidence (
                id TEXT PRIMARY KEY,
                memory_id TEXT NOT NULL,
                candidate_id TEXT,
                evidence_level TEXT NOT NULL,
                source_session_id TEXT NOT NULL,
                source_message_id TEXT,
                source_role TEXT NOT NULL,
                source_quote TEXT NOT NULL,
                quote_hash TEXT NOT NULL,
                observed_at REAL,
                extractor_version TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE,
                UNIQUE(memory_id, source_session_id, source_message_id, quote_hash)
            );
            CREATE INDEX IF NOT EXISTS idx_evidence_memory
                ON memory_evidence(memory_id);
            CREATE INDEX IF NOT EXISTS idx_evidence_source
                ON memory_evidence(source_session_id, source_message_id);

            CREATE TABLE IF NOT EXISTS memory_candidates (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                memory_type TEXT NOT NULL,
                dimension TEXT NOT NULL,
                memory_key TEXT NOT NULL,
                content TEXT NOT NULL,
                structured_data TEXT NOT NULL DEFAULT '{}',
                scope_type TEXT NOT NULL,
                scope_id TEXT NOT NULL,
                memory_domain TEXT NOT NULL,
                evidence_level TEXT NOT NULL,
                confidence REAL NOT NULL,
                importance REAL NOT NULL,
                sensitivity TEXT NOT NULL,
                valid_from REAL,
                valid_until REAL,
                source_session_id TEXT NOT NULL,
                source_message_id TEXT,
                source_role TEXT NOT NULL,
                source_quote TEXT NOT NULL,
                extractor_name TEXT NOT NULL,
                extractor_version TEXT NOT NULL,
                extraction_job_key TEXT NOT NULL,
                fingerprint TEXT NOT NULL UNIQUE,
                processing_status TEXT NOT NULL,
                processing_reason TEXT NOT NULL DEFAULT '',
                admitted_memory_id TEXT,
                created_at REAL NOT NULL,
                processed_at REAL,
                FOREIGN KEY (admitted_memory_id) REFERENCES memories(id)
            );
            CREATE INDEX IF NOT EXISTS idx_candidates_status
                ON memory_candidates(processing_status, created_at);
            CREATE INDEX IF NOT EXISTS idx_candidates_key_scope
                ON memory_candidates(memory_key, scope_type, scope_id, memory_domain);

            CREATE TABLE IF NOT EXISTS daily_summaries (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                local_date TEXT NOT NULL,
                pipeline_version TEXT NOT NULL,
                memory_domain TEXT NOT NULL,
                summary_text TEXT NOT NULL,
                structured_data TEXT NOT NULL DEFAULT '{}',
                source_from REAL,
                source_until REAL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(user_id, local_date, pipeline_version, memory_domain)
            );

            CREATE TABLE IF NOT EXISTS consolidation_jobs (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT '',
                job_type TEXT NOT NULL,
                job_key TEXT NOT NULL UNIQUE,
                pipeline_version TEXT NOT NULL,
                status TEXT NOT NULL,
                source_from REAL,
                source_until REAL,
                attempt_count INTEGER NOT NULL DEFAULT 1,
                started_at REAL NOT NULL,
                completed_at REAL,
                error_message TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL DEFAULT '{}'
            );
        """)
        conn.execute(
            "INSERT OR REPLACE INTO structured_memory_meta(key, value) VALUES ('schema_version', ?)",
            (_SCHEMA_VERSION,),
        )

        # schema v3: 加 memory_role 列（召回层 intent→role 过滤的分类轴）。
        # 必须在 FTS reindex 之前跑——_reindex_fts 里 _record_from_row 会读 memory_role，
        # 旧库若无此列会 OperationalError。CREATE TABLE IF NOT EXISTS 对已存在的表是
        # no-op，旧库靠 ALTER TABLE 补列；PRAGMA table_info 检测列是否已存在避免重复
        # ALTER 报错。补列后按 dimension 前缀回填存量记忆的 role，让旧库也能参与
        # role 过滤；新记忆在 records.__post_init__ 里已推断好。
        existing_cols = {
            row[1] for row in conn.execute("PRAGMA table_info(memories)").fetchall()
        }
        # 守卫：用独立的 'v3_migrated' key 判断回填是否完成。schema_version 在上方
        # 已被无条件写为 "3"，不能用来判断回填状态——若 ALTER 成功但回填崩溃，
        # schema_version 已是 "3"、列已存在，下次启动会跳过回填。v3_migrated 只在
        # 回填全部成功后写入，保证中途崩溃时下次启动能重试。
        v3_done = conn.execute(
            "SELECT value FROM structured_memory_meta WHERE key='v3_migrated'"
        ).fetchone()
        need_v3_migrate = (
            "memory_role" not in existing_cols
            or v3_done is None
        )
        if need_v3_migrate:
            if "memory_role" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memories ADD COLUMN memory_role TEXT NOT NULL DEFAULT 'task_context'"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_role_status "
                "ON memories(memory_role, status)"
            )
            # 回填：role 仍为默认 task_context 但 dimension 前缀指向其他类的行。
            # dimension 一级前缀即 role，逐前缀批量 UPDATE。companion 域由 domain 隔离，
            # 不进 role 体系，其 dimension 前缀 companion 落到 task_context 兜底无妨。
            #
            # 覆盖所有 MEMORY_ROLES 中定义的前缀（identity/activity/decision/preference/
            # methodology/skill_experience/relationship），保证新旧记忆 role 一致。
            # skill/relationship 前缀的记忆若不回填会保持 task_context，导致 emotion
            # intent（role_filter=task_context）错误召回这些 GENERAL 域的工作记忆。
            #
            # 兼容：早期 v3 回填用的是 identity_fact/decision_record/preference_rule 等
            # 旧 role 名，后改为与 dimension 前缀对齐的 identity/decision/preference。这里
            # 先把旧名重置成 task_context，再按前缀统一回填，保证升级到新命名口径。
            conn.execute(
                "UPDATE memories SET memory_role='task_context' WHERE memory_role IN "
                "('identity_fact','decision_record','preference_rule')"
            )
            for prefix in (
                "identity", "activity", "decision", "preference",
                "methodology", "skill_experience", "relationship",
            ):
                conn.execute(
                    "UPDATE memories SET memory_role=? WHERE memory_role='task_context' "
                    "AND lower(dimension) LIKE ?",
                    (prefix, f"{prefix}%"),
                )
            conn.execute(
                "INSERT OR REPLACE INTO structured_memory_meta(key, value) "
                "VALUES ('v3_migrated', '1')"
            )

        # schema v4: 加 dormant_at 列（记忆休眠归档时间戳，遗忘/衰减功能）。
        # 与 v3 同理放在 FTS reindex 之前；索引必须在 ALTER 补列之后建，不能进
        # executescript——旧库此列尚不存在，executescript 会因引用未定义列整体回滚。
        # 无需回填——旧行 NULL 即"从未休眠"。守卫只看列存在性；仍写 v4_migrated
        # meta key 保持与 v3 相同的防御模式（本迁移无回填步骤，key 用于审计）。
        if "dormant_at" not in existing_cols:
            conn.execute("ALTER TABLE memories ADD COLUMN dormant_at REAL")
            logger.info("schema v4: added memories.dormant_at")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_memories_dormant "
            "ON memories(status, dormant_at)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO structured_memory_meta(key, value) "
            "VALUES ('v4_migrated', '1')"
        )

        try:
            # schema v2: 修中文词法通道。v1 用默认 unicode61 tokenizer + 原文索引，
            # CJK 整段是单个 token，FTS5 是 token 相等匹配不做子串 → 中文 query 全 0
            # 命中，词法通道形同虚设，召回全压在向量一路。
            #
            # 探针（probe_lexical.py）实测四种方案：trigram + OR 三字仍是 0 命中；
            # 唯一有效的是 **unicode61 + 二字索引 + OR 二字查询**（59.2% 精度 / 24%
            # case 覆盖）。所以这里保持默认 unicode61 tokenizer，但在写入时把
            # content/memory_key/searchable_data 都转成 bigram 串（CJK 切二字、ASCII
            # 词整取），查询侧同样用 bigram OR。token 相等匹配于是能在 bigram 粒度
            # 命中：「用户偏好用中文交流」→ 索引含「用户」「户偏」「偏好」…，查询
            # 「中文」→ OR「中文」，命中。
            #
            # FTS5 不支持 ALTER，只能 DROP + 重建；数据在 memories 表，重建无损。
            fts_ver = conn.execute(
                "SELECT value FROM structured_memory_meta WHERE key='fts_version'"
            ).fetchone()
            need_reindex = fts_ver is None or fts_ver[0] != "2"
            if need_reindex:
                conn.execute("DROP TABLE IF EXISTS memory_fts")
            conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    memory_id UNINDEXED,
                    content,
                    memory_key,
                    dimension,
                    searchable_data
                )
            """)
            self._fts_available = True
            if need_reindex:
                # DROP+重建后 FTS 表空了，旧库的 active/disputed 记忆不会自动回流——
                # _sync_fts 只在写入时触发。这里把现存记忆重建索引，否则升级后词法
                # 通道会在首次写入前持续 0 命中。
                #
                # 迁移**必须原子**：fts_version 等 reindex 全部成功后才写。若先写
                # fts_version=2 再 reindex，_reindex_fts 因某行损坏的 structured_data
                # 抛异常（见下方 except）时 meta 已标记 v2、索引却半残，下次启动
                # need_reindex 为 False，词法通道永久降级。后置写入保证失败时旧版本
                # 仍在 meta，下次启动能重试。
                self._reindex_fts(conn)
                conn.execute(
                    "INSERT OR REPLACE INTO structured_memory_meta(key, value) "
                    "VALUES ('fts_version', '2')"
                )
        except Exception:
            # 不只 DatabaseError：_reindex_fts 里 _record_from_row 的 json.loads 可能
            # 因某行损坏的 structured_data 抛 JSONDecodeError（非 sqlite 异常）。
            # 任何异常都置 FTS 不可用，回退 LIKE 通道；fts_version 保持旧值（后置写入
            # 保证的），下次启动 need_reindex 仍为 True，能重试，不会永久降级。
            self._fts_available = False
            logger.warning("memory FTS 初始化失败，回退 LIKE 通道", exc_info=True)
        conn.commit()

    def _reindex_fts(self, conn: sqlite3.Connection) -> None:
        """从 memories 表把所有 active/disputed 记忆重建进 memory_fts。

        只在 schema v2 升级时调一次。逐行取 record 再走 _sync_fts，复用 bigram
        索引逻辑，保证迁移后的索引与正常运行时一致。
        """
        if not self._fts_available:
            return
        rows = conn.execute(
            "SELECT * FROM memories WHERE status IN (?, ?)",
            (MemoryStatus.ACTIVE.value, MemoryStatus.DISPUTED.value),
        ).fetchall()
        for row in rows:
            self._sync_fts(conn, self._record_from_row(row))

