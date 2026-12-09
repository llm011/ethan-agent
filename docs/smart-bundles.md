# 智能技能包：历史方案与当前实现

> 本页是历史设计记录，不是当前可配置功能。原先提出的六类包、`enabled_bundles` 配置、技能包管理 UI、自动推荐安装及 token/延迟收益，没有接入 HEAD 的实际对话链路，不能按此配置或验收。

## 历史方案与保留原型

早期希望以 Core + 场景包减少全量技能上下文。仓库仍保留：

- `ethan/core/skill_bundle.py`：`SkillBundleManager` 原型，定义 `core`、`flow`、`development`、`creative`、`research`，进程内维护启用集合并拼接已注册技能文本。
- `ethan/core/context_manager.py`：引用该原型的上下文管理器。

但当前 Agent、kernel 和 Web/Desktop 请求链路没有调用该管理器或 `init_skill_bundles()`；`Config` 也没有 `enabled_bundles` / `bundles` 字段。原型中的能力名和 `max_tokens` 是设计数据，不能当作已注册工具清单或精确 token 预算（部分裁剪实际按字符长度）。不存在 `ethan.core.bundles.register_bundle` 这一生产接口。

## 当前替代机制

真实调用链是 `agent_factory.create_agent()` → `SkillRegistry` / `ToolRegistry` → 原生 Agent 的路由与 `system_prompt` 构建：

1. `RoutingConfig.fast_base_tools` / `base_tools` 定义初始广播工具；工具必须已注册，才可能被广播。
2. `find_tools` 在当前注册表内发现和激活长尾工具，不自动安装任意能力。
3. 技能按渠道、模式、关键词及可选语义召回匹配；`category` 区分常规、可发现及插件技能，正文限长、references 按需读取。
4. 强技能信号可预激活正文引用的工具，但不新增授权；owner 专属能力仍受门控。
5. Web/Desktop 管理的是技能与快捷路由，不是“技能包”。外部 kernel 另走自己的上下文/工具共享策略。

见 [Skill 系统](skills.md)、[分档推理](routing.md)、[工具系统](tools.md)。不存在从旧 skills 列表迁移到 bundles YAML 的要求，也没有当前版本的“200 tokens / 50ms”包性能保证。

## 源码核对

`ethan/core/skill_bundle.py`、`ethan/core/context_manager.py`、`ethan/core/agent_factory.py`、`ethan/core/agent.py`、`ethan/core/system_prompt.py`、`ethan/core/config.py`、`ethan/skills/registry.py`，以及两端 `components/skills-view.tsx`。
