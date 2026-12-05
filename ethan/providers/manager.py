from ethan.core.config import ProviderConfig, get_config
from ethan.providers.base import BaseProvider


def _build_single_provider(provider_key: str, model_id: str,
                            provider_cfg: ProviderConfig, proxy: str | None,
                            vision: bool | None = None) -> BaseProvider:
    """构造单个 provider。

    ``vision`` 来自 ModelEntry.vision（配置里显式声明的图片能力）：
    None = 未声明 → provider 默认照发图片（详见 _supports_vision）。不传视为未声明。
    """
    provider_type = getattr(provider_cfg, "type", None) or (
        "anthropic" if provider_key == "anthropic" else "openai_compat"
    )
    if provider_type == "anthropic":
        from ethan.providers.anthropic import AnthropicProvider
        return AnthropicProvider(provider_cfg=provider_cfg, model=model_id, proxy=proxy,
                                 vision=vision)
    else:
        from ethan.providers.openai_compat import OpenAICompatProvider
        return OpenAICompatProvider(provider_cfg=provider_cfg, model=model_id, proxy=proxy,
                                    vision=vision)


def _parse_fallback_entry(entry: str) -> tuple[str, str | None]:
    """Parse a fallback_providers entry.

    Supported formats:
      "openai_compat"             → (provider_key="openai_compat", model=None)  reuse primary model id
      "openai_compat/gpt-4o-mini" → (provider_key="openai_compat", model="gpt-4o-mini")
    """
    if "/" in entry:
        key, model = entry.split("/", 1)
        return key.strip(), model.strip()
    return entry.strip(), None


def create_provider(model: str | None = None, *, with_fallback: bool = True) -> BaseProvider:
    """根据 model id 或 alias 从配置中查找对应 provider，创建并返回。

    如果模型配置了 fallback_providers，返回 FallbackProvider（依次尝试主 provider
    和各 fallback；主 provider 断路时自动跳过，按指数退避恢复探测）。

    fallback_providers 支持两种写法：
      - "openai_compat"             — 用同一个 model id 打备选 provider
      - "openai_compat/gpt-4o-mini" — 用指定的 model id 打备选 provider

    ``with_fallback=False`` 时只返回主 provider，不拼兜底链。设置页的「测试」
    按钮要回答「这一个模型通不通」，走兜底的话主模型挂了也会因为兜底回了话而
    显示成功（见 /models/test 的调用点）。
    """
    config = get_config()
    model_id = model or config.defaults.model
    proxy = config.network.proxy

    entry = config.get_model(model_id)
    if entry is not None:
        model_id = entry.id
        provider_key = entry.provider
    else:
        if "/" in model_id:
            provider_key, model_id = model_id.split("/", 1)
        elif model_id.startswith("claude"):
            provider_key = "anthropic"
        else:
            provider_key = "openai_compat"

    provider_cfg = config.get_provider_config(provider_key)
    if provider_cfg is None:
        raise ValueError(f"Provider '{provider_key}' not found in config. Run: ethan model add")

    effective_proxy = provider_cfg.proxy or proxy
    # 图片能力以配置声明为准；未声明（None）时由 provider 按模型名回退判断。
    primary = _build_single_provider(provider_key, model_id, provider_cfg, effective_proxy,
                                     vision=getattr(entry, "vision", None) if entry else None)

    if not with_fallback:
        return primary

    # Build fallback chain if configured
    fallback_keys: list[str] = list(getattr(entry, "fallback_providers", []) or []) if entry else []
    # 顶层 defaults.fallback_model：用户友好的单模型兜底入口，追加到 fallback_providers 之后
    fb_model = config.defaults.fallback_model
    if fb_model:
        if "/" in fb_model:
            fallback_keys.append(fb_model)
        else:
            fb_entry = config.get_model(fb_model)
            if fb_entry is not None:
                fallback_keys.append(f"{fb_entry.provider}/{fb_entry.id}")
            else:
                import logging
                logging.getLogger(__name__).warning(
                    "defaults.fallback_model '%s' not found in models list; ignored", fb_model
                )
    if not fallback_keys:
        return primary

    pairs: list[tuple[str, BaseProvider]] = [(provider_key, primary)]
    for fb_entry in fallback_keys:
        fb_key, fb_model_id = _parse_fallback_entry(fb_entry)
        fb_model = fb_model_id or model_id  # default: same model id as primary
        fb_cfg = config.get_provider_config(fb_key)
        if fb_cfg is None:
            import logging
            logging.getLogger(__name__).warning(
                "fallback provider '%s' not found in config, skipping", fb_key
            )
            continue
        fb_proxy = fb_cfg.proxy or proxy
        # 兜底模型可能与主模型不同（能力也不同），优先用它自己的声明；
        # 兜底条目查不到时退回主模型的声明；都没有则保持未声明（照发图片）。
        fb_entry = config.get_model(fb_model)
        fb_vision = getattr(fb_entry, "vision", None) if fb_entry else (
            getattr(entry, "vision", None) if entry else None
        )
        try:
            fb_provider = _build_single_provider(fb_key, fb_model, fb_cfg, fb_proxy,
                                                 vision=fb_vision)
            pairs.append((fb_key, fb_provider))
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning(
                "failed to create fallback provider '%s': %s", fb_key, exc
            )

    if len(pairs) == 1:
        return primary

    from ethan.providers.fallback import FallbackProvider
    return FallbackProvider(pairs)
