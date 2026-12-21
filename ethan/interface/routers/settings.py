"""settings 路由：agent/system/provider/channel 配置 + onboarding + upload + prompt preview。"""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from ethan.core.config import get_config, reload_config, save_config, update_config
from ethan.core.provider_presets import PROVIDER_PRESETS

from .deps import create_agent, verify_token

router = APIRouter()

# 允许的 provider 协议类型（与 ProviderConfig.type 校验保持一致）
ALLOWED_PROVIDER_TYPES = {"anthropic", "openai_compat"}


# ── Onboarding ────────────────────────────────────────────────────


class OnboardingCompleteRequest(BaseModel):
    agent_name: str
    user_info: str


@router.get("/onboarding/status")
async def onboarding_status(user_id: str = Depends(verify_token)):
    from ethan.core.services.onboarding import ONBOARDING_MESSAGE, is_first_time
    first_time = is_first_time(user_id)
    return {"first_time": first_time, "message": ONBOARDING_MESSAGE if first_time else ""}


@router.post("/onboarding/complete")
async def onboarding_complete(req: OnboardingCompleteRequest, user_id: str = Depends(verify_token)):
    from ethan.core.paths import system_dir
    from ethan.core.services.onboarding import mark_onboarded

    agent_name = req.agent_name.strip() or "Ethan"
    user_info = req.user_info.strip()
    mark_onboarded(user_id)

    if agent_name != "Ethan":
        identity_path = system_dir() / "identity.md"
        if identity_path.exists():
            content = identity_path.read_text(encoding="utf-8")
            identity_path.write_text(content.replace("Ethan", agent_name), encoding="utf-8")

    if user_info:
        # 与 memory_write 工具同路径：结构化候选 → 准入进 memories 表
        from ethan.tools.builtin.memory_write import MemoryWriteTool
        await MemoryWriteTool(user_id=user_id).run(user_info, category="preference")

    return {"ok": True, "agent_name": agent_name}


# ── Upload ────────────────────────────────────────────────────────


@router.post("/upload", dependencies=[Depends(verify_token)])
async def upload_file(file: UploadFile = File(...), session_id: str | None = None):
    """聊天附件（非图片）上传，落到当前 profile 的 `uploads/` 目录。

    不再用 `tempfile`：系统临时目录不在任何清理策略里、重启/系统清理后路径失效，
    也落在 `file_jail` 允许范围之外。布局与归属逻辑见 `ethan/core/uploads.py`：

    - 带 `session_id` → `uploads/<session_id>/`；
    - 不带（新会话第一句，前端此时还没有 id）→ `uploads/_pending/`，
      消息落库时由 `adopt_uploads()` 搬进会话目录。

    返回 `{path, filename, size, rel_path}`，`rel_path` 供前端拼
    `/api/assets/uploads/<rel_path>` 访问。
    """
    from ethan.core.uploads import MAX_UPLOAD_BYTES, store_upload

    # 分块读，超限即停（避免把超大文件整个读进内存再判）
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"文件过大（上限 {MAX_UPLOAD_BYTES // 1024 // 1024}MB）",
            )
        chunks.append(chunk)
    meta = store_upload(b"".join(chunks), file.filename or "upload", session_id=session_id or None)
    return {
        "path": meta["path"],
        "filename": meta["name"],
        "size": meta["size"],
        "rel_path": meta["rel_path"],
    }


# ── Agent settings ────────────────────────────────────────────────


class AgentSettingsPatch(BaseModel):
    workspace: str | None = None
    agent_name: str | None = None
    language: str | None = None
    default_model: str | None = None
    lite_model: str | None = None
    heartbeat_enabled: bool | None = None
    heartbeat_interval_minutes: int | None = None
    heartbeat_model: str | None = None
    schedule_model: str | None = None
    model_sync: bool | None = None
    proxy: str | None = None
    max_tokens: int | None = None
    max_tool_iterations: int | None = None


@router.get("/settings/agent", dependencies=[Depends(verify_token)])
async def get_agent_settings():
    config = get_config()
    return {
        "workspace": config.defaults.workspace,
        "agent_name": config.defaults.agent_name,
        "language": config.defaults.language,
        "default_model": config.defaults.model,
        "lite_model": config.defaults.lite_model,
        "heartbeat_enabled": config.defaults.heartbeat.enabled,
        "heartbeat_interval_minutes": config.defaults.heartbeat.interval_minutes,
        "heartbeat_model": config.defaults.heartbeat.model,
        "schedule_model": config.defaults.schedule_model,
        "model_sync": config.defaults.model_sync,
        "proxy": config.network.proxy or "",
        "max_tokens": config.defaults.max_tokens,
        "max_tool_iterations": config.defaults.max_tool_iterations,
    }


@router.patch("/settings/agent", dependencies=[Depends(verify_token)])
async def update_agent_settings(req: AgentSettingsPatch):
    config = get_config()
    if req.agent_name is not None:
        config.defaults.agent_name = req.agent_name
    if req.language is not None:
        config.defaults.language = req.language
    if req.default_model is not None:
        config.defaults.model = req.default_model
    if req.lite_model is not None:
        config.defaults.lite_model = req.lite_model or ""
    if req.workspace is not None:
        config.defaults.workspace = req.workspace
    if req.heartbeat_enabled is not None:
        config.defaults.heartbeat.enabled = req.heartbeat_enabled
    if req.heartbeat_interval_minutes is not None:
        config.defaults.heartbeat.interval_minutes = req.heartbeat_interval_minutes
    if req.heartbeat_model is not None:
        config.defaults.heartbeat.model = req.heartbeat_model
    if req.schedule_model is not None:
        config.defaults.schedule_model = req.schedule_model
    if req.model_sync is not None:
        config.defaults.model_sync = req.model_sync
        if req.model_sync:
            # 打开「跟随默认模型」→ 清空独立值（留空即跟随 defaults.model）。
            # 关闭时不回填，字段留空仍等于跟随，非空则用自身值。
            config.defaults.schedule_model = ""
            config.defaults.heartbeat.model = ""
    if req.proxy is not None:
        config.network.proxy = req.proxy or None
    if req.max_tokens is not None:
        config.defaults.max_tokens = req.max_tokens
    if req.max_tool_iterations is not None:
        config.defaults.max_tool_iterations = req.max_tool_iterations
    save_config(config)
    reload_config()
    return {"ok": True}


# ── Fast 路由规则（关键字 → 工具/技能） ────────────────────────────


class FastRulePatch(BaseModel):
    name: str = ""
    keywords: list[str] = []
    tools: list[str] = []
    skills: list[str] = []


class FastRulesPatch(BaseModel):
    fast_base_tools: list[str] | None = None
    fast_rules: list[FastRulePatch] | None = None


@router.get("/fast-rules", dependencies=[Depends(verify_token)])
async def get_fast_rules():
    routing = get_config().defaults.routing
    return {
        "fast_base_tools": routing.fast_base_tools,
        "fast_rules": [
            {"name": r.name, "keywords": r.keywords, "tools": r.tools, "skills": r.skills}
            for r in routing.fast_rules
        ],
    }


@router.get("/fast-rules/options", dependencies=[Depends(verify_token)])
async def get_fast_rules_options(model: str | None = None):
    """供前端多选框用：所有可挂载的工具 + 所有已安装技能。"""
    agent = create_agent(model)
    tools = sorted(agent._registry.all(), key=lambda t: t.name)
    skills = sorted(agent._skills.all(), key=lambda s: s.name) if agent._skills else []
    return {
        "tools": [{"name": t.name, "description": t.description} for t in tools],
        "skills": [{"name": s.name, "description": s.description} for s in skills],
    }


@router.patch("/fast-rules", dependencies=[Depends(verify_token)])
async def update_fast_rules(req: FastRulesPatch):
    from ethan.core.config import FastRule
    config = get_config()
    if req.fast_base_tools is not None:
        config.defaults.routing.fast_base_tools = req.fast_base_tools
    if req.fast_rules is not None:
        config.defaults.routing.fast_rules = [
            FastRule(name=r.name, keywords=r.keywords, tools=r.tools, skills=r.skills)
            for r in req.fast_rules
        ]
    save_config(config)
    reload_config()
    return {"ok": True}


# ── System prompt settings ────────────────────────────────────────


class SystemSettingsPatch(BaseModel):
    identity: str | None = None
    soul: str | None = None
    agent: str | None = None
    tools: str | None = None
    heartbeat: str | None = None
    naming: str | None = None


@router.get("/settings/system", dependencies=[Depends(verify_token)])
async def get_system_settings():
    from ethan.core.paths import system_dir
    d = system_dir()
    files = {k: d / f"{k}.md" for k in ("identity", "soul", "agent", "tools", "heartbeat", "naming")}
    return {k: (p.read_text(encoding="utf-8") if p.exists() else "") for k, p in files.items()}


@router.patch("/settings/system", dependencies=[Depends(verify_token)])
async def update_system_settings(req: SystemSettingsPatch):
    from ethan.core.paths import system_dir
    d = system_dir()
    d.mkdir(parents=True, exist_ok=True)
    mapping = {
        "identity": req.identity,
        "soul": req.soul,
        "agent": req.agent,
        "tools": req.tools,
        "heartbeat": req.heartbeat,
        "naming": req.naming,
    }
    for name, val in mapping.items():
        if val is None:
            continue
        if not val.strip():
            continue  # 空串视为不修改,避免误清空
        (d / f"{name}.md").write_text(val, encoding="utf-8")
    # 命名规则改了要清缓存，否则标题生成仍用旧规则
    if req.naming is not None:
        from ethan.memory.session import reload_naming_rules
        reload_naming_rules()
    if req.soul is not None or req.identity is not None:
        from ethan.kernel.briefing import clear_briefing_cache
        clear_briefing_cache()
    return {"ok": True}


# ── User profile (我的画像) ────────────────────────────────────────


class UserProfilePatch(BaseModel):
    content: str  # 完整 user_profile.md 文本


@router.get("/settings/profile")
async def get_user_profile(user_id: str = Depends(verify_token)):
    """读取当前用户的画像：user_profile.md 正文 + 头像/显示名。

    avatar_url 是相对 URL（`assets/images/_profile/img_avatar.png`），走
    /api/assets/images/{session_id}/{filename} 静态路由（header/cookie/?token=
    三通道鉴权），前端用 assetUrl() 拼成绝对地址。
    """
    from ethan.core.assets import avatar_url
    from ethan.core.paths import user_profile_path
    from ethan.core.services.profile import ensure_profile, get_display_name
    content = ensure_profile(user_profile_path())
    return {"content": content, "display_name": get_display_name(content), "avatar_url": avatar_url()}


@router.patch("/settings/profile")
async def update_user_profile(req: UserProfilePatch, user_id: str = Depends(verify_token)):
    """整篇覆盖写回当前用户的 user_profile.md。"""
    from ethan.core.paths import user_profile_path
    from ethan.kernel.briefing import clear_briefing_cache

    p = user_profile_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(req.content, encoding="utf-8")
    clear_briefing_cache()
    return {"ok": True}


# ── 头像 / 显示名（对话气泡用） ────────────────────────────────────
#
# 单独一组的理由：气泡头像要在渲染每条消息时都能拿到，前端不能每次都把整篇
# 画像文档读下来解析；而且这两项改了要立刻反映到气泡上，与「画像文档编辑」
# 的保存时机不同。所以给一个窄接口，只读写这两个字段。


class UserAvatarPatch(BaseModel):
    avatar_url: str | None = None  # 相对 URL；空串或 None = 清除


class UserNamePatch(BaseModel):
    display_name: str


@router.put("/user/avatar")
async def upload_user_avatar(file: UploadFile = File(...), user_id: str = Depends(verify_token)):
    """上传/替换当前用户的头像，返回新的相对 URL。"""
    from ethan.core.assets import save_avatar

    data = await file.read()
    try:
        url = save_avatar(data, file.content_type or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "avatar_url": url}


@router.patch("/user/avatar")
async def patch_user_avatar(req: UserAvatarPatch, user_id: str = Depends(verify_token)):
    """删除当前用户的头像（唯一支持的修改是清除）。"""
    if req.avatar_url:
        # 只支持清空：改头像必须走 PUT 上传，避免前端把任意 URL 写进来当头像。
        raise HTTPException(status_code=400, detail="only clearing is supported; upload a file instead")
    from ethan.core.assets import delete_avatar

    delete_avatar()
    return {"ok": True, "avatar_url": ""}


@router.patch("/user/name")
async def patch_user_name(req: UserNamePatch, user_id: str = Depends(verify_token)):
    """设置/清空当前用户的显示名（写进画像的「基础特征」章节）。"""
    from ethan.core.paths import user_profile_path
    from ethan.core.services.profile import ensure_profile, set_display_name

    name = req.display_name.strip()
    # 气泡里名字只是辅助信息，过长会挤坏布局；用一个宽松但有界的上限兜住。
    if len(name) > 64:
        raise HTTPException(status_code=400, detail="display_name too long (max 64)")

    p = user_profile_path()
    content = ensure_profile(p)
    p.write_text(set_display_name(content, name), encoding="utf-8")
    from ethan.kernel.briefing import clear_briefing_cache

    clear_briefing_cache()
    return {"ok": True, "display_name": name}


@router.get("/user/identity")
async def get_user_identity(user_id: str = Depends(verify_token)):
    """气泡与设置页共用的身份信息（头像 + 显示名）。

    单独一个 GET 而不是复用 /settings/profile：聊天页每次挂载都要读，画像文档
    可能很大，没有必要整篇传输。default profile 没有 config 条目，显示名回落到
    画像里的设置值（两者都空时前端用占位头像兜底）。
    """
    from ethan.core.assets import avatar_url
    from ethan.core.paths import user_profile_path
    from ethan.core.services.profile import ensure_profile, get_display_name
    from ethan.core.users import get_user_store

    content = ensure_profile(user_profile_path())
    display_name = get_display_name(content)
    if not display_name and user_id:
        # 命名 profile 在 config.yaml 里有 name，作为画像未设置时的回落；
        # default profile（user_id=""）没有 config 条目，只能靠画像。
        user = get_user_store().get_user(user_id)
        display_name = (user.name if user else "") or ""
    return {"user_id": user_id, "display_name": display_name, "avatar_url": avatar_url()}


# ── Provider settings ─────────────────────────────────────────────


@router.get("/settings/providers/presets", dependencies=[Depends(verify_token)])
async def get_provider_presets():
    """列出内置 provider 预设，供前端「从预设添加」使用。"""
    return {"presets": [
        {"key": k, **{kk: vv for kk, vv in v.items() if kk != "env_keys"}}
        for k, v in PROVIDER_PRESETS.items()
    ]}


@router.get("/settings/providers", dependencies=[Depends(verify_token)])
async def get_provider_settings():
    config = get_config()
    return {
        k: {
            "api_key": v.api_key,
            "base_url": v.base_url,
            "type": v.type,
            "disable_prompt_cache": v.disable_prompt_cache,
        }
        for k, v in config.providers.items()
    }


@router.patch("/settings/providers", dependencies=[Depends(verify_token)])
async def update_provider_settings(req: dict[str, dict]):
    from ethan.core.config import ProviderConfig
    config = get_config()
    for k, v in req.items():
        if k not in config.providers:
            if "/" in k:
                raise HTTPException(400, "Provider 名称不能包含 '/'（会与 provider/model 格式冲突）")
            config.providers[k] = ProviderConfig()
        if "api_key" in v and v["api_key"] is not None:
            config.providers[k].api_key = v["api_key"]
        if "base_url" in v:
            config.providers[k].base_url = v["base_url"] or None
        if "type" in v and v["type"] is not None:
            if v["type"] not in ALLOWED_PROVIDER_TYPES:
                raise HTTPException(400, f"不支持的 provider type: {v['type']}（仅支持 anthropic / openai_compat）")
            config.providers[k].type = v["type"]
        if "disable_prompt_cache" in v and v["disable_prompt_cache"] is not None:
            config.providers[k].disable_prompt_cache = bool(v["disable_prompt_cache"])
    save_config(config)
    reload_config()
    return {"ok": True}



class RenameProviderRequest(BaseModel):
    new_key: str


@router.post("/settings/providers/{key}/rename", dependencies=[Depends(verify_token)])
async def rename_provider(key: str, req: RenameProviderRequest):
    config = get_config()
    new_key = req.new_key.strip()
    if not new_key:
        raise HTTPException(400, "Provider 名称不能为空")
    if "/" in new_key:
        raise HTTPException(400, "Provider 名称不能包含 '/'（会与 provider/model 格式冲突）")
    if key not in config.providers:
        raise HTTPException(404, f"Provider '{key}' 不存在")
    if new_key in config.providers:
        raise HTTPException(400, f"Provider '{new_key}' 已存在")

    config.providers[new_key] = config.providers.pop(key)
    for m in config.models:
        if m.provider == key:
            m.provider = new_key
        # 同步 fallback_providers 引用（"oldkey" 或 "oldkey/model"两种写法）
        m.fallback_providers = [
            new_key + fb[len(key):] if fb == key or fb.startswith(key + "/") else fb
            for fb in (m.fallback_providers or [])
        ]

    # 同步 defaults / heartbeat 里的 "provider/model" 引用（如 model set-default 写入的格式）
    defaults = config.defaults
    for field in ("model", "lite_model", "fallback_model", "schedule_model"):
        val = getattr(defaults, field, "") or ""
        if val.startswith(key + "/"):
            setattr(defaults, field, new_key + val[len(key):])
    hb_model = defaults.heartbeat.model or ""
    if hb_model.startswith(key + "/"):
        defaults.heartbeat.model = new_key + hb_model[len(key):]

    save_config(config)
    reload_config()
    return {"ok": True}

@router.delete("/settings/providers/{key}", dependencies=[Depends(verify_token)])
async def delete_provider(key: str):
    """删除单个 provider 配置。同时清理引用该 provider 的模型条目。"""
    config = get_config()
    if key not in config.providers:
        raise HTTPException(404, f"Provider '{key}' 不存在")
    del config.providers[key]
    # 移除引用了该 provider 的模型条目
    config.models = [m for m in config.models if m.provider != key]
    save_config(config)
    reload_config()
    return {"ok": True}


# ── Channels ──────────────────────────────────────────────────────


class ChannelPatchRequest(BaseModel):
    channel_id: str
    config: dict


_TRUE_BOOL_STRINGS = {"true", "1", "yes", "on"}
_FALSE_BOOL_STRINGS = {"false", "0", "no", "off", ""}


def _parse_bool(value, *, default: bool = False) -> bool:
    """解析前端传来的布尔值：兼容 bool、数字与常见字符串写法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_BOOL_STRINGS:
            return True
        if normalized in _FALSE_BOOL_STRINGS:
            return False
    return default


@router.get("/channels", dependencies=[Depends(verify_token)])
async def get_channels():
    config = get_config()
    from ethan.interface.channels.wechat.ilink import load_credentials as _load_wechat_creds
    wechat_creds = _load_wechat_creds()
    lark_configured = bool(config.lark.app_id and config.lark.app_secret)
    return {
        "channels": [
            {
                "id": "lark",
                "name": "飞书 (Feishu/Lark)",
                "enabled": lark_configured and config.lark.enabled is not False,
                "config": {"app_id": config.lark.app_id, "app_secret": config.lark.app_secret},
            },
            {
                "id": "wechat",
                "name": "微信 (WeChat iLink)",
                "enabled": bool(config.wechat.enabled and wechat_creds),
                "config": {
                    "enabled": config.wechat.enabled,
                    "logged_in": bool(wechat_creds),
                    "bot_id": wechat_creds.ilink_bot_id if wechat_creds else "",
                },
            },
        ]
    }


@router.patch("/channels", dependencies=[Depends(verify_token)])
async def patch_channel(req: ChannelPatchRequest):
    config = get_config()
    if req.channel_id == "lark":
        if "app_id" in req.config:
            config.lark.app_id = req.config["app_id"]
        if "app_secret" in req.config:
            config.lark.app_secret = req.config["app_secret"]
        if config.lark.app_id and config.lark.app_secret:
            # 在渠道页保存凭证即视为启用飞书渠道
            config.lark.enabled = True
        save_config(config)
        reload_config()
        # 后台触发依赖安装（lark-oapi + lark-cli + app sync），不阻塞 API 响应。
        # 状态通过 GET /api/channels/lark/deps-status 轮询。
        app_id = config.lark.app_id or ""
        app_secret = config.lark.app_secret or ""
        if app_id and app_secret:
            import asyncio

            from ethan.interface.channels.lark.deps import ensure_lark_deps
            asyncio.create_task(
                asyncio.to_thread(
                    ensure_lark_deps,
                    app_id, app_secret,
                    interactive=False,
                    triggered_by="web",
                )
            )
        return {"ok": True, "deps_installing": bool(app_id and app_secret)}
    if req.channel_id == "wechat":
        if "enabled" in req.config:
            config.wechat.enabled = _parse_bool(
                req.config["enabled"], default=config.wechat.enabled
            )
        save_config(config)
        reload_config()
        return {"ok": True}
    raise HTTPException(400, f"Unknown channel: {req.channel_id}")


@router.get("/channels/lark/deps-status", dependencies=[Depends(verify_token)])
async def get_lark_deps_status():
    """查询飞书依赖就绪状态（lark-oapi / lark-cli / app sync）。

    前端在 PATCH /api/channels 后轮询此端点，直到 installing=False。
    """
    from ethan.interface.channels.lark.deps import get_lark_deps_status as _status
    return _status().to_dict()


@router.post("/channels/lark/install-deps", dependencies=[Depends(verify_token)])
async def install_lark_deps():
    """手动触发飞书依赖安装（用于「重试安装」按钮或初始化时强制触发）。"""
    import asyncio

    from ethan.core.config import get_config as _cfg
    from ethan.interface.channels.lark.deps import ensure_lark_deps
    cfg = _cfg()
    app_id = cfg.lark.app_id or ""
    app_secret = cfg.lark.app_secret or ""
    asyncio.create_task(
        asyncio.to_thread(
            ensure_lark_deps,
            app_id, app_secret,
            interactive=False,
            triggered_by="web",
        )
    )
    return {"ok": True, "deps_installing": True}


# ── System prompt preview ─────────────────────────────────────────


@router.get("/system-prompt-preview", dependencies=[Depends(verify_token)])
async def system_prompt_preview(model: str | None = None):
    import json

    from ethan.providers.base import Message

    agent = create_agent(model)
    # 用一条不含技能触发词的中性消息：预览应反映「典型一轮」的 system prompt。
    # 曾用 "(preview)"，它意外命中技能匹配，多注入一块 <relevant_skills>（约 3.2K 字符），
    # 导致预览比真实对话还长。
    dummy_messages = [Message(role="user", content="hello")]
    system = agent._build_system(dummy_messages, fast=False)
    # 中文为主，按 3 字符/token 估算比 //2 更接近真实；system 与 tools 用同一口径。
    approx_tokens = len(system) // 3
    tools = agent._registry.all()
    tool_count = len(tools)
    # 旧实现写死 tool_count * 70，把 67 个工具估成 ~4.7K tokens，而真实 schema
    # 序列化后是 55K+ 字符（~18K tokens）——低估 4 倍。改为按真实 schema 长度算。
    schema_chars = len(json.dumps(
        [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in tools],
        ensure_ascii=False,
    ))
    approx_tools_tokens = schema_chars // 3

    # 上面是「注册表全量」口径（工具列表展示用）。真实对话只广播当前路由档的工具，
    # 两者差很多（实测 full 档 41 个 vs 全量 67 个）。单独算一份，避免 Total 被误读成
    # 真实每轮开销。_select_route 返回的 tools 可能是名字或对象，统一取对象。
    _route, _sys, _names, _iters = agent._select_route(dummy_messages)
    broadcast_tools = []
    for _n in _names:
        _t = agent._registry.get(_n) if isinstance(_n, str) else _n
        if _t is not None:
            broadcast_tools.append(_t)
    broadcast_chars = len(json.dumps(
        [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in broadcast_tools],
        ensure_ascii=False,
    ))
    return {
        "system_prompt": system,
        "tools": [{"name": t.name, "description": t.description, "parameters": t.parameters, "fast_path": t.fast_path} for t in tools],
        "approx_tokens": approx_tokens,
        "approx_tools_tokens": approx_tools_tokens,
        "approx_tools_chars": schema_chars,
        "tool_count": tool_count,
        "approx_total_tokens": approx_tokens + approx_tools_tokens,
        "chars": len(system),
        # 真实广播档口径
        "broadcast_tool_count": len(broadcast_tools),
        "approx_broadcast_tools_tokens": broadcast_chars // 3,
        "approx_broadcast_total_tokens": approx_tokens + broadcast_chars // 3,
    }


# ── Tool tiers (路由档位 → 实时工具集) ─────────────────────────────


@router.get("/tool-tiers", dependencies=[Depends(verify_token)])
async def tool_tiers(model: str | None = None):
    """实时计算两档路由各自广播给模型的工具集。

    与 agent._select_route 的取值规则保持一致：
      - fast 档：基础系统工具(fast_base_tools) + 命中规则声明的额外工具；其余靠 find_tools 激活
      - full 档：base_tools 初始广播集 + 长尾工具同样靠 find_tools 激活（非全量直接可见）
    所以前端不写死任何清单，每次按当前注册表 + 配置实时算。

    Full tier 的 tools 字段返回全部注册工具（供表格展示），每条用 in_full_base
    标记是否在初始广播集里；前端据此对长尾工具显示「需激活」而非 ✓。
    """
    agent = create_agent(model)
    tools = sorted(agent._registry.all(), key=lambda t: t.name)
    routing = get_config().defaults.routing
    base_names = set(routing.fast_base_tools)
    full_base_names = set(routing.base_tools) if routing.base_tools else {t.name for t in tools}
    rule_tool_names = {n for r in routing.fast_rules for n in r.tools}

    def info(t, in_full_base: bool) -> dict:
        return {
            "name": t.name,
            "description": t.description,
            "fast_path": t.name in base_names,
            "in_full_base": in_full_base,
            "side_effect": bool(getattr(t, "side_effect", False)),
            "no_compress": bool(getattr(t, "no_compress", False)),
        }

    fast_tools = [info(t, True) for t in tools if t.name in base_names]
    fast_rule_tools = [info(t, t.name in full_base_names) for t in tools if t.name in rule_tool_names and t.name not in base_names]
    full_tools = [info(t, t.name in full_base_names) for t in tools]
    longtail_count = sum(1 for t in tools if t.name not in full_base_names)

    return {
        "tiers": [
            {
                "key": "fast",
                "label": "Fast 档",
                "desc": (
                    "命中「快捷路由」规则关键字时进入。固定挂载下列基础系统工具，"
                    "并按命中的规则额外挂载工具/技能；其余长尾能力需模型调 find_tools 激活。"
                ),
                "tools": fast_tools,
            },
            {
                "key": "full",
                "label": "Full 档",
                "desc": (
                    "未命中 fast 规则时进入。✓ 为初始广播工具，其余长尾工具同样需模型调 find_tools 激活。"
                ),
                "tools": full_tools,
            },
        ],
        "fast_count": len(fast_tools),
        "fast_rule_tool_count": len(fast_rule_tools),
        "full_count": len(full_base_names),
        "longtail_count": longtail_count,
        "total_count": len(tools),
    }


# ── Knowledge backend validation ──────────────────────────────────


class KnowledgeValidateRequest(BaseModel):
    backend: str = "filesystem"
    obsidian_vault_path: str = ""
    obsidian_folder: str = "."
    external_base_url: str = ""
    external_api_key: str = ""
    notion_token: str = ""
    notion_root_page_id: str = ""


@router.post("/settings/knowledge/validate", dependencies=[Depends(verify_token)])
async def validate_knowledge_backend(req: KnowledgeValidateRequest):
    """验证知识库后端配置的连通性。"""
    from pathlib import Path as P

    from ethan.knowledge.base import (
        ExternalKnowledgeBase,
        FilesystemKnowledgeBase,
        NotionKnowledgeBase,
        ObsidianKnowledgeBase,
    )

    try:
        if req.backend == "obsidian":
            if not req.obsidian_vault_path:
                return {"ok": False, "message": "Obsidian vault 路径不能为空"}
            kb = ObsidianKnowledgeBase(
                vault_path=P(req.obsidian_vault_path),
                folder=req.obsidian_folder or ".",
            )
        elif req.backend == "external":
            if not req.external_base_url:
                return {"ok": False, "message": "外部知识库 API 地址不能为空"}
            kb = ExternalKnowledgeBase(
                base_url=req.external_base_url,
                api_key=req.external_api_key,
            )
        elif req.backend == "notion":
            if not req.notion_token:
                return {"ok": False, "message": "Notion token 不能为空"}
            if not req.notion_root_page_id:
                return {"ok": False, "message": "Notion root page ID 不能为空"}
            kb = NotionKnowledgeBase(
                token=req.notion_token,
                root_page_id=req.notion_root_page_id,
            )
        else:
            from ethan.core.paths import user_knowledge_dir
            kb = FilesystemKnowledgeBase(user_knowledge_dir())

        ok, message = kb.health_check()
        return {"ok": ok, "message": message}
    except Exception as e:
        return {"ok": False, "message": f"验证失败: {e}"}


# ── 多内核管理 ─────────────────────────────────────────────────────
#
# 设计要点：**默认不装任何外部内核依赖**。用户在设置页选中某个内核时才触发安装
# （见 ethan/kernel/deps.py 的模块 docstring）。所以这里的语义是：
#   GET  /kernels          → 列出所有内核及其可用性/安装状态（不发安装）
#   POST /kernels/install  → 「选中即安装」：确保依赖就绪，失败则返回原因
#   POST /kernels/select   → 设为默认内核（会先确保依赖就绪）


class KernelSelectRequest(BaseModel):
    kind: str
    # 依赖缺失时是否自动安装。默认 True——这就是「选了就触发安装」。
    # 显式传 False 可只做能力探测，不发安装。
    auto_install: bool = True


@router.get("/kernels", dependencies=[Depends(verify_token)])
async def list_kernels():
    """列出所有内核：可用性、能力声明、依赖安装状态。

    前端据此渲染内核选择器：不可用的显示「点击安装」，已安装的显示可切换。
    """
    from ethan.kernel.deps import all_deps_status, latest_status
    from ethan.kernel.runtime import get_kernel_registry

    registry = get_kernel_registry()
    deps_by_kind = {d["kind"]: d for d in all_deps_status()}

    items = []
    for item in registry.list_status():
        kind = item["kind"]
        dep = deps_by_kind.get(kind)
        item = dict(item)
        # 原生内核没有外部依赖；其余把安装命令和提示一并给前端
        item["install_command"] = dep["install_command"] if dep else ""
        item["install_hint"] = dep["hint"] if dep else ""
        items.append(item)

    import ethan.core.config as _cfg
    from ethan.kernel.briefing import normalize_inject_context

    current = _cfg.get_config().defaults.kernel
    latest = latest_status()
    return {
        "kernels": items,
        "default": current.default or "ethan",
        "task_rules": current.task_rules,
        "inject_context": normalize_inject_context(getattr(current, "inject_context", None)),
        "last_install": latest.to_dict() if latest else None,
    }


@router.post("/kernels/install", dependencies=[Depends(verify_token)])
async def install_kernel(req: KernelSelectRequest):
    """确保某个内核的依赖就绪，缺失则自动安装。

    这是「用户选了就触发安装，而不是手动敲命令」的实现点。
    安装是阻塞操作（npm install 可能几十秒），所以丢线程池，避免卡住事件循环
    ——与 list_skills 里 167 个 SKILL.md 同样的教训。
    """
    import asyncio

    from ethan.kernel.deps import ensure_installed
    from ethan.kernel.runtime import KernelKind

    try:
        kind = KernelKind.parse(req.kind)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not req.auto_install:
        from ethan.kernel.deps import detect

        ok, reason = detect(kind)
        return {"ok": ok, "kind": kind.value, "installed": ok, "reason": reason}

    status = await asyncio.to_thread(ensure_installed, kind)
    return {"ok": status.installed, **status.to_dict()}


@router.post("/kernels/select", dependencies=[Depends(verify_token)])
async def select_kernel(req: KernelSelectRequest):
    """设为默认内核。

    顺序很重要：**先确保依赖就绪，再写配置**。若先写配置再装依赖，装失败就会
    留下「配置指向一个不可用内核」的状态，导致后续所有对话降级 + 每次打警告。
    """
    import asyncio

    from ethan.kernel.deps import detect, ensure_installed
    from ethan.kernel.runtime import KernelKind

    try:
        kind = KernelKind.parse(req.kind)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if req.auto_install:
        status = await asyncio.to_thread(ensure_installed, kind)
        if not status.installed:
            # 关键：不写配置，保持用户原来的内核。明确告知原因。
            raise HTTPException(
                status_code=409,
                detail={
                    "message": f"{kind.value} 依赖未就绪，未切换（已保留原内核）",
                    "reason": status.last_error,
                    "install_command": status.install_command,
                    "hint": status.hint,
                },
            )
    else:
        ok, reason = detect(kind)
        if not ok:
            raise HTTPException(
                status_code=409,
                detail={"message": f"{kind.value} 不可用，未切换", "reason": reason},
            )

    # 用 update_config 而不是「get_config() 改字段 + save_config」：
    # 后者会把内存单例也改掉，导致 save_config 的「变更集」恒为空
    # （基线 == 待写对象），表现为「接口返回成功但没落盘」——实测踩到。
    # update_config 在锁内重新读盘、应用变更、写回，语义正确。
    target = "" if kind == KernelKind.ETHAN else kind.value

    def _apply(c):
        c.defaults.kernel.default = target

    update_config(_apply)
    return {"ok": True, "default": target or "ethan"}


class KernelTaskRulesRequest(BaseModel):
    task_rules: dict[str, str]


@router.post("/kernels/task-rules", dependencies=[Depends(verify_token)])
async def set_kernel_task_rules(req: KernelTaskRulesRequest):
    """设置「按任务类型选内核」的映射。空字符串 value 表示删除该规则。"""
    from ethan.kernel.runtime import KernelKind

    cleaned: dict[str, str] = {}
    for task, kind_raw in (req.task_rules or {}).items():
        if not kind_raw:
            continue
        try:
            kind = KernelKind.parse(kind_raw)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"任务 {task!r}: {e}")
        if kind != KernelKind.ETHAN:
            # 原生是默认值，不需要显式写规则
            cleaned[task] = kind.value

    cfg = get_config()
    cfg.defaults.kernel.task_rules = cleaned
    save_config(cfg)
    reload_config()
    return {"ok": True, "task_rules": cleaned}


class KernelContextModeRequest(BaseModel):
    inject_context: str


@router.post("/kernels/context-mode", dependencies=[Depends(verify_token)])
async def set_kernel_context_mode(req: KernelContextModeRequest):
    """设置外部内核注入 Ethan 上下文的粒度（off / rules_profile / full）。"""
    from ethan.kernel.briefing import VALID_INJECT_CONTEXTS, clear_briefing_cache

    val = (req.inject_context or "").strip().lower()
    if val not in VALID_INJECT_CONTEXTS:
        raise HTTPException(
            status_code=400,
            detail=f"无效的 inject_context: {req.inject_context!r}（合法值：{', '.join(VALID_INJECT_CONTEXTS)}）",
        )

    def _apply(c):
        c.defaults.kernel.inject_context = val

    update_config(_apply)
    clear_briefing_cache()
    return {"ok": True, "inject_context": val}
