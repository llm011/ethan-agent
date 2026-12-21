"""LarkAgentX 插件工具：让主 Ethan agent 读写 LarkAgentX 账号的本地消息。

所有操作都经由插件 service 层调用本机 LarkAgentX 服务：
- 只读：账号列表、会话列表、会话/话题消息、长期记忆、设置查看。
- 对外副作用：发送消息、按会话开关触发、更新账号级设置、修改长期记忆
  （`side_effect=True`，受渠道主人守卫与授权流程约束）。
- 账号增删/扫码/启停等生命周期管理不在这里暴露，仍走设置页。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from ethan.tools.base import BaseTool


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


async def _call(fn, *args, **kwargs) -> str:
    from ethan.plugins.larkagentx import service

    try:
        result = await fn(*args, **kwargs)
    except service.PluginError as exc:
        return f"LarkAgentX 错误: {exc.detail}"
    except Exception as exc:  # noqa: BLE001 — 返回可读错误给模型，不泄露堆栈/凭证
        detail = getattr(exc, "detail", "") or "内部错误"
        if hasattr(exc, "detail"):
            return f"LarkAgentX 错误: {detail}"
        return f"LarkAgentX 错误: 调用失败（{type(exc).__name__}）"
    return _dumps(result)


class _LarkAgentXTool(BaseTool):
    fast_path = False  # 长尾工具：full 档经 base_tools 广播，fast 档由 find_tools 激活
    cacheable = False
    no_compress = True  # 返回 chat_id / msg_id 等模型必须原样回传的标识

    async def _run(self, fn, *args, **kwargs) -> str:
        from ethan.plugins.larkagentx import service

        try:
            service._require_enabled()
        except service.PluginError as exc:
            return f"LarkAgentX 错误: {exc.detail}"
        return await _call(fn, *args, **kwargs)


class LarkAgentxListAccountsTool(_LarkAgentXTool):
    name = "larkagentx_list_accounts"
    description = (
        "列出已配置的 LarkAgentX 飞书/Lark 账号及其运行状态（只读）。"
        "返回 id、name、region、state、backend 等，不包含凭证。"
        "调用其他 larkagentx_* 工具前应先调用本工具获取真实 account_id，不要假设为 default。"
    )
    parameters = {"type": "object", "properties": {}, "additionalProperties": False}

    async def run(self) -> str:
        from ethan.plugins.larkagentx import service

        return await self._run(service.list_accounts)


class LarkAgentxListChatsTool(_LarkAgentXTool):
    name = "larkagentx_list_chats"
    description = (
        "列出 LarkAgentX 账号本地已同步的会话（只读），含 chat_id、名称、类型、消息数、"
        "最近一条消息摘要。发送或读取消息前先用它定位 chat_id；account_id 应来自 "
        "larkagentx_list_accounts，不要假设为 default。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
            "limit": {
                "type": "integer",
                "description": "最多返回多少会话（1-200，默认 50）",
                "default": 50,
            },
        },
        "additionalProperties": False,
    }

    async def run(self, account_id: str = "default", limit: int = 50) -> str:
        from ethan.plugins.larkagentx import service

        try:
            limit = max(1, min(int(limit), 200))
        except (TypeError, ValueError):
            limit = 50
        return await self._run(service.list_chats, account_id, limit)


class LarkAgentxChatMessagesTool(_LarkAgentXTool):
    name = "larkagentx_chat_messages"
    description = (
        "读取 LarkAgentX 账号某个会话或话题的本地消息（只读），按时间正序返回。"
        "话题/锚点消息可传 anchor；不传则读主会话。account_id 应来自 "
        "larkagentx_list_accounts，不要假设为 default。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "chat_id": {"type": "string", "description": "会话 id（来自 larkagentx_list_chats）"},
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
            "anchor": {
                "type": "string",
                "description": "话题锚点/根消息 id（可选）；传空字符串读主会话",
            },
            "limit": {
                "type": "integer",
                "description": "最多返回多少条消息（1-200，默认 50）",
                "default": 50,
            },
        },
        "required": ["chat_id"],
        "additionalProperties": False,
    }

    async def run(
        self,
        chat_id: str,
        account_id: str = "default",
        anchor: str = "",
        limit: int = 50,
    ) -> str:
        from ethan.plugins.larkagentx import service

        return await self._run(
            service.list_chat_messages,
            account_id,
            chat_id,
            anchor=anchor or None,
            limit=limit,
        )


class LarkAgentxSendMessageTool(_LarkAgentXTool):
    name = "larkagentx_send_message"
    description = (
        "以 LarkAgentX 登录账号本人的身份向指定会话发送一条消息。"
        "这是真实的对外发送操作，发送前需用户授权。返回 msg_id。"
        "account_id 应来自 larkagentx_list_accounts，不要假设为 default。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "chat_id": {"type": "string", "description": "目标会话 id（来自 larkagentx_list_chats）"},
            "text": {"type": "string", "description": "消息正文（纯文本/markdown）"},
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
            "root_id": {
                "type": "string",
                "description": "可选：回复到某个话题的根消息 id",
            },
        },
        "required": ["chat_id", "text"],
        "additionalProperties": False,
    }
    side_effect = True

    def consent_check(self, **kwargs) -> str | None:
        account_id = kwargs.get("account_id") or "default"
        chat_id = kwargs.get("chat_id", "")
        return f"通过 LarkAgentX 账号 {account_id} 向会话 {chat_id} 发送消息"

    def consent_scope(self, **kwargs) -> str:
        # 授权按「账号 + 会话」粒度记忆：给某个会话发过免问，换会话/账号仍需确认
        account_id = kwargs.get("account_id") or "default"
        chat_id = kwargs.get("chat_id", "")
        return f"{self.name}:{account_id}:{chat_id}"

    async def run(
        self,
        chat_id: str,
        text: str,
        account_id: str = "default",
        root_id: str = "",
    ) -> str:
        from ethan.plugins.larkagentx import service

        return await self._run(
            service.send_message, account_id, chat_id, text, root_id or None
        )


class LarkAgentxMemoryTool(_LarkAgentXTool):
    name = "larkagentx_memory"
    description = (
        "管理 LarkAgentX 账号的长期记忆（list / add / update / delete）。"
        "action=list 查看，add 需要 text，update/delete 需要 index（1-based，来自 list）。"
        "account_id 应来自 larkagentx_list_accounts，不要假设为 default。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "add", "update", "delete"],
                "description": "要执行的动作",
            },
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
            "text": {"type": "string", "description": "记忆内容（add/update 必填）"},
            "index": {
                "type": "integer",
                "description": "记忆条目序号（1-based，update/delete 必填）",
            },
        },
        "required": ["action"],
        "additionalProperties": False,
    }
    side_effect = True

    def consent_check(self, **kwargs) -> str | None:
        action = kwargs.get("action", "")
        if action == "list":
            return None
        account_id = kwargs.get("account_id") or "default"
        return f"修改 LarkAgentX 账号 {account_id} 的长期记忆（{action}）"

    async def run(
        self,
        action: str,
        account_id: str = "default",
        text: str = "",
        index: int = 0,
    ) -> str:
        from ethan.plugins.larkagentx import service

        if action == "list":
            return await self._run(service.get_memory, account_id)
        if action == "add":
            if not text.strip():
                return "LarkAgentX 错误: add 需要非空 text"
            return await self._run(service.memory_add, account_id, text)
        if action in ("update", "delete"):
            if not index:
                return f"LarkAgentX 错误: {action} 需要 index"
            if action == "update":
                if not text.strip():
                    return "LarkAgentX 错误: update 需要非空 text"
                return await self._run(service.memory_update, account_id, index, text)
            return await self._run(service.memory_delete, account_id, index)
        return "LarkAgentX 错误: action 只能是 list/add/update/delete"


class LarkAgentxGetSettingsTool(_LarkAgentXTool):
    name = "larkagentx_get_settings"
    description = (
        "查看 LarkAgentX 插件配置、某账号当前生效设置、该账号 account.json 里的手动覆盖"
        "以及最近一次同步错误（只读）。不返回 token、端口、pid 或凭证。"
        "用于确认手动改 account.json 是否已生效，或排查回复/触发行为为何与预期不同。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
        },
        "additionalProperties": False,
    }

    async def run(self, account_id: str = "default") -> str:
        from ethan.plugins.larkagentx import service

        return await self._run(service.get_settings, account_id)


class LarkAgentxUpdateSettingsTool(_LarkAgentXTool):
    name = "larkagentx_update_settings"
    description = (
        "更新 LarkAgentX 某账号的账号级设置（写入手动覆盖并立即热生效，不改插件基线）。"
        "updates 是对象，键为上游 settings 字段：mark_read、reply_in_topic、reply_mode、"
        "reply_signature、ack_reaction、deny_reply、context_scope、memory_enabled、"
        "memory_review_at、system_prompt、agent_model、workdir、agent_timeout 或 triggers"
        "（triggers 支持 prefix、chat_types、include_chats、exclude_chats、include_senders、"
        "exclude_senders、keywords、group_at_only、dm_enabled、self_chat_enabled，逐键合并）。"
        "某字段传 null 表示撤销该字段的手动覆盖、回退到插件基线。不改 remark/autostart；"
        "这是配置修改操作，需用户授权。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "updates": {
                "type": "object",
                "description": "要覆盖的 settings 字段（键值对象；字段值为 null 表示撤销该覆盖）",
            },
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
        },
        "required": ["updates"],
        "additionalProperties": False,
    }
    side_effect = True

    def consent_check(self, **kwargs) -> str | None:
        account_id = kwargs.get("account_id") or "default"
        updates = kwargs.get("updates")
        keys = ", ".join(sorted(updates)) if isinstance(updates, dict) else ""
        return f"修改 LarkAgentX 账号 {account_id} 的设置（{keys or 'settings'}）"

    def consent_scope(self, **kwargs) -> str:
        account_id = kwargs.get("account_id") or "default"
        updates = kwargs.get("updates") if isinstance(kwargs.get("updates"), dict) else {}
        canonical = json.dumps(updates, ensure_ascii=False, sort_keys=True, default=str)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        return f"{self.name}:{account_id}:{digest}"

    async def run(
        self,
        updates: dict[str, Any],
        account_id: str = "default",
    ) -> str:
        from ethan.plugins.larkagentx import service

        if isinstance(updates, str):
            try:
                updates = json.loads(updates)
            except ValueError:
                return "LarkAgentX 错误: updates 必须是 JSON 对象"
        if not isinstance(updates, dict):
            return "LarkAgentX 错误: updates 必须是对象"
        return await self._run(service.update_settings, account_id, updates)


class LarkAgentxSetChatTriggerTool(_LarkAgentXTool):
    name = "larkagentx_set_chat_trigger"
    description = (
        "按会话开启或关闭 LarkAgentX 的自动回复触发（等价于 larkagentx_update_settings 更新 "
        "triggers 的 include_chats/exclude_chats，保留其他设置）。"
        "chat_id 必须是本地数字会话 id（来自 larkagentx_list_chats）。"
        "这是配置修改操作，需用户授权。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "chat_id": {"type": "string", "description": "会话 id（来自 larkagentx_list_chats）"},
            "enabled": {
                "type": "boolean",
                "description": "true=允许该会话触发自动回复，false=加入排除列表",
            },
            "account_id": {
                "type": "string",
                "description": "LarkAgentX 账号 id（先用 larkagentx_list_accounts 获取），不要假设为 default",
                "default": "default",
            },
        },
        "required": ["chat_id", "enabled"],
        "additionalProperties": False,
    }
    side_effect = True

    def consent_check(self, **kwargs) -> str | None:
        account_id = kwargs.get("account_id") or "default"
        chat_id = kwargs.get("chat_id", "")
        action = "开启" if kwargs.get("enabled") else "关闭"
        return f"{action} LarkAgentX 账号 {account_id} 会话 {chat_id} 的自动回复触发"

    def consent_scope(self, **kwargs) -> str:
        account_id = kwargs.get("account_id") or "default"
        chat_id = kwargs.get("chat_id", "")
        return f"{self.name}:{account_id}:{chat_id}"

    async def run(
        self,
        chat_id: str,
        enabled: bool,
        account_id: str = "default",
    ) -> str:
        from ethan.plugins.larkagentx import service

        return await self._run(service.set_chat_trigger, chat_id, enabled, account_id)


LARKAGENTX_TOOLS = (
    LarkAgentxListAccountsTool,
    LarkAgentxListChatsTool,
    LarkAgentxChatMessagesTool,
    LarkAgentxSendMessageTool,
    LarkAgentxMemoryTool,
    LarkAgentxGetSettingsTool,
    LarkAgentxUpdateSettingsTool,
    LarkAgentxSetChatTriggerTool,
)
