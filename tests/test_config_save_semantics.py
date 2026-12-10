r"""`save_config` 的语义回归测试 —— 覆盖「改完再存」这种最常见用法。

## 背景（严重回归）

修配置并发时，我让 `save_config` 拿 `_config` 单例做 diff 基线。但绝大多数
既有调用方的写法是：

    cfg = get_config()
    cfg.models = [...]        # 同时也改了 _config 单例
    save_config(cfg)          # 基线 == 待写对象 → 变更集恒为空 → 什么都没写

后果是**系统性功能失效**：模型删不掉/加不上、切内核不落盘、语音后端设了没反应……
54 处调用点全部受影响。

## 正确做法

基线必须是「上一次成功落盘的内容快照」（`_last_saved_raw`），
而不是「当前内存对象」。这样：
  · 「改完再存」能正确算出变更（本次改动确实与上次落盘不同）
  · 并发方的其它改动仍被保住（不在 delta 里的字段用盘上的值）

本文件锁死这两条，防止再次退化。
"""
from __future__ import annotations

import pytest
import yaml


@pytest.fixture
def isolated_cfg(tmp_path, monkeypatch):
    """把配置文件指到临时目录，并重置单例与基线。"""
    import ethan.core.config as cfg_mod

    f = tmp_path / "config.yaml"
    f.write_text(
        yaml.dump({
            "models": [
                {"id": "m1", "provider": "p"},
                {"id": "m2", "provider": "p"},
                {"id": "m3", "provider": "p"},
            ],
            "defaults": {"model": "m1"},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", f)
    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfg_mod, "_config", None)
    monkeypatch.setattr(cfg_mod, "_last_saved_raw", None)
    return f


def _disk_models(f) -> list:
    return yaml.safe_load(f.read_text())["models"]


def test_delete_persists(isolated_cfg):
    """最常见的写法：get_config() 改完直接 save —— 必须落盘。"""
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.models = [m for m in cfg.models if m.id != "m2"]
    save_config(cfg)

    assert len(_disk_models(isolated_cfg)) == 2, "删除没落盘"


def test_add_persists(isolated_cfg):
    from ethan.core.config import ModelEntry, get_config, save_config

    cfg = get_config()
    cfg.models.append(ModelEntry(id="m4", provider="p"))
    save_config(cfg)

    ids = [m["id"] for m in _disk_models(isolated_cfg)]
    assert "m4" in ids, "新增没落盘"


def test_modify_persists(isolated_cfg):
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    for m in cfg.models:
        if m.id == "m1":
            m.description = "changed"
    save_config(cfg)

    item = next(m for m in _disk_models(isolated_cfg) if m["id"] == "m1")
    assert item.get("description") == "changed", "修改没落盘"


def _disk(f) -> dict:
    return yaml.safe_load(f.read_text())


def test_revert_to_default_persists(isolated_cfg):
    """把字段改回默认值也必须落盘。

    `_config_to_raw` 用 exclude_defaults 省掉等于默认值的字段，所以「清空」在
    incoming 里表现为 key 消失。diff 若只遍历 incoming，就永远看不到这次修改，
    盘上会一直留着旧值（表现为「移除插件后仍显示已启用」）。
    """
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.tools.web_fetch.backend = "deepseek"
    cfg.tools.web_search.provider = "tavily"  # 兄弟段，不能被连带删掉
    save_config(cfg)
    assert _disk(isolated_cfg)["tools"]["web_fetch"]["backend"] == "deepseek"

    cfg.tools.web_fetch.backend = "http"  # 默认值
    save_config(cfg)
    tools = _disk(isolated_cfg).get("tools", {})
    assert "backend" not in tools.get("web_fetch", {}), "改回默认值没有落盘"
    assert tools["web_search"]["provider"] == "tavily", "兄弟段的配置被误删"
    assert get_config().tools.web_fetch.backend == "http"


def test_revert_one_field_keeps_sibling_fields_in_same_section(isolated_cfg):
    """只把一个字段改回默认值，同一段里的其他字段必须保留。"""
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.tools.web_search.provider = "tavily"
    cfg.tools.web_search.api_key = "sk-keep-me"
    save_config(cfg)

    cfg.tools.web_search.provider = "duckduckgo"  # 只改回这一个字段
    save_config(cfg)
    web_search = _disk(isolated_cfg)["tools"]["web_search"]
    assert "provider" not in web_search, "改回默认值没有落盘"
    assert web_search["api_key"] == "sk-keep-me", "同一段里的其他字段被误删"


def test_revert_to_default_preserves_concurrent_change(isolated_cfg):
    """改回默认值时，仍然不能抹掉别的进程在此期间的修改。"""
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.tools.web_fetch.backend = "deepseek"
    save_config(cfg)

    data = _disk(isolated_cfg)
    data["defaults"]["timezone"] = "Asia/Shanghai"  # 并发方写的、基线里没有的字段
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    cfg.tools.web_fetch.backend = "http"
    save_config(cfg)
    saved = _disk(isolated_cfg)
    assert "backend" not in saved.get("tools", {}).get("web_fetch", {})
    assert saved["defaults"]["timezone"] == "Asia/Shanghai"


def test_save_keeps_empty_values_and_custom_sections(isolated_cfg):
    """保存不能动盘上与本次修改无关的内容。

    空值（null、空列表、空字典）和配置模型之外的自定义段都不在内存对象里，
    基线若取自模型序列化结果，它们会被误判成「已被删除」。
    自定义段删掉后无法从内存恢复，属于真实数据丢失。
    """
    from ethan.core.config import get_config, save_config

    data = _disk(isolated_cfg)
    data["network"] = {"proxy": None, "base_url": ""}
    data["tools"] = {"trusted_dirs": []}
    data["defaults"] = {"kernel": {"task_rules": {}}}
    data["seedance"] = {"api_key": "k", "models": {"a": "x"}}  # 模型外的自定义段
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    cfg = get_config()
    cfg.tools.web_fetch.backend = "deepseek"  # 改一个不相关的字段
    save_config(cfg)

    saved = _disk(isolated_cfg)
    # 加载时系统会自动生成登录令牌写进 network 段，这是既有行为，不在本测试范围内
    assert saved["network"]["proxy"] is None
    assert saved["network"]["base_url"] == ""
    assert saved["tools"]["trusted_dirs"] == []
    assert saved["defaults"]["kernel"]["task_rules"] == {}
    assert saved["seedance"] == {"api_key": "k", "models": {"a": "x"}}, "自定义段被误删"
    assert saved["tools"]["web_fetch"]["backend"] == "deepseek"


def test_revert_when_section_missing_on_disk_is_a_noop(isolated_cfg):
    """盘上对应的段已被外部移除时，改回默认值不能把内部标记写进文件。"""
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.tools.web_fetch.backend = "deepseek"
    save_config(cfg)

    data = _disk(isolated_cfg)
    del data["tools"]["web_fetch"]  # 外部把这一段整个删掉
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    cfg.tools.web_fetch.backend = "http"
    save_config(cfg)

    text = isolated_cfg.read_text()
    assert "!!python" not in text, "内部删除标记被写进了配置文件"
    assert "web_fetch" not in _disk(isolated_cfg).get("tools", {})
    assert get_config().tools.web_fetch.backend == "http"  # 文件仍然可读


def test_first_load_keeps_default_valued_fields_on_disk(isolated_cfg):
    """首次加载不应删掉盘上等于默认值的内容。"""
    from ethan.core.config import get_config

    data = _disk(isolated_cfg)
    data["server"] = {"host": "0.0.0.0", "port": 8900}
    data["defaults"]["language"] = "zh"
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    get_config()

    saved = _disk(isolated_cfg)
    assert saved["server"] == {"host": "0.0.0.0", "port": 8900}
    assert saved["defaults"]["language"] == "zh"


def test_repeated_revert_is_idempotent(isolated_cfg):
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.tools.web_fetch.backend = "deepseek"
    save_config(cfg)
    cfg.tools.web_fetch.backend = "http"
    save_config(cfg)
    first = isolated_cfg.read_text()
    save_config(get_config())
    assert isolated_cfg.read_text() == first


def test_removing_dict_entry_persists(isolated_cfg):
    """删除「任意键」字段里的条目必须落盘，如删除一个模型服务商。"""
    from ethan.core.config import ProviderConfig, get_config, save_config

    cfg = get_config()
    cfg.providers["a"] = ProviderConfig(type="openai_compat", api_key="ka")
    cfg.providers["b"] = ProviderConfig(type="openai_compat", api_key="kb")
    save_config(cfg)
    assert set(_disk(isolated_cfg)["providers"]) >= {"a", "b"}

    del cfg.providers["b"]
    save_config(cfg)
    providers = _disk(isolated_cfg)["providers"]
    assert "b" not in providers, "被删除的条目仍留在盘上"
    assert providers["a"]["api_key"] == "ka"


def test_renaming_dict_entry_removes_old_name(isolated_cfg):
    """重命名条目后，旧名字必须从盘上消失，不能新旧并存。"""
    from ethan.core.config import ProviderConfig, get_config, save_config

    cfg = get_config()
    cfg.providers["old"] = ProviderConfig(type="openai_compat", api_key="k")
    save_config(cfg)

    cfg.providers["new"] = cfg.providers.pop("old")
    save_config(cfg)
    providers = _disk(isolated_cfg)["providers"]
    assert "new" in providers, "新名字没有写入"
    assert "old" not in providers, "旧名字仍留在盘上"


def test_revert_field_inside_dict_entry_persists(isolated_cfg):
    """条目内部的字段改回默认值必须落盘，同条目的其他字段要保留。"""
    from ethan.core.config import ProviderConfig, get_config, save_config

    cfg = get_config()
    cfg.providers["p"] = ProviderConfig(type="openai_compat", api_key="k")
    cfg.providers["p"].disable_prompt_cache = True
    save_config(cfg)
    assert _disk(isolated_cfg)["providers"]["p"]["disable_prompt_cache"] is True

    cfg.providers["p"].disable_prompt_cache = False  # 默认值
    save_config(cfg)
    saved = _disk(isolated_cfg)["providers"]["p"]
    assert "disable_prompt_cache" not in saved, "改回默认值没有落盘"
    assert saved["api_key"] == "k", "同条目的其他字段被误删"


def test_removing_task_rule_persists(isolated_cfg):
    """删除一条内核任务规则必须落盘。"""
    from ethan.core.config import get_config, reload_config, save_config

    data = _disk(isolated_cfg)
    data["defaults"]["kernel"] = {"task_rules": {"coding": "claude_code", "chat": "codex"}}
    data["seedance"] = {"api_key": "k"}  # 自定义段
    data["network"] = {"proxy": None}
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")
    reload_config()

    cfg = get_config()
    del cfg.defaults.kernel.task_rules["chat"]
    save_config(cfg)
    saved = _disk(isolated_cfg)
    assert saved["defaults"]["kernel"]["task_rules"] == {"coding": "claude_code"}
    # 删除规则时保存过程不能出错并退化为整体覆盖，否则会清掉与本次修改无关的内容
    assert saved["seedance"] == {"api_key": "k"}, "自定义段被清掉"
    assert saved["network"]["proxy"] is None, "空值被清掉"


def test_clearing_dict_field_persists(isolated_cfg):
    """把「任意键」字段整个清空必须落盘。"""
    from ethan.core.config import ProviderConfig, get_config, save_config

    cfg = get_config()
    cfg.providers["mine"] = ProviderConfig(type="openai_compat", api_key="k")
    save_config(cfg)
    assert "mine" in _disk(isolated_cfg)["providers"]

    cfg.providers = {}
    save_config(cfg)
    assert "mine" not in _disk(isolated_cfg).get("providers", {}), "清空后条目仍留在盘上"


def test_save_keeps_unknown_key_inside_managed_section(isolated_cfg):
    """模型段内混入的、模型不认识的键，保存时也要保留。"""
    from ethan.core.config import get_config, save_config

    data = _disk(isolated_cfg)
    data["tools"] = {"web_fetch": {"backend": "deepseek", "legacy_key": "keep-me"}}
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    cfg = get_config()
    cfg.tools.web_fetch.backend = "http"  # 改回默认值
    save_config(cfg)
    assert _disk(isolated_cfg)["tools"]["web_fetch"]["legacy_key"] == "keep-me"


def test_repeated_saves_are_idempotent(isolated_cfg):
    """连续保存两次不该丢东西（第二次的 delta 应为空但内容不变）。"""
    from ethan.core.config import get_config, save_config

    cfg = get_config()
    cfg.models = cfg.models[:-1]
    save_config(cfg)
    after_first = len(_disk_models(isolated_cfg))

    cfg2 = get_config()
    save_config(cfg2)  # 什么都没改
    assert len(_disk_models(isolated_cfg)) == after_first


def test_concurrent_change_preserved(isolated_cfg):
    """A 基于过期快照保存，不该抹掉 B 期间的改动。"""
    from ethan.core.config import get_config, save_config

    # B 在盘上加了 m5
    data = yaml.safe_load(isolated_cfg.read_text())
    data["models"].append({"id": "m5", "provider": "p"})
    isolated_cfg.write_text(yaml.dump(data), encoding="utf-8")

    # A 用当前内存（只有 m1/m2/m3）删掉 m2 —— 基线里有 m1/m2/m3，
    # m5 不在基线里，所以 delta 不含它，落盘时应保住
    cfg = get_config()
    cfg.models = [m for m in cfg.models if m.id != "m2"]
    save_config(cfg)

    ids = [m["id"] for m in _disk_models(isolated_cfg)]
    assert "m5" in ids, "并发方新增的 m5 被抹掉了"
    assert "m2" not in ids, "本次删除没生效"
