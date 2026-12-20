"""Ethan 插件配置 <-> 上游 SettingsIn 的映射。"""
from __future__ import annotations

from typing import Any

from ethan.core.config_parts.models import LarkAgentXConfig

_BACKEND_TO_UPSTREAM = {"ethan": "claude", "none": "none"}
_BACKEND_FROM_UPSTREAM = {"claude": "ethan", "none": "none"}


def to_upstream_settings(cfg: LarkAgentXConfig, *, remark: str = "", autostart: bool = False) -> dict[str, Any]:
    """生成完整合法的上游 SettingsIn（保留 remark/autostart）。"""
    return {
        "remark": remark,
        "autostart": bool(autostart),
        # 上游只接受 claude/codex/none；claude 在本插件中被替换为受限 Ethan 后端
        "agent_backend": _BACKEND_TO_UPSTREAM.get(cfg.backend, "none"),
        "agent_model": cfg.model,
        "workdir": cfg.workdir,
        "agent_timeout": cfg.timeout_seconds,
        "system_prompt": cfg.system_prompt,
        "context_scope": cfg.context_scope,
        "mark_read": cfg.mark_read,
        "reply_in_topic": cfg.reply_in_topic,
        "reply_mode": cfg.reply_mode,
        "reply_signature": cfg.reply_signature,
        "ack_reaction": cfg.ack_reaction,
        "deny_reply": cfg.deny_reply,
        "memory_enabled": cfg.memory_enabled,
        "memory_review_at": cfg.memory_review_at,
        "triggers": {
            "prefix": cfg.trigger_prefix,
            "chat_types": list(cfg.trigger_chat_types),
            "include_chats": list(cfg.include_chats),
            "exclude_chats": list(cfg.exclude_chats),
            "include_senders": list(cfg.include_senders),
            "exclude_senders": list(cfg.exclude_senders),
            "keywords": list(cfg.keywords),
            "group_at_only": cfg.group_at_only,
            "dm_enabled": cfg.dm_enabled,
            "self_chat_enabled": cfg.self_chat_enabled,
        },
    }


def from_upstream_settings(data: dict[str, Any], base: LarkAgentXConfig | None = None) -> LarkAgentXConfig:
    """把账号级 SettingsIn 转回插件配置（用于导入/展示；保留 enabled/region 等插件级字段）。"""
    base_data = base.model_dump() if base is not None else {}
    triggers = data.get("triggers") or {}
    base_data.update(
        {
            "region": base_data.get("region", "feishu"),
            "backend": _BACKEND_FROM_UPSTREAM.get(str(data.get("agent_backend") or ""), "none"),
            "model": str(data.get("agent_model") or ""),
            "workdir": str(data.get("workdir") or ""),
            "timeout_seconds": int(data.get("agent_timeout") or 0),
            "system_prompt": str(data.get("system_prompt") or ""),
            "context_scope": data.get("context_scope") or "anchor",
            "mark_read": bool(data.get("mark_read", True)),
            "reply_in_topic": bool(data.get("reply_in_topic", True)),
            "reply_mode": data.get("reply_mode") or "direct",
            "reply_signature": str(data.get("reply_signature") or ""),
            "ack_reaction": bool(data.get("ack_reaction", False)),
            "deny_reply": str(data.get("deny_reply") or ""),
            "memory_enabled": bool(data.get("memory_enabled", False)),
            "memory_review_at": str(data.get("memory_review_at", "") if "memory_review_at" in data else "00:00"),
            "trigger_prefix": str(triggers.get("prefix") or ""),
            "trigger_chat_types": list(triggers.get("chat_types") or []),
            "include_chats": list(triggers.get("include_chats") or []),
            "exclude_chats": list(triggers.get("exclude_chats") or []),
            "include_senders": list(triggers.get("include_senders") or []),
            "exclude_senders": list(triggers.get("exclude_senders") or []),
            "keywords": list(triggers.get("keywords") or []),
            "group_at_only": bool(triggers.get("group_at_only", False)),
            "dm_enabled": bool(triggers.get("dm_enabled", True)),
            "self_chat_enabled": bool(triggers.get("self_chat_enabled", False)),
        }
    )
    return LarkAgentXConfig.model_validate(base_data)
