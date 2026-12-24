"""人物事件幂等锚点账本（后端无关的本地持久化）。

知识库后端不一定保留 frontmatter（FilesystemBackend 会忽略它），而人物档案又
可能被模型/用户整篇改写，因此「哪些事件锚点已经写入过」需要一份独立、可原子
更新的账本：

    <user_data_dir>/people_events/anchors.json

键为 ``<scene>:<anchor>``，值记录人物/日期/季度/来源/写入时间。账本只服务
幂等判定，不存事件全文（原文在知识库档案里），也不含任何外发行为。

并发安全：进程内 threading.Lock + 临时文件原子替换；跨进程由 KB 写锁与
「读-改-写」窗口的幂等锚点兜底（同一锚点重复提交不会产生第二条事件，
档案层还有文本去重）。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()


def ledger_path() -> Path:
    """当前 profile 数据目录下的账本路径（随 ETHAN_DATA_DIR/profile 隔离）。"""
    from ethan.core.paths import user_data_dir

    return user_data_dir() / "people_events" / "anchors.json"


def load_ledger(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """读取账本；不存在/损坏时返回空 dict（不猜、不抛，避免阻断写入）。"""
    p = Path(path) if path else ledger_path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def ledger_key(scene: str, anchor: str) -> str:
    return f"{scene or 'work'}:{anchor}"


def has_anchor(ledger: dict[str, Any], scene: str, anchor: str) -> bool:
    return ledger_key(scene, anchor) in ledger


def record_anchors(
    records: list[dict[str, Any]],
    *,
    path: str | Path | None = None,
) -> None:
    """把成功写入的锚点并入账本并原子落盘。

    每条 record 至少含 scene/anchor/person/event_date；重复写入幂等。
    """
    if not records:
        return
    p = Path(path) if path else ledger_path()
    with _LOCK:
        current = load_ledger(p)
        changed = False
        now = datetime.now().isoformat(timespec="seconds")
        for rec in records:
            key = ledger_key(str(rec.get("scene") or "work"), str(rec["anchor"]))
            sources = [str(s) for s in (rec.get("sources") or []) if s]
            if key in current:
                # 已存在锚点：合并新佐证来源（多来源全部保留），不覆盖原记录。
                old = current[key]
                old_sources = list(old.get("sources") or [])
                merged_sources = list(dict.fromkeys([*old_sources, *sources]))
                if merged_sources != old_sources:
                    old["sources"] = merged_sources
                    changed = True
                continue
            current[key] = {
                "person": rec.get("person", ""),
                "event_date": rec.get("event_date", ""),
                "quarter": rec.get("quarter", ""),
                "sources": sources,
                "kind": rec.get("kind", "event"),
                "recorded_at": now,
            }
            changed = True
        if not changed:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{p.name}.tmp-{os.getpid()}")
        tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
