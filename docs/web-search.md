# Web 搜索与 SearXNG 集成

## 当前默认与调用链

原生 Agent 通过 `WebSearchTool` 搜索，默认 `tools.web_search.provider=duckduckgo`。工具返回 `ToolResult`：`content` 给模型阅读，`cards` / `cards_meta` 供 Web/Desktop 搜索卡片展示；不是只返回纯字符串。它不缓存搜索结果，不执行网页 JavaScript；网页正文读取另用 `web_fetch`，交互操作走浏览器工具/技能。

通用搜索先尝试显式 `cfg.provider`（仅在对应配置可用时），剩余顺序为：

```
searxng → deepseek → tavily → duckduckgo → bing
```

- SearXNG 需要 `base_url`；Tavily 使用 `api_key`。
- DeepSeek 使用独立 `deepseek_api_key` / `deepseek_base_url`，不复用 Tavily key。
- 默认 DuckDuckGo 是首选，不能说“只要配置 base_url 就一定在通用搜索优先”。`SEARXNG_BASE_URL` 会同时将 provider 切到 searxng，但仅在 YAML 没有显式 base_url 时填充地址。
- 全部来源失败/空结果时明确返回无结果或错误，降级不能保证总能搜到。
- 通用 provider 每次最多 3 次机会（首次 + 2 次重试，间隔 1 / 1.5 秒）；有错误且本轮最终无结果时累计失败，连续 3 轮后熔断 180 秒。正常空结果不熔断。熔断为进程内状态，重启清空；science/it 的首个分类请求不走这一通用重试循环。

## 工具参数

| 参数 | 默认 | 说明 |
|---|---|---|
| query | 必填 | 搜索词 |
| max_results | 7 | 期望返回条数 |
| category | auto | auto / general / science / it / news；未知值走 general |
| time_range | week | day / week / month，仅新闻分支使用 |
| language | zh-CN | xx 或 xx-XX；非法格式回退 zh-CN（`all` 也不满足当前校验） |

`auto` 按本地关键词匹配，优先 science > it > news > general，不调用 LLM 分类。

- science / it：若有 SearXNG 地址，先请求指定分类；空结果或异常降级通用 provider 链。没有地址直接走通用链，不保证仍是专业学术/代码来源。
- news：独立 `_news_search()`，先尝试 SearXNG news，再用 Google News / 百度 RSS 等 fallback；不是完全相同的 general provider 链。
- SearXNG 请求 `/search`，携带 `q`、`format=json`、`categories`、`language`；模型 schema 不暴露 engines。实际引擎与排名由实例配置决定。

## 配置

```yaml
tools:
  web_search:
    provider: searxng
    base_url: http://localhost:8888
    image_search_enabled: true
```

也可在 Ethan 进程环境设置 `SEARXNG_BASE_URL`，或使用设置页的搜索配置。Tavily/DeepSeek key 应放在私有配置中，不要写进文档、日志或提交。

### 自建 SearXNG

仓库提供 `deploy/docker-compose.searxng.yml`、`deploy/searxng/settings.yml` 与 `entrypoint-wrapper.sh`。模板开启 JSON 格式；使用独立实例时也必须允许 `format=json`。

```bash
# 在主仓或专门部署目录启动 add-on，先检查 compose 展开后的挂载路径
# 当前 compose 文件内挂载写作 ./deploy/searxng/...，相对 compose 所在目录解析，
# 用 --project-directory "$PWD" 明确以仓库根目录为基准。
docker compose --project-directory "$PWD" -f deploy/docker-compose.searxng.yml config
docker compose --project-directory "$PWD" -f deploy/docker-compose.searxng.yml up -d
```

容器监听宿主机 8888 → 容器 8080。宿主机 Ethan 用 `http://localhost:8888`；同网络容器可用 `http://searxng:8080`，其他容器按实际网络使用宿主机地址，不能把 localhost 当宿主机。

开发测试启动 Ethan 必须隔离数据目录、选未占用的 8901–8999 端口，并带 `ETHAN_NO_WATCHDOG=1`；本次审计未启动容器、服务或实际搜索。

### 代理与引擎限制

`SEARXNG_PROXY_URL` 属于 SearXNG 容器环境，不是 Ethan 的 provider 配置：

- 空值：wrapper 直接采用模板的禁用列表，不注入代理。
- 非空：注入 outgoing http/https proxies，把模板 engines 中不在 `ALWAYS_DISABLED` 的项放开。
- `ALWAYS_DISABLED` 当前包括 brave 系列、baidu、duckduckgo 系列、**startpage 系列**、google news、wikidata、ahmia、torch、vimeo、openairedatasets、qwant、yahoo、mojeek、presearch、yep 等。不能继续称 startpage 是代理模式主力。
- SearXNG 支持很多引擎，不等于当前配置“70+ 全部可用”；网络、上游反爬、版本都可能导致空结果。
- `.env` 应由实际部署目录或 `--env-file` 明确指定；不存在必须使用 `.local/.env` 的通用约定。改环境变量需重建容器，单纯 restart 不会更新 Docker 环境。

对外部署需自行配置随机 secret、访问控制、TLS/网关限流；不要直接公开开发模板的默认密钥与无鉴权端口。模板 `latest` 镜像不固定引擎版本，旧可用性统计不代表当下保证。

## 图片搜索：独立 image_search

`image_search_enabled=true`（默认）时，普通工具注册表会注册图片工具；**不要求 SearXNG 地址**。minimal 模式白名单不含它。

主力是 Wallhaven（SFW、按收藏排序），有 SearXNG 地址时并行补充 images 分类，合并结果 Wallhaven 优先。前端通过 `ToolResult.cards` 显示画廊。

| 参数 | 默认 | 说明 |
|---|---|---|
| query | 必填 | 搜索词 |
| max_results | 5 | 返回图片数 |
| download | false | false 返回 URL/元数据；true 写本地临时文件 |
| language | zh-CN | 传给可选 SearXNG |

下载到 `/tmp/ethan_images/`，并发最多 5，单张超时 10 秒、大小上限 10 MiB。按响应 Content-Type、字节大小和 URL 后缀处理，不调用系统 `file` 验证图像解码；不能声称返回路径一定是真实可解码图片。URL 模式不逐个验证图片可达，浏览器仍可能受防盗链限制。工具标记 `side_effect=True`（即使 URL 模式），渠道硬策略据此门控；下载不等于用户已授权其他文件操作。临时文件生命周期由操作系统/部署者管理，不保证所有系统每次重启都清理。

## 历史测试记录与未落地设想

旧文档记录：18/18 图片下载、26/26 搜索（平均 3.93 秒）、8/8 分类案例、3/3 DDG 兼容案例。这些是此前特定本地实例与代理环境的测试，不是本次 HEAD 验证，也不能推导“Top 3 必有相关结果”“服务器 IP 100% CAPTCHA”或当前引擎可用数。旧统计中的 startpage 已与 HEAD 禁用策略不同。

历史 TODO：向模型开放 engines、图片意图过滤、science 时间过滤。HEAD 的 web_search schema 仍没有 engines，time_range 仅新闻使用，不能按计划当成已提供功能。

## 源码核对

- `ethan/tools/builtin/web_search.py`：参数、分类、provider 顺序与熔断。
- `ethan/tools/builtin/image_search.py`：Wallhaven/SearXNG 合并、下载与画廊。
- `ethan/core/config.py`：`WebSearchToolConfig` / 环境覆盖。
- `ethan/core/agent_factory.py`：注册条件与渠道/模式工具集。
- `deploy/searxng/entrypoint-wrapper.sh`、`settings.yml`、`deploy/docker-compose.searxng.yml`：实例部署与代理策略。
- Web/Desktop 的 `components/chat/search-card-carousel.tsx` 与 `packages/shared/src/chat/search-card-carousel.tsx`：结构化搜索/图片展示（以实际工具返回 cards 为输入）。
