# 快速上手

> 按审计 HEAD `1.0.0b93` 核对。当前为预发布版本线；详细安装与独立测试环境见 [安装指南](installation.md)。下方 key / Token 均是占位符，勿把真实凭据贴入日志。

## 安装

需要 Python 3.12+：

```bash
pip3 install --pre ethan-agent
```

设置 API Key（命令中的真值可能留在 shell 历史 / 进程列表；也可在设置页配置）：

```bash
# OpenAI 兼容 API（默认推荐：OpenAI / Gemini / OpenRouter / Ollama 等）
ethan provider set openai_compat --api-key YOUR_API_KEY --base-url https://api.openai.com/v1
ethan model add gpt-5.4 --provider openai_compat
ethan model default openai_compat/gpt-5.4   # 按上游实际支持的模型选择

# 或 Anthropic Claude
ethan provider set anthropic --api-key YOUR_ANTHROPIC_KEY
ethan model add claude-sonnet-4-6 --provider anthropic --type anthropic
ethan model default anthropic/claude-sonnet-4-6
```

启动（若未配置 provider，会进入交互式向导，依次填 base_url / api_key / 默认模型）：

```bash
ethan
```

`ethan`（无 `-p`）会尝试后台拉起服务并打开 Web UI，不限于源码环境。单独打开界面用 `ethan web`，前台启动服务用 `ethan serve --host 127.0.0.1`。登录 Token 会自动生成；`ethan web token` 明文打印它，仅在自己的终端使用。源码命令加 `uv run`；测试先设置独立 `ETHAN_DATA_DIR` 和 `ETHAN_NO_WATCHDOG=1`，不要启动或重启真实常驻服务。

首次运行自动初始化 `~/.ethan/`。

---

## 对话

打开 Web UI（默认 http://localhost:8900，当前生产 Docker 也使用同一端口；仅 Next.js 开发服务器默认 3000），在底部输入框输入消息，按 Enter 发送。实际地址跟随服务配置。

Web 和桌面端可点击输入框右上角展开 Markdown 编辑器。展开区最多占视口高度的 50%，长内容在编辑区内滚动，收起后仍保留草稿。侧栏会话和导航太长时可在列表内滚动，底部的服务切换和设置不跟随列表移动。

在普通聊天输入框粘贴或选择图片后，点击缩略图可放大预览，点 × 可移除。缩略图浮在对话区底部，不挤占对话的可见区域；周围空白仍可看到对话并点击下层控件。

「补充信息」中按 Enter 提交、Shift+Enter 换行；输入法选词时的 Enter 不会提交。提交失败会保留原草稿，可以继续修改或重试。若任务先结束、提交随后失败，可在原会话输入框上方选中并复制未发送的补充草稿；在同一标签页切换会话再回来仍可找回；其他补充提交成功不会删除这份草稿。可逐条丢弃；不跨标签页同步，不会自动提交或覆盖普通草稿。若服务地址包含显式鉴权信息、浏览器无法安全生成恢复标识，或标签页存储不可用，草稿仅留在当前页面，请先复制再刷新或离开页面。

原生任务使用的无配置代理、明确启用视觉的 HTTPS OpenAI 兼容模型完整响应后，Web 和桌面端的「补充信息」才开放贴图（外部内核、未声明视觉、配置代理或备用链、模型接收方不确定时不可用）。可粘贴或选择静态图片、预览或移除，再提交纯图或图文。每轮最多 4 张、10 MiB，每次最多 1600 万像素。图片和说明不参与草稿恢复，只留在当前补充组件的内存中，收起并不清除。若服务明确拒绝，可查看提示；若提交确认丢失，不知道服务是否已接收，界面不会重发这项提交。轮次或连接变化后清理草稿。普通输入框和纯文字恢复不变。模型回复或工具结果可能包含对说明的引用，仍按正常规则保存。

Ethan 会根据消息内容的意图信号自动选择推理路径（不看字数，详见 [routing.md](routing.md)）：

- **极简问题**（"3+5"、"现在几点"、"你好"）→ instant，零工具直答；算术和时间类连模型都不调
- **命中快捷规则或 `fast_path` 技能**（如"关客厅灯"）→ fast 路径，响应最快，可用 lite 模型
- **其余** → full 路径，完整上下文 + 全量工具兜底

对话历史会自动保存。下次打开时可以在左侧 **Sessions** 列表中找到之前的会话，点击即可继续。

### 上传附件

输入框左侧的 📎 可以上传文档（.md / .pdf / .txt / 代码等，单文件上限 50MB）。附件落在
服务端 `~/.ethan/uploads/<session_id>/` 下，数据库只记路径和元数据（不存正文），所以：

- 发送后、刷新页面后，消息气泡里的附件 chip 都还在，点开即可查看
- `.md` / `.html` 在右侧预览面板打开，图片直接全屏查看，其他类型点击下载

详见 [interface.md 的「聊天附件的存储与访问契约」](interface.md#聊天附件的存储与访问契约)。

### 助手交付的多张图片

Web、Desktop 和 Android 会把同一条回复交付的图片文件合并成网格：两张及以上每行四张，缩略图裁切填满格子。点击图片可在全屏查看原图，并左右切换；其他文件仍显示为文件卡片。Web/Desktop 的搜索图片和同一 Markdown 段落内的多图也采用网格。Android 图片加载失败时可点击重新签名重试。

Android 主屏与输入、气泡、附件等组件已按职责拆分；当前文件结构以 `app/android/app/src/main/kotlin/com/ethan/agent/ui/chat/` 为准，本文不把某次重构行数作为持续保证。

---

## 定时任务

### 在对话中创建

直接用自然语言告诉 Ethan：

```
每天早上 8 点提醒我喝水
每小时检查一下服务器状态
```

Ethan 会调用内置的 `schedule_create` 工具，将任务写入 SQLite，重启后也不会丢失。

### 在 Web UI 中管理

点击左侧导航的 **Scheduler**，可以查看所有定时任务，暂停、恢复或删除某个任务。

### heartbeat.md

`~/.ethan/system/heartbeat.md` 用自然语言描述心跳任务，心跳系统按配置的间隔读取执行；自定义 workspace 时位置随 workspace 变化。它不等同于精确 cron，以下文字不会自动保证每天 / 每周准点触发；精确时刻请用 `schedule_create`。格式与重复执行约束见 [心跳机制](heartbeat.md)。例如：

```markdown
每天总结今天的待办事项完成情况。
每周一早上生成本周的工作计划。
```

---

## 知识库

知识库支持语义向量搜索，适合存放参考资料、文档片段、笔记等。

### 添加内容

在 Web UI 左侧点击 **Knowledge**，然后：

1. 点击 **Add** 按钮
2. 粘贴文本内容，或上传文件
3. 填写标题和标签（可选）
4. 保存

也可以在对话中让 Ethan 帮你添加：

```
把这段内容存到知识库：[内容]
```

### 搜索

在 Knowledge 页面的搜索框输入关键词，系统结合文本匹配与向量检索排序，并按文档融合结果；向量不可用时仍有文本检索兜底。

对话中，当 Ethan 判断需要参考知识库时，会自动调用 `knowledge_search` 工具——无需手动触发。

---

## Skills（技能）

Skills 是注入系统提示的 Markdown 片段，当用户消息匹配到触发词时自动生效。

### 查看现有技能

在 Web UI 左侧点击 **Skills**，可以看到所有内置和用户自定义的技能，包括每个技能的触发词、命中次数等。

### 创建新技能

**方式一：在对话中创建**

```
帮我创建一个技能，触发词是"部署"，内容是我们团队的部署检查清单：[内容]
```

Ethan 会调用 `skill_create` 工具，自动写入 `~/.ethan/skills/`。

**方式二：手动创建文件**

在 `~/.ethan/skills/` 下新建目录，创建 `SKILL.md`：

```markdown
---
name: deploy-checklist
trigger: deploy|部署|上线
description: 部署前检查清单
fast_path: false
---

部署前请确认：
1. 所有测试通过
2. 没有未提交的代码
3. 已通知相关同学
```

**方式三：在 Web UI 中创建**

在 Skills 页面点击 **New Skill**，填写表单后保存。

### 技能自动进化

当你纠正 Ethan 的回答时，纠正内容会被记录到对应技能的 corrections 里。当积累的纠正达到阈值（默认 2 条）后，心跳任务会自动用廉价模型将纠正合并进技能内容，技能会越用越准。

---

## 通过 API 对话（Ethan chat 接口）

Ethan 提供兼容的 HTTP API，可以用任何 HTTP 客户端或脚本调用。

### 前提：鉴权

下方 `/api/chat` 示例使用 Web 登录 Token（`network.auth_token`，可在自己的终端用 `ethan web token` 查看）。**Settings → API Keys** 生成的是 OpenAI 兼容接口用的 API Key：提交对话用 `POST /v1/chat/completions`，查看可解析的已配置模型用 `GET /v1/models`，将返回的 `id`（必要时为 `provider/id`）原样用作 completions 的 `model`。列表不是完整调用白名单，也不保证上游可达。两者都通过 `Authorization: Bearer <API Key>` 鉴权，不能使用 Web 登录 Token。

### 发起对话请求

```bash
curl -X POST http://localhost:8900/api/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "messages": [{"role": "user", "content": "今天天气怎么样？"}],
    "stream": false
  }'
```

返回示例：

```json
{
  "content": "我没有实时天气数据，不过可以帮你搜索一下——你在哪个城市？",
  "model": "claude-sonnet-4-6",
  "usage": {"input": 67, "output": 12, "cache": 0}
}
```

### 流式响应（SSE）

```bash
curl -X POST http://localhost:8900/api/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "messages": [{"role": "user", "content": "写一首关于秋天的诗"}],
    "stream": true
  }'
```

### 继续已有会话

```bash
curl -X POST http://localhost:8900/api/chat \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -d '{
    "messages": [{"role": "user", "content": "继续刚才的话题"}],
    "session_id": "s_20260611_1753_d139",
    "stream": false
  }'
```

### 其他常用接口

```bash
GET  /api/health                    # 健康检查
GET  /api/models                    # 可用模型列表
GET  /api/sessions                  # 会话列表
GET  /api/sessions/{id}             # 会话详情 + 消息历史
GET  /api/skills                    # 技能列表
GET  /api/schedule                  # 定时任务列表
GET  /api/memory/facts              # 事实记忆列表
GET  /api/knowledge/search?q=关键词  # 知识库混合搜索
```

### Task review（`POST /v1/task-review`）

一个只读、无工具、无状态的任务盘点推理入口：接收一批任务和证据，返回**建议**（不执行任何操作）。
鉴权用 `network.task_review_keys` 里的专用 key（每把绑定 `scope: work|life`，只存 SHA-256 摘要），
和 `network.api_keys`（`/v1/chat/completions`）以及 Web Token 完全不通用，两个方向都互拒。

```yaml
network:
  task_review_keys:
    - id: work-review
      scope: work
      sha256: "<key 明文的 SHA-256 十六进制>"   # 或 secret_ref: 环境变量名
```

```bash
curl -X POST http://localhost:8900/v1/task-review \
  -H "Authorization: Bearer YOUR_TASK_REVIEW_KEY" \
  -H "Content-Type: application/json" \
  -d '{"instruction":"本周盘点","tasks":[{"id":"t1","tags":["work"],"title":"写周报","status":"open"}],"evidence":[]}'
```

响应 `{"scope":"work","decisions":[{"task_id":"t1","op":"keep","reason":"...","evidence_ids":[],"merge_into":null,"note":null}]}`。
`op ∈ keep|delete|merge|complete|note` 全是建议；缺可核验证据会降为 `keep`。请求超上限（大小/条数/并发/超时）、
模型输出不合约都明确报错，不截断也不返回部分计划。

> 已知局限：服务端对 `tags/scope` 的校验只能证明载荷结构一致，不能证明真实来源——外部脚本负责按真实清单过滤后再上传。

---

## 下一步

- [系统架构](./architecture.md) — 了解各模块的设计思路
- [记忆系统](./memory.md) — 深入了解五层记忆架构
- [技能系统](./skills.md) — 技能格式、触发机制、自动进化
- [调度器](./scheduler.md) — 定时任务的完整配置选项
- [接口层](./interface.md) — HTTP API 完整文档
