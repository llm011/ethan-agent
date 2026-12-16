# Provider 层设计文档

## 职责

Provider 层是 Ethan 与 LLM API 之间的适配层，负责：
1. 屏蔽不同厂商的协议差异（Anthropic vs OpenAI）
2. 统一消息格式转换（内部 `Message` ↔ 各厂商格式）
3. 支持异步非流式 `chat()` 和异步流式 `stream_chat()` 两种模式（不是同步 Python API）
4. 根据 model 名称自动路由到正确的 Provider

---

## 接口设计（`ethan/providers/base.py`）

### 核心数据结构

```python
# 工具定义（传给 LLM 用）
ToolDefinition(name, description, parameters)   # parameters 是 JSON Schema

# 一次 tool call 请求
ToolCall(id, name, arguments)                   # arguments 是 dict

# 统一消息格式
Message(role, content, tool_calls=[], tool_call_id=None)

# 流式输出的一个 chunk
StreamChunk(content, tool_calls=[], is_final=False, usage=None, reasoning="")
#   reasoning：模型思考内容（reasoning_content / thinking）。与 content 分流，
#   不当正文展示——避免思考过程泄漏进最终回答。

# 模型正在思考的信号（Agent 层把 chunk.reasoning 转成此事件向上游产出）
ThinkingEvent(delta="")
```

> **思考与正文分流**：部分 reasoning 模型（如 deepseek-reasoner）和某些中转网关会把
> 思考内容单独放在 `delta.reasoning_content` 字段，原生 Anthropic 扩展思考则走
> `thinking_delta` 事件。Provider 层统一把这些内容收进 `StreamChunk.reasoning`，
> 不混入 `content`；Agent 层据此产出 `ThinkingEvent`，各渠道收到后只显示占位
> （如飞书的「🤔 thinking...」），不打印思考原文。


### BaseProvider 抽象接口

```python
class BaseProvider(ABC):
    model: str  # 当前使用的模型名

    async def chat(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        system: str | None = None,
        max_tokens: int | None = None,
        disable_thinking: bool = False,  # True 时尽量关闭推理（标题生成等轻量任务）
    ) -> Message: ...

    async def stream_chat(
        self,
        messages: list[Message],
        tools: list[ToolDefinition] | None = None,
        system: str | None = None,
    ) -> AsyncIterator[StreamChunk]: ...
```

上层（Agent Loop）只依赖这个接口，不关心底层是 Claude 还是 Gemini。

---

## Anthropic Provider（`ethan/providers/anthropic.py`）

### 协议特点

Anthropic 的 tool_use 格式与 OpenAI 不同，主要区别：

| 项目 | Anthropic | OpenAI |
|------|-----------|--------|
| tool result 的 role | `user`（包在 content 数组里） | `tool` |
| tool call 的字段名 | `tool_use`，input 是 dict | `function`，arguments 是 JSON 字符串 |
| 流式 tool call | `input_json_delta` 事件 | `delta.tool_calls` |
| 流式思考 | `thinking_delta` 事件（扩展思考） | `delta.reasoning_content` |
| system prompt | 独立字段，支持 `cache_control` 分块 | 作为 `role: system` 消息 |

### 消息转换逻辑

内部 `Message` → Anthropic 格式：

```python
# tool result
{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "...", "content": "..."}]}

# assistant with tool calls
{"role": "assistant", "content": [
    {"type": "text", "text": "..."},
    {"type": "tool_use", "id": "...", "name": "shell", "input": {...}}
]}
```

### 流式处理事件序列

![Anthropic 流式处理](./images/providers-streaming.jpg)

### Prompt Caching

在 system prompt 中按 `Current time:` 分界，将稳定层打上 `cache_control: ephemeral`：

```python
blocks = [
    {"type": "text", "text": stable_part, "cache_control": {"type": "ephemeral"}},
    {"type": "text", "text": dynamic_part},
]
```

5 分钟内重复调用稳定层只收 0.1× 费用。详见 [caching.md](./caching.md)。

---

## OpenAI 兼容 Provider（`ethan/providers/openai_compat.py`）

### 支持的模型/服务

通过配置 `base_url` 可接入实现对应 OpenAI Chat Completions 契约的服务；不同网关的工具、图片、reasoning、usage 与重试行为仍需逐项验证，不能承诺任意兼容 API 都完整可用。下表是配置示例，不是本轮线上验收：

| 服务 | base_url | 说明 |
|------|----------|------|
| OpenAI 官方 | （不填，默认） | GPT-4o、o3 等 |
| Gemini（Google AI Studio） | `https://generativelanguage.googleapis.com/v1beta/openai/` | gemini-2.5-flash 等 |
| Ollama（本地） | `http://localhost:11434/v1` | llama3、qwen 等 |
| OpenRouter | `https://openrouter.ai/api/v1` | 聚合多家模型 |
| 火山引擎（字节跳动） | `https://ark.cn-beijing.volces.com/api/v3` | 需使用 `ep-xxx` 作为模型 ID |

## 配置教程

默认配置文件为 `~/.ethan/config.yaml`，也有环境变量覆盖；真实路径随 `ETHAN_DATA_DIR` 解析（`ethan/core/paths.py`）。文中的型号和服务地址是示例/历史经验，不保证厂商当前仍开放，本轮不发送真实模型请求。

### 1. 接入 Anthropic 官方

官方协议支持最深度的优化（例如 Prompt Caching）。

```yaml
providers:
  anthropic:
    api_key: sk-ant-xxxxxxxxx
    base_url: https://api.anthropic.com  # 默认可不填
    type: anthropic

models:
  - id: claude-3-7-sonnet-20250219
    provider: anthropic
    description: Claude 3.7 Sonnet
    alias: [sonnet]
```

### 2. 接入 OpenAI 兼容服务（如 Gemini / DeepSeek 等）

```yaml
providers:
  # 这里起的名字(如 deepseek)会在 models 列表中被引用
  deepseek:
    api_key: sk-xxxxxxxx
    base_url: https://api.deepseek.com
    type: openai_compat
  
  google:
    api_key: AIzaSyxxxxxxx
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/
    type: openai_compat

models:
  - id: deepseek-chat
    provider: deepseek
  - id: gemini-2.5-flash
    provider: google
```

### 3. 接入智谱 GLM (BigModel)

智谱 BigModel 提供 Anthropic 兼容网关 (`/api/anthropic`),GLM 模型可走现有 Anthropic Provider,无需新实现。
内置预设,一条命令搞定:

```bash
ethan provider set glm --api-key <你的GLM key>
# 自动填好:base_url=https://open.bigmodel.cn/api/anthropic,type=anthropic,
#          disable_prompt_cache=true,并注册 glm-5.2 / glm-4.6 / glm-4.5
```

或手动写 `config.yaml`(等价):

```yaml
providers:
  glm:
    api_key: <你的GLM key>
    base_url: https://open.bigmodel.cn/api/anthropic
    type: anthropic
    disable_prompt_cache: true   # BigModel 不支持 cache_control,必须开

models:
  - id: glm-5.2
    provider: glm
    description: GLM 5.2
  - id: glm-4.6
    provider: glm
```

也可用环境变量兜底(无需写 config.yaml):设 `GLM_API_KEY`(或 `ZHIPU_API_KEY`)即可,启动时自动填充上述 provider。

注意:model id 是 `glm-5.2`、`glm-4.6` 等,不要带 `[1m]` 后缀(那是 Claude Code 的 1M 上下文别名,网关不认)。实测对话/流式/工具调用均正常。

### 4. 接入火山引擎 (Volcengine ARK) 避坑指南

下面针对 `/api/v3` 的 OpenAI 兼容接入点示例使用 `openai_compat`，不推断火山所有产品或账号只提供一种协议。历史错误案例为误用 Anthropic 后收到 `502 unknown provider`，不保证当前网关必然返回同一错误。

示例使用控制台分配的推理接入点 ID（`ep-...`）。实际可用模型 ID/协议以所选端点与账号服务契约为准，Ethan 不验证厂商是否允许直接模型名，不应把历史接入点限制写成全局「绝对不能」。

**(1) 获取推理接入点 ID**
登录火山引擎控制台，进入【大模型服务平台】->【在线推理】->【创建推理接入点】，绑定你需要使用的模型后，复制生成的以 `ep-` 开头的 ID。
`[在此补充火山引擎控制台推理接入点页面的截图]`

**(2) 获取 API Key**
在【API Key 管理】页面生成并复制你的 Key。
`[在此补充火山引擎 API Key 页面截图]`

**(3) 修改 Ethan 配置**

```yaml
providers:
  volcengine:
    type: openai_compat  # 必须是 openai_compat！
    api_key: ark-xxxxxxxx-xxxx-xxxx
    base_url: https://ark.cn-beijing.volces.com/api/v3

models:
  - id: ep-20251218165528-tt2hm   # 必须填入刚才复制的推理接入点 ID
    provider: volcengine          # 指向上面定义的 provider
    description: 火山版 Claude/Doubao
```

### 5. 接入第三方中转服务 (如 yuntoken 等)

许多国内中转服务号称“支持原生的 Anthropic 接口”，但它们往往使用了反向代理或者 Node.js 路由（如 `claude-code-router`）来转发请求。

配置 `type: anthropic` 后遇到 **`PermissionDeniedError: Your request was blocked`** 或 **`Error code 500: fetch failed`**，只能据此确认请求失败，不能确定是 SDK 特征头或缓存参数造成；还需核对权限、协议、网关日志与上游状态。下方配置用于不支持缓存参数的网关，不是所有 403/500 的通用修复。

Ethan Agent 内置了修复机制，请这样配置：

```yaml
providers:
  my_relay:
    type: anthropic
    api_key: sk-xxxxxxxx
    base_url: https://yuntoken.vip    # 注意末尾不要带 /v1
    disable_prompt_cache: true        # 关闭 Prompt Cache 防止中转网关解析数组崩溃
```

> **注意**：`anthropic.py` 的请求 hook 清理 `x-stainless*` 特征头；代码不能证明「绕过 90% 以上 403」，不提供这种成功率保证。

### 协议特点

- tool call 的 `arguments` 是 JSON **字符串**（需要 `json.loads()`）
- 流式结束条件：`finish_reason == "tool_calls"` 或 `"stop"`
- tool result 的 role 就是 `"tool"`，不需要包在 user 消息里
- reasoning 模型（如 deepseek-reasoner）把思考放在 `delta.reasoning_content`（部分中转放在 `model_extra` 里），Provider 会读出并收进 `StreamChunk.reasoning`，与正文 `content` 分流
- 流式中途断连（`peer closed connection` / `incomplete chunked read` 等，多见于中转不稳）：已产出内容时以 `truncated` 收尾、由 Agent 层自动续接；未产出内容时退避重试最多 2 次，仍失败抛 `MidstreamBreakError`（用户提示为"重试失败、重新发送"，而非"发「继续」"）。断连关键词（`MIDSTREAM_BREAK_KEYWORDS`）由 provider 层与 interface 层共用，定义在 `ethan/providers/base.py`
- 建连阶段（`create()` 调用，SDK 内部重试已禁用 `max_retries=0`）对瞬态连接类错误（`APIConnectionError` / `server disconnected` 等）**以及所有 5xx（含裸 500）**有界重试最多 6 次（退避 2/10/30/60/180/300 秒，总退避582秒；不含各请求耗时），4xx（鉴权/参数/上下文超限，429 除外）立即抛出；流式与非流式 `chat()`（schedule/标题压缩等后台任务路径）共用。倒计时由 `_sleep_with_countdown` 逐秒经 retry hook 推给前端；用户在横幅点「立即重试」会经 `POST /chat/{session_id}/retry-now` set `ChatRun.retry_skip_event`，只跳过当前这一段退避（信号随即消费，下一次失败仍完整等待），不取消整轮。Agent 层在未产出内容时还会把连接类错误交付备选模型兜底（与超时同路径）。
  > **5xx 一律重试**（`_is_transient_connect_error` / `fallback._is_retriable` 同为 `status_code == 429 or >= 500`）：中转网关常把上游故障统一压成 500，早先只白名单 502/503/504，导致首次 500 直接冒泡中断整个会话（表现为「模型调用失败即中断」）。5xx 语义上都是服务端瞬态故障，换 provider / 退避重试都值得一试。
  > **文本兜底只认带状态码前缀的形态**（`"500 internal server error"` / `"502 bad gateway"` …），且带 `"error code: 4xx"` 前缀的文案直接判不可重试：关键词是子串匹配、不看状态码，裸 `"internal server error"` 会命中 400 正文里转述上游 5xx 的情况——误判会让 `FallbackProvider` 对健康 provider `record_failure`（3 次即熔断 OPEN），还挡掉 400 该走的裁剪/剥图兜底路径。
- 首请求超时（`APITimeoutError`，建连成功但上游 120s 未吐首字节）单独重试最多 1 次（连续纯超时为2×120s加1秒退避；与连接错误使用独立计数器，交替错误时不能将此视为整个调用的总时限）。上游偶发抖动时同配置相邻请求时好时坏，重发一次往往就能救回整轮（线上手机端「发送后转圈 2 分钟最终失败」即此形态）。原生流式 main 生成、尚无正文时的 Agent 层兜底链：有备选模型（`fallback_model` / FallbackProvider 链）→ 切换备选；无备选 → 同模型重发 1 次；仍失败才判中断。错误文案归入「上游模型响应超时，已自动重试仍未成功」，不再透传英文原文（`Request timed out.`）。
- **备选模型（fallback）的判定同源**：`fallback_providers` / `defaults.fallback_model` 组成的 `FallbackProvider` 在首个 chunk 产出前遇到可重试错误（连接类、429、5xx）会依次切下一个 provider，并配合 `circuit_breaker.py` 做 5min→10min→20min→40min→60min 的指数退避熔断；一旦已产出内容则不再切换（避免重复内容），交由上游的 `truncated` 续接路径处理。

### 文本型工具调用（网关把 tool call 序列化成了正文）

部分网关/中转在 function calling 退化时，**不返回标准 `delta.tool_calls`**，而是把工具调用拼成字符串放进 `delta.content`。形状有三种，解析统一收在 `ethan/providers/_text_toolcalls.py`：

| 形状 | 示例 | 备注 |
|---|---|---|
| 标记型 | `<tool_call>{"name": "shell", "arguments": {...}}</tool_call>` | 也认 `<tool_use>`、嵌套 `{"function": {...}}` |
| DSML | `<｜｜DSML｜｜invoke name="shell"><｜｜DSML｜｜parameter …>` | DeepSeek 风格；支持全/半角竖线，以及前缀与开闭标签名之间的空格、制表符、换行（如 `｜｜DSML｜｜ invoke`）；不改写参数正文 |
| Anthropic 风格 | `<tool_calls><invoke name="shell"><parameter name="command">ls</parameter></invoke></tool_calls>` | **无** DSML 前缀；anthropic 兼容代理接非 Claude 模型时常见 |
| cliproxy | `call:default_api:shell{command:ls,intent:…}` | 参数不是 JSON，宽松解析 |

处理要点：

- **流式缓冲**：开头标签可能先到、闭合标签后到，若中途按普通文本 yield 出去，用户会看到半截 XML。检测到未闭合（或已闭合但尚未到 `finish`）时持续缓冲，结束再统一解析。中途断连时 salvage 分支同样要先剥标记。
- **正文保留**：标记前后的真正文（如"我来帮你操作浏览器。"）要保留，不能整段清空。
- **剥除门槛不要用子串**：`strip_*` 的未闭合兜底是从匹配点**截到字符串末尾**，所以不能拿 `"<invoke" in content` 这种子串判断当门槛——模型讲解用法（「你需要使用 `<invoke name="x">` 标签来调用工具」）时正文里就含字面量，会被整段吃掉。`strip_invoke_tool_blocks` 内部只在出现 `<tool_calls>` 或 `<parameter>` 时才动刀；流式/兜底判定用 `contains_invoke`（基于 `parse_invoke_tool_calls` 是否非空）。
  例外：断连 salvage **必须**无条件剥（截断块的 parse 必然失败，而剥掉半截 XML 正是它的目的），安全性由上面这条内部判据保证。
- **三种格式顺序处理，不要写成互斥 `elif`**：同一段 content 可能混排（如 `<tool_call>{json}</tool_call>` 与 `<invoke>` 同时出现）。互斥链下先命中的分支会让后面的块既不解析也不剥离——工具静默丢失，XML 原样漏给用户；又因为 `tool_calls` 非空，agent 层的文本兜底会被跳过，兜不回来。finish 分支（`openai_compat`）与 agent 兜底剥离都是**顺序、非互斥**的。
- **Agent 兜底**：`_parse_stream_text_tool_calls` 在 `final_chunk` 没有 `tool_calls` 时从 `full_content` 再解析一次。**认不出的后果是这一轮没有工具可执行、agent 静默停住**——即"跑了 N 步后不再运行"。
- **参数类型修正**：XML 只携带字符串，而工具签名可能是 `int`/`bool`/`list`。`ToolExecutor` 按工具 schema 的 `type` 做保守转换（`"608"` → `608`，转不了就原样留给工具报错）。没有这一步，`browser_page` 这类期望数字坐标的工具会直接崩。
- **回环**：从文本恢复的 `ToolCall` 用本地合成 id（`call_xxxxxxxx`）。回传给 anthropic 端点时会被序列化成原生 `tool_use` 块，工具结果以同一 id 走 `tool_result` 回填，闭环成立。

---

## Provider Manager（`ethan/providers/manager.py`）

### 路由规则

`create_provider(model_id)` 先按 `config.get_model()` 查配置（含 alias / 复合键）；未命中且有 `/` 时按第一个斜杠拆 provider/id，未命中且无斜杠时仅 `claude` 前缀猜 anthropic，其余猜 openai_compat。随后按 provider 配置的 `type` 构造协议实现，未配置该 provider 会报错：

```
claude-*               → AnthropicProvider
gpt-*, o1-*, o3-*     → OpenAICompatProvider
gemini-*              → OpenAICompatProvider（需配置 base_url）
其他                   → 根据 config 中该 model 对应的 provider 字段决定
```

实际路由逻辑：先在 `config.models` 中查找 `model_id`（支持 alias），找到后按其 `provider` 字段选 Provider；找不到时按名称前缀猜测。

### provider/id 复合键与带 "/" 的模型 id

`provider/model` 复合格式（如 `trae/glm-5.3-flash`）按**第一个 "/"** 拆分：前面是 provider 名，后面整段都是模型 id。模型 id 本身允许再含 "/"——聚合网关（new-api 等）常见的 `vendor/model` 命名（如 `trae/glm-5.3-flash`）直接把完整 id 注册进 `models` 即可原样发给上游：

```yaml
providers:
  trae:
    api_key: "sk-xxx"
    base_url: "https://gw.example.com/v1"

models:
  - id: trae/glm-5.3-flash   # id 完整含 "/"，上游收到的 model 就是这个全名
    provider: trae            # 本地命名空间，不会发给上游
```

注意：
- provider 名**不能**含 "/"（会与复合格式冲突），设置页和 CLI 都会校验。
- id 带 "/" 的模型在 UI 选中键是 `provider/id` 再拼一层（如 `trae/trae/glm-5.3-flash`），命令行指定时同理。

### 配置示例

```yaml
# ~/.ethan/config.yaml
providers:
  anthropic:
    api_key: "sk-ant-xxx"
  openai_compat:
    api_key: "AIza-xxx"
    base_url: "https://generativelanguage.googleapis.com/v1beta/openai/"

models:
  - id: claude-sonnet-4-6
    provider: anthropic
    alias: [sonnet, claude]
  - id: gemini-2.5-flash
    provider: openai_compat
    alias: [flash, gemini]

defaults:
  model: gemini-2.5-flash
  fallback_model: claude-sonnet-4-6   # 可选：主模型（gemini）不可用时自动切到 claude
```

### 主模型兜底（fallback_model）

当主模型（`defaults.model`）对应的 provider 不可用（网络错误、限流、宕机）时，ethan 会自动切换到 `fallback_model` 指定的模型，无需人工干预。底层带熔断 + 指数退避，主 provider 恢复后会自动切回。

```yaml
defaults:
  model: gemini-2.5-flash
  fallback_model: claude-sonnet-4-6   # 主模型挂了自动切 claude
```

- `fallback_model` 填**模型 id**（需在 `models` 列表注册），也支持 `provider/model` 格式（如 `anthropic/claude-sonnet-4-6`）。
- 若同时配置了模型级 `fallback_providers`（在 `models` 条目的旧写法），`fallback_model` 会追加在它之后作为最终兜底。
- 留空 = 不拼备选模型链，不等于不重试。OpenAI provider 建连瞬态故障最多6次退避重试、首请求超时单列最多1次；原生 StreamTransport 在 main 生成且尚无正文时还可同模型重试一次（或回退主 provider）。这些是分层、按错误/阶段触发的策略，不是整个请求统一只重试1次，也不保证所有非流式调用走同一 Agent 兜底。
- 也可通过环境变量 `AGENT_FALLBACK_MODEL` 设置。

注意：`fallback_model` 与 `lite_model` 是两个独立维度——`lite_model` 是后台便宜任务（记忆压缩/标题生成等）专用模型，`fallback_model` 是主对话模型的故障兜底。

### 环境变量覆盖

`.env` 文件中的变量在启动时自动覆盖 config：

```bash
ANTHROPIC_API_KEY=sk-ant-xxx
ANTHROPIC_BASE_URL=https://api.anthropic.com   # 可选，自定义端点

OPENAI_API_KEY=AIza-xxx
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/

AGENT_DEFAULT_MODEL=gemini-2.5-flash

ETHAN_PROXY=http://127.0.0.1:7890    # 全局代理
```

---

## 扩展：新增 Provider

继承 `BaseProvider` 并实现两个方法：

```python
# ethan/providers/my_provider.py
from ethan.providers.base import BaseProvider, Message, ToolDefinition, StreamChunk

class MyProvider(BaseProvider):
    def __init__(self, model: str):
        self.model = model
        # 初始化 SDK client

    async def chat(self, messages, tools=None, system=None) -> Message:
        # 转换 messages → 厂商格式
        # 调用 API
        # 转换响应 → Message
        ...

    async def stream_chat(self, messages, tools=None, system=None):
        # 逐 chunk yield StreamChunk
        # 最后一个 chunk 设 is_final=True，附上 usage
        ...
```

还需在 `manager.py::_build_single_provider()` 按配置 type/明确协议选择新实现，并同步配置 schema/校验与测试；只新增模型前缀分支不会使自定义 provider key 自动实例化新类。示例类也须实现 BaseProvider 的抽象 `model` 属性、支持完整 chat 参数并按需要关闭 client；上方是伪代码，不可直接当作完成的插件。

---

## 代理配置

支持三级代理（优先级从高到低）：

1. **Provider 级**：`config.providers.anthropic.proxy` — 优先于全局，只影响该 Provider
2. **全局有效值**：环境变量 `ETHAN_PROXY` 覆盖 `config.network.proxy`
3. **配置全局值**：未设置上述环境覆盖时使用 `config.network.proxy`

即 provider.proxy >（ETHAN_PROXY 覆盖后的 network.proxy）；不是 network.proxy 优先于环境变量。

```yaml
network:
  proxy: "http://127.0.0.1:7890"

providers:
  anthropic:
    proxy: "http://127.0.0.1:7891"   # 覆盖全局，只对 Anthropic 生效
```
