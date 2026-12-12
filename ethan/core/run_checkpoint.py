"""Crash-safe run state and wire transcript, committed before tool dispatch.

No checkpoint is an execution journal that permits automatic side-effect replay.
An unfinished call is always uncertain, even if cancellation was requested.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, is_dataclass

from ethan.core.wire_transcript import (
    checkpoint_wire_message, complete_wire, restore_wire, wire_message,  # noqa: F401
)
from ethan.providers.base import Message

# 汇报 / 记缺口不是「动作」：它们没有副作用，不该占检查点里的步骤与在途记账。
_NON_ACTION_TOOLS = frozenset({"progress_note", "note_gap"})


def resume_context(checkpoint: dict) -> str:
    """Structured, bounded recovery context; unknown execution is not failure."""
    if not checkpoint:
        return ""
    fields = {k: checkpoint.get(k) for k in (
        "goal", "iteration", "phase", "completed_steps", "todos", "artifacts", "inflight", "open_questions"
    )}
    fields["completed_steps"] = (fields["completed_steps"] or [])[-10:]
    fields["inflight"] = (fields["inflight"] or [])[-20:]
    fields["open_questions"] = [g for g in (fields["open_questions"] or []) if not g.get("resolved")][-5:]
    return (
        "\n\n运行检查点（结构化事实，不是重新执行指令）：\n"
        + json.dumps(fields, ensure_ascii=False)
        + "\n已完成步骤不要从头重做。inflight 的工具可能已经产生副作用，执行结果未知；"
        "禁止自动重放。先用只读查询/检查产物核实；无法核实就向用户明确说明未知状态。"
        "open_questions 是上一轮没拿到的信息：先尝试补齐，补不了就明确告诉用户还缺什么。"
    )


class RunCheckpointRecorder:
    """Serialize concurrent completion hooks and write one transaction per event."""

    _MAX_OPEN_QUESTIONS = 5

    def __init__(self, store, session_id: str, message_id: int, messages: list[Message]):
        self.store = store
        self.session_id = session_id
        self.message_id = message_id
        self.history_len = len(messages)
        self.state = {
            "version": 2, "goal": next((m.content for m in reversed(messages) if m.role == "user"), ""),
            "iteration": 0, "phase": "created", "completed_steps": [],
            "todos": [], "artifacts": [], "inflight": [], "transcript": [],
            "open_questions": [],
        }
        self._lock = asyncio.Lock()

    def _record_gap(self, args: dict) -> None:
        """记录 / 解决一条信息缺口。缺口随检查点跨轮保留，下一轮接着补。

        只留未解决的，最多 _MAX_OPEN_QUESTIONS 条：阻塞的优先，其次新近的。
        resolved 的直接消掉，不留历史，避免每轮把 JSON 越写越长。
        """
        gaps = [g for g in self.state.get("open_questions", []) if not g.get("resolved")]
        resolved = str(args.get("resolved") or "").strip()
        if resolved:
            gaps = [g for g in gaps if g["question"] != resolved and resolved not in g["question"]]
        else:
            question = str(args.get("question") or "").strip()
            if question:
                entry = {
                    "question": question,
                    "why": str(args.get("why") or "").strip()[:300],
                    "blocking": bool(args.get("blocking")),
                    "tried": str(args.get("tried") or "").strip()[:300],
                    "round": self.state.get("iteration", 0),
                }
                for gap in gaps:
                    if gap["question"] == question:
                        gap.update(entry)
                        break
                else:
                    gaps.append(entry)
        # 阻塞的优先，其次新近的；同优先级里保留后记的（按插入位置倒序）。
        ranked = sorted(
            enumerate(gaps),
            key=lambda pair: (not pair[1].get("blocking"), -int(pair[1].get("round", 0)), -pair[0]),
        )
        keep = {id(gap) for _, gap in ranked[:self._MAX_OPEN_QUESTIONS]}
        self.state["open_questions"] = [gap for gap in gaps if id(gap) in keep]  # 保持记录顺序

    async def __call__(self, payload: dict) -> None:
        async with self._lock:
            kind = payload.get("kind", "iteration")
            if kind == "gap":
                # ask_user 超时等场景：只记缺口，不动轮次/阶段/transcript。
                self._record_gap(payload)
                self.state["updated_at"] = time.time()
                await self.store.persist_run_checkpoint(self.session_id, self.message_id, self.state)
                return
            self.state["iteration"] = payload.get("iteration", payload.get("iter", self.state["iteration"]))
            self.state["phase"] = payload.get("phase", kind)
            self.state["updated_at"] = time.time()
            transcript = payload.get("messages", payload.get("transcript"))
            if transcript is not None:
                # loop sends complete working history. Persist only this run's wire
                # delta so UI history can expand it without duplicating user turns.
                # Image payloads are persisted as references: this state is rewritten
                # in full on every event, and base64 screenshots would turn one run
                # into hundreds of megabytes of database-wide write locks.
                delta = transcript if "messages" in payload else transcript[payload.get("history_len", self.history_len):]
                self.state["transcript"] = [checkpoint_wire_message(m) for m in delta]
            call = payload.get("tool_call")
            if call is not None:
                call = asdict(call) if is_dataclass(call) else dict(call)
                cid = call["id"]
                inflight = self.state["inflight"]
                # 非动作工具不进 inflight，避免挤占 resume_context 的在途窗口。
                non_action = call["name"] in _NON_ACTION_TOOLS
                if kind in ("prepared", "started") and not any(c["id"] == cid for c in inflight) and not non_action:
                    inflight.append({**call, "state": "uncertain"})
                if kind == "cancelled":
                    for item in inflight:
                        if item["id"] == cid:
                            item["state"] = "cancelled_uncertain"
                if kind == "finished":
                    self.state["inflight"] = [c for c in inflight if c["id"] != cid]
                    if call["name"] == "note_gap":
                        # 工具本身不落库；缺口由检查点从这次调用的参数里记下来。
                        self._record_gap(call.get("arguments") or {})
                    if not non_action:
                        result = payload.get("result")
                        content = getattr(result, "content", "") if result is not None else ""
                        error = bool(payload.get("had_error", getattr(result, "is_error", False)))
                        self.state["completed_steps"] = [s for s in self.state["completed_steps"] if s["id"] != cid]
                        evidence = payload.get("receipt")
                        evidence = evidence if isinstance(evidence, dict) else None
                        if evidence:
                            from ethan.core.services.secrets_store import mask_text

                            evidence = json.loads(mask_text(json.dumps(evidence, ensure_ascii=False)))
                        self.state["completed_steps"].append({
                            "id": cid, "tool": call["name"],
                            "args_summary": json.dumps(call.get("arguments", {}), ensure_ascii=False)[:1000],
                            "result_summary": content[:2000], "state": evidence.get("status", "unknown") if evidence else "error" if error else "done",
                            "receipt": evidence,
                        })
                        args = call.get("arguments", {})
                        if call["name"] in ("todo_write", "update_plan") and not error:
                            self.state["todos"] = args.get("todos", args.get("plan", []))
                        if call["name"] == "plan_write" and not error:
                            self.state["todos"] = [{"idx": i + 1, "desc": str(step)[:500], "status": "pending", "note": ""}
                                                   for i, step in enumerate(args.get("steps", [])[:30])]
                        if call["name"] == "plan_update" and not error:
                            for step in self.state["todos"]:
                                if isinstance(step, dict) and step.get("idx") == args.get("idx"):
                                    step.update(status=args.get("status", "pending"), note=str(args.get("note", ""))[:500])
                        if call["name"] in ("deliver_file", "file_write", "write") and not error and (not evidence or evidence.get("verified") is True):
                            path = args.get("path", args.get("file_path"))
                            if path and path not in self.state["artifacts"]:
                                self.state["artifacts"].append(path)
            # prepared batch includes ALL calls, including not-yet-started ones.
            if kind == "prepared":
                for c in payload.get("tool_calls", []):
                    # 非动作工具不进 inflight，避免挤占 resume_context 的在途窗口。
                    if c["name"] not in _NON_ACTION_TOOLS and not any(item["id"] == c["id"] for item in self.state["inflight"]):
                        self.state["inflight"].append({**c, "state": "uncertain"})
                for m in self.state["transcript"]:
                    for c in m.get("tool_calls", []):
                        if c["name"] not in _NON_ACTION_TOOLS and not any(s["id"] == c["id"] for s in self.state["completed_steps"] + self.state["inflight"]):
                            self.state["inflight"].append({**c, "state": "uncertain"})
            await self.store.persist_run_checkpoint(self.session_id, self.message_id, self.state)

    async def finish(self, status: str) -> None:
        await self({"kind": status, "phase": status})
