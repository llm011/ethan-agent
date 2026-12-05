"""models 路由：model 列表 CRUD + provider 模型发现。

config.models 是用户显式配置的 model 列表（id + provider + description + alias）。
provider 发现：调 provider 的 /models 接口（OpenAI 兼容）拉候选，用户勾选后写入 config。
"""
from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ethan.core.config import get_config, reload_config, save_config

from .deps import verify_token

router = APIRouter()


class ModelEntry(BaseModel):
    id: str
    provider: str
    description: str = ""
    alias: list[str] = []
    # 是否支持图片输入。None = 未声明（由 provider 按名字判断，默认照发图片）。
    # 刻意不用 True 作默认：True 是「已声明支持」的权威值，会和「没填」混淆，
    # 使纯文本模型被当成多模态（与 vision=False 漏填的 bug 同族，方向相反）。
    vision: bool | None = None
    # None=更新时保留 entry 现有值、新增时取默认空；显式传列表则覆盖
    fallback_providers: list[str] | None = None


@router.get("/models", dependencies=[Depends(verify_token)])
async def list_models():
    config = get_config()
    return {"models": [m.model_dump() for m in config.models]}


@router.post("/models", dependencies=[Depends(verify_token)])
async def add_model(req: ModelEntry):
    config = get_config()
    # 去重：同 id 同 provider 不重复加
    for m in config.models:
        if m.id == req.id and m.provider == req.provider:
            return {"ok": False, "error": "model already exists"}
    config.models.append(_to_config_model(req))
    save_config(config)
    reload_config()
    return {"ok": True}


class BatchAddRequest(BaseModel):
    models: list[ModelEntry]


@router.post("/models/batch", dependencies=[Depends(verify_token)])
async def add_models_batch(req: BatchAddRequest):
    """批量添加模型：逐条去重（同 id 同 provider 跳过），一次性写盘。"""
    if not req.models:
        return {"ok": False, "error": "models is empty"}
    config = get_config()
    existing = {(m.id, m.provider) for m in config.models}
    added = 0
    skipped: list[dict] = []
    for entry in req.models:
        if (entry.id, entry.provider) in existing:
            skipped.append({"id": entry.id, "provider": entry.provider, "reason": "exists"})
            continue
        config.models.append(_to_config_model(entry))
        existing.add((entry.id, entry.provider))
        added += 1
    if added > 0:
        save_config(config)
        reload_config()
    return {"ok": True, "added": added, "skipped": skipped}


# 更新/删除单个模型不走 /models/{provider}/{model_id} 路径参数：model id 本身可能
# 含 "/"（如聚合网关的 "trae/glm-5.3-flash"），路径段匹配不到（%2F 会被提前解码）。
# 复合键约定：按第一个 "/" 拆，前面是 provider，后面整段（可再含 "/"）都是 id。
@router.put("/models", dependencies=[Depends(verify_token)])
async def update_model(req: ModelEntry):
    config = get_config()
    for i, m in enumerate(config.models):
        if m.id == req.id and m.provider == req.provider:
            config.models[i] = _to_config_model(req, existing=m)
            save_config(config)
            reload_config()
            return {"ok": True}
    return {"ok": False, "error": "model not found"}


@router.delete("/models", dependencies=[Depends(verify_token)])
async def delete_model(provider: str, id: str):
    config = get_config()
    before = len(config.models)
    config.models = [m for m in config.models if not (m.id == id and m.provider == provider)]
    if len(config.models) == before:
        return {"ok": False, "error": "model not found"}
    save_config(config)
    reload_config()
    return {"ok": True}


class BatchDeleteItem(BaseModel):
    provider: str
    id: str


class BatchDeleteRequest(BaseModel):
    items: list[BatchDeleteItem]


class ReorderItem(BaseModel):
    provider: str
    id: str


class ReorderRequest(BaseModel):
    items: list[ReorderItem]


@router.post("/models/reorder", dependencies=[Depends(verify_token)])
async def reorder_models(req: ReorderRequest):
    """按前端给定顺序重排 config.models（settings 页拖拽排序）。

    items 里不在当前配置中的（比如别的窗口刚删过）直接跳过；items 里没提到
    的（比如别的窗口刚加的）按原相对顺序追加到末尾，保证不丢模型。
    """
    if not req.items:
        return {"ok": False, "error": "items is empty"}
    config = get_config()
    by_key = {(m.provider, m.id): m for m in config.models}
    new_models: list = []
    seen: set[tuple[str, str]] = set()
    for item in req.items:
        key = (item.provider, item.id)
        if key in by_key and key not in seen:
            new_models.append(by_key[key])
            seen.add(key)
    for key, m in by_key.items():
        if key not in seen:
            new_models.append(m)
    config.models = new_models
    save_config(config)
    reload_config()
    return {"ok": True, "skipped": len(req.items) - len(seen)}


@router.post("/models/delete-batch", dependencies=[Depends(verify_token)])
async def delete_models_batch(req: BatchDeleteRequest):
    """批量删除模型。items 里的 (provider, id) 存在几个删几个。

    deleted 是真正删掉的数量，missing 是「勾了但配置里已经没有」的数量（比如别的
    窗口/设备刚删过）。两者分开返回，前端才能提示"另有 N 个已不存在"，而不是只说
    "已删除 M 个"把没删掉的静默吞掉。
    """
    if not req.items:
        return {"ok": False, "error": "items is empty"}
    config = get_config()
    targets = {(i.provider, i.id) for i in req.items}
    before = len(config.models)
    config.models = [m for m in config.models if (m.provider, m.id) not in targets]
    deleted = before - len(config.models)
    missing = len(targets) - deleted
    if deleted == 0:
        # 一个都没删成功：要么全都不存在，要么传了空 items。带上 missing 让前端
        # 区分"列表过期了，刷新即可"和"真出错"。
        return {"ok": False, "error": "no matching models", "deleted": 0, "missing": missing}
    save_config(config)
    reload_config()
    return {"ok": True, "deleted": deleted, "missing": missing}


class DiscoverRequest(BaseModel):
    provider: str  # config.providers 里的 key


@router.post("/models/discover", dependencies=[Depends(verify_token)])
async def discover_models(req: DiscoverRequest):
    """从 provider 的 /models 接口（OpenAI 兼容）拉取候选 model id。

    Anthropic provider 不支持 /models 列表，会返回其已知模型清单的硬编码兜底。
    """
    from ethan.core.http_client import create_http_client
    config = get_config()
    provider_cfg = config.providers.get(req.provider)
    if not provider_cfg:
        return {"ok": False, "error": f"provider '{req.provider}' not found"}

    base_url = (provider_cfg.base_url or "").rstrip("/")
    api_key = provider_cfg.api_key
    discovered: list[dict] = []

    if req.provider == "anthropic" or (provider_cfg.type == "anthropic"):
        # Anthropic 无公开 /models 列表端点，返回兜底清单
        discovered = [
            {"id": "claude-opus-4.8", "provider": req.provider, "description": "Claude Opus 4.8"},
            {"id": "claude-opus-4.7", "provider": req.provider, "description": "Claude Opus 4.7"},
            {"id": "claude-opus-4.6", "provider": req.provider, "description": "Claude Opus 4.6"},
            {"id": "claude-sonnet-4.6", "provider": req.provider, "description": "Claude Sonnet 4.6"},
            {"id": "claude-haiku-4.5", "provider": req.provider, "description": "Claude Haiku 4.5"},
        ]
    else:
        # OpenAI 兼容：GET /v1/models（或 base_url 自带 /v1 则直接 /models）
        url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
        try:
            # 用统一工厂创建客户端（trust_env=False），避免把回环地址（如
            # 127.0.0.1:8787 的本机 proxy）误发给系统代理导致 502。
            async with create_http_client(timeout=15) as client:
                resp = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
                resp.raise_for_status()
                data = resp.json()
            for item in data.get("data", []):
                mid = item.get("id") or ""
                if mid:
                    discovered.append({"id": mid, "provider": req.provider, "description": mid})
        except Exception as e:
            return {"ok": False, "error": f"failed to fetch /models: {e}", "url": url}

    # 标记哪些已在 config 中
    existing = {(m.id, m.provider) for m in config.models}
    for d in discovered:
        d["exists"] = (d["id"], d["provider"]) in existing
    return {"ok": True, "models": discovered}


class TestModelRequest(BaseModel):
    provider: str
    id: str


@router.post("/models/test", dependencies=[Depends(verify_token)])
async def test_model(req: TestModelRequest):
    """给设置页「测试」按钮发一句 hi，确认这个 model 现在真的能通。

    刻意不复用 agent 那一整套：建 agent 会读 skill/注册全套工具，几十秒起步，
    而这里只需要「provider 配置对不对、模型名对不对」这一个信号。所以只
    create_provider 再发一条单轮消息。

    **不走兜底链**（with_fallback=False）：语义是「这一个模型通不通」。
    走兜底的话主模型挂了也返回 ok=True，测试按钮就永远绿了。

    两种失败要分开回，否则用户不知道下一步该干嘛：
    - 本地错误（provider 不存在 / 模型名打错）→ error_kind="config"，改配置
    - 上游错误（4xx/5xx/超时）→ error_kind="upstream"，去查 key 和网络
    """
    import httpx

    from ethan.providers.base import Message
    from ethan.providers.manager import create_provider

    provider = None
    try:
        # provider/id 形式：config 里没登记过的模型也能先测一下再添加。
        # with_fallback=False 是关键：默认会拼兜底链，主模型挂了兜底回了话，
        # 这里会返回 ok=True，用户就以为被点的模型是通的。
        provider = create_provider(f"{req.provider}/{req.id}", with_fallback=False)
        reply = await provider.chat([Message(role="user", content="hi")], max_tokens=64)
        return {
            "ok": True,
            "model": getattr(provider, "model", req.id),
            "provider": req.provider,
            "content": (reply.content or "").strip()[:500],
            "usage": reply.usage,
        }
    except ValueError as e:
        # create_provider 找不到 provider 时抛 ValueError，属于配置问题
        return {"ok": False, "error_kind": "config", "error": str(e)}
    except httpx.HTTPStatusError as e:
        return {
            "ok": False,
            "error_kind": "upstream",
            "error": f"HTTP {e.response.status_code}",
            # 截断上游 body：可能很长，也可能带上游回显的 prompt 片段
            "detail": (e.response.text or "")[:500],
        }
    except Exception as e:  # noqa: BLE001 - 网络超时/认证异常种类太多，统一回给前端
        return {"ok": False, "error_kind": "upstream", "error": f"{type(e).__name__}: {e}"[:500]}
    finally:
        if provider is not None:
            try:
                await provider.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响测试结果
                pass


def _to_config_model(req: ModelEntry, existing=None):
    from ethan.core.config import ModelEntry as CfgModelEntry
    # fallback_providers 未显式传时保留被更新 entry 的现有值，避免走 API 改
    # 描述/vision 就把兜底链抹掉；新增时默认空列表
    fallback = req.fallback_providers
    if fallback is None:
        fallback = list(existing.fallback_providers) if existing is not None else []
    return CfgModelEntry(id=req.id, provider=req.provider, description=req.description,
                         alias=req.alias, vision=req.vision, fallback_providers=fallback)
