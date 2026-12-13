"""system prompt 体积护栏测试。

这类测试的价值不在「跑通」，而在**有人往 prompt 里塞东西时立刻失败**。
v2 PR 曾声称「Context 占用 ~6KB → ~300B (-95%)」，实际一个模块都没接进主链路，
指标是假的。这里锁的是真实测量值。
"""
from __future__ import annotations

import pytest

from ethan.skills.registry import SkillRegistry
from tests.bench_prompt_size import BUDGETS, TOTAL_BUDGET, check, measure_prompt


@pytest.fixture(scope="module", params=["repl", "web"])
def measured(request):
    # 先清 ToolRegistry 缓存：本文件里 measure_prompt()（channel=repl）与预览端点
    # （默认 web）会拿到不同 channel 的 registry，而缓存是按 (toolset, channel, mode)
    # 建的，别的测试在「幕布凭据不可用」的时刻预热过就会留下缺 mubu_* 的旧表，
    # 导致同一份代码量出两种 prompt。护栏测试比的是体积，必须先让两侧都重建。
    # 两个 channel 都量一遍：默认 web 档才是用户每轮真实吃到的 prompt。
    from ethan.core.agent_factory import invalidate_tool_cache

    invalidate_tool_cache()
    return measure_prompt(channel=request.param)


def test_prompt_within_budget(measured):
    problems = check(measured)
    assert not problems, "system prompt 超预算：\n" + "\n".join(problems)


def test_total_prompt_not_regressed(measured):
    """硬上限：超过就说明又有整块内容被塞进每轮 prompt。"""
    assert measured["total"] <= TOTAL_BUDGET


def test_tools_reference_within_budget(measured):
    """tools.md 是最大单一来源，必须单独盯。"""
    assert measured["blocks"].get("tools_reference", 0) <= BUDGETS["tools_reference"]


def test_available_skills_is_tiered(measured):
    """技能索引必须是分级形态——全量带描述时这块会到 12.5K。"""
    assert measured["blocks"].get("available_skills", 0) <= BUDGETS["available_skills"]


def test_no_duplicate_xml_blocks(measured):
    """同一个 xml 块只能出现一次。

    历史上 Full Path 拼了两个 <available_skills>：稳定层一个（default 技能分级）、
    动态层一个（discoverable 触发词），标签重复且后者每轮重新计费。已合并到稳定层。
    """
    dupes = {name: n for name, n in measured["block_counts"].items() if n > 1}
    assert not dupes, f"system prompt 出现重复块：{dupes}"


def test_preview_matches_real_prompt():
    """预览页的 system prompt 必须与真实典型一轮一致，不能自己多注入内容。

    曾用 dummy message "(preview)"，它命中技能匹配多注入一块 <relevant_skills>
    （约 3.2K 字符），导致预览比真实对话还长。

    这里不能用模块级的 `measured`：那个 fixture 在函数级的 `_isolate_config_file`
    生效**之前**构建，读得到真实配置/凭据；而本测试运行时配置目录已被隔离，两者
    注册到的工具表不同（例如 mubu_* 只在一侧存在），量出来的 prompt 自然不等。
    所以在测试内部、同一环境下重新量一次基线再比。
    """
    import asyncio

    from ethan.core.agent_factory import invalidate_tool_cache
    from ethan.interface.routers.settings import system_prompt_preview

    invalidate_tool_cache()
    baseline = measure_prompt()
    data = asyncio.run(system_prompt_preview())
    assert data["chars"] == baseline["total"], (
        f"预览 {data['chars']} 字符 ≠ 真实 {baseline['total']} 字符"
    )
    assert "<relevant_skills>" not in data["system_prompt"]


def test_preview_tools_tokens_use_real_schema(measured):
    """tools token 估算必须来自真实 schema，不能写死 tool_count * 70。

    旧估算把 67 个工具算成 ~4.7K tokens，真实 schema 是 ~18K，低估近 4 倍。
    """
    import asyncio

    from ethan.interface.routers.settings import system_prompt_preview

    data = asyncio.run(system_prompt_preview())
    assert data["approx_tools_chars"] > 40_000, "真实 schema 应远大于旧估算的 70 字符/工具"
    assert data["approx_tools_tokens"] == data["approx_tools_chars"] // 3
    assert data["approx_tokens"] == data["chars"] // 3
    assert data["approx_total_tokens"] == data["approx_tokens"] + data["approx_tools_tokens"]


def test_preview_distinguishes_full_and_broadcast(measured):
    """预览必须同时给出「注册表全量」和「真实广播档」两种口径，且后者更小。

    Total 那行曾叫「每轮 input 底线」却按全量 67 个工具算，容易被误读成真实开销。
    """
    import asyncio

    from ethan.interface.routers.settings import system_prompt_preview

    data = asyncio.run(system_prompt_preview())
    assert 0 < data["broadcast_tool_count"] < data["tool_count"]
    assert data["approx_broadcast_total_tokens"] < data["approx_total_tokens"]
    assert data["approx_broadcast_total_tokens"] == (
        data["approx_tokens"] + data["approx_broadcast_tools_tokens"]
    )


# ── build_index_block 行为 ───────────────────────────────────


def test_index_block_splits_hot_and_cold():
    registry = SkillRegistry()
    registry.load()
    hot, cold = registry.build_index_block()
    assert hot, "至少应有高频技能（fast_path 或历史命中）"
    # 热行带描述，冷行只有名字
    assert all(line.startswith("- ") for line in hot)
    assert all(not line.startswith("-") for line in cold)
    # 两组不重叠，且覆盖全部 default 类技能
    total = len(hot) + len(cold)
    default_count = sum(1 for s in registry.all() if getattr(s, "category", "default") == "default")
    assert total == default_count


def test_index_block_cold_entries_are_names_only():
    registry = SkillRegistry()
    registry.load()
    _, cold = registry.build_index_block()
    for name in cold:
        assert ":" not in name, f"冷门技能应只给名字，实际：{name}"


def test_index_block_respects_desc_cap():
    registry = SkillRegistry()
    registry.load()
    hot, _ = registry.build_index_block(desc_chars=10)
    for line in hot:
        if ": " in line:
            desc = line.split(": ", 1)[1]
            assert len(desc) <= 11, f"描述未按 cap 截断：{line}"
