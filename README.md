# Ethan Agent

On Web and Desktop, the sidebar list, the file preview panel and the conversation area (both its vertical scrollbar and the horizontal scrollbars of overflowing code blocks, tables and card carousels inside messages) hide their scrollbars while idle: the thumb appears while scrolling, stays for a short delay after scrolling stops, and then hides again. The scrollbar gutter is kept, so content does not shift, and scrolling still uses the native scrollbar (wheel, trackpad and keyboard are unaffected). Other scroll areas, such as settings and dialogs, keep their always-visible scrollbars. In the preview panel and conversation area the thumb also appears when the pointer rests on the scrollbar; in the sidebar it does not, because the resize handle covers that edge. HTML previews are the exception: they scroll inside a sandboxed iframe, which the outer rule does not reach, so their scrollbar is unchanged. Scrollbars outside the conversation (for example in reading mode or shared pages) are unchanged as well: the auto-hide only applies where an enclosing conversation container drives it.

On Web and Desktop, the expanded Markdown editor is capped at half the viewport height and scrolls internally. The sidebar's conversation list and navigation scroll independently of the server switcher and Settings at the bottom.

In the Web and Desktop chat composer, draft image thumbnails sit over the conversation without shrinking its visible area; the gaps show the conversation and let clicks reach controls underneath. Select a thumbnail to preview it, or use its remove button.

On Web and Desktop, the chat composer has a single outer focus indicator. In a running task’s supplemental input, Enter submits, Shift+Enter inserts a newline, and a failed submission leaves the draft intact. If the run ends before accepting it, recover the unsent text in the same tab and conversation without replacing the normal composer draft. If a private recovery key cannot be derived or tab storage is unavailable, copy the text before refreshing or leaving the page.

Web and Desktop can supplement a running native chat with static images and optional captions once its unproxied HTTPS OpenAI-compatible model with explicitly enabled vision returns a complete stream. The images and captions are sent once to that active model, are not restored or replayed; a missing acknowledgement is shown as unknown, not as a failed delivery. Normal model replies and tool output still use the conversation history.

People KB gains a source-agnostic work-event write entry (`people_event_write`): it defaults to a small read-only preview, gates writes behind the explicit `team.yaml` roster or same-turn named consent, files events by event-time quarter, merges multi-source duplicates while keeping corrections separate, and is idempotent via stable event keys / content fingerprints. It does not depend on Feishu tasks or any monitor. See [people event rules](docs/knowledge.md#人物工作事件通用写入people_event_write).

Saving a config field back to its default value now persists. Previously the change was dropped, so removing a config-based plugin (or reverting any setting) appeared to succeed while the old value stayed on disk. See [config save semantics](docs/config-save.md).

Plugin management can remove preset skills (including companion-listen) using the existing skill-deletion state, preventing built-in skills from being restored on restart. Web/Desktop operation feedback uses toast notifications. See [plugin removal](docs/plugin-removal.md).

The Web/Desktop memory page's companion tab follows the companion-listen plugin state and uses the unified 陪伴倾听 label. When the people-kb plugin is enabled, the knowledge tree groups people profiles (path `people/` or matching tags) under a 名片知识库 category without moving files. See [knowledge UI](docs/knowledge.md#http-与双端-ui).

A personal AI agent for persistent use on your own hardware: native or external execution kernels, tools and skills, local memory and knowledge, scheduled work, and Web/Desktop/mobile/chat interfaces.

Local knowledge_search defaults to keyword retrieval; title fields and bounded adjacent-evidence reranking improve lexical navigation. See [recall evaluation and limits](docs/knowledge-recall.md). Cold-query optimization adds lightweight covering indexes and a path/ordinal index so metadata scans and adjacent evidence reads avoid repeatedly touching large document/chunk rows. Existing databases pay a one-time index build; see [cold-query experiments](docs/knowledge-cold-search.md). Existing local indexes can serve committed read-only snapshots while keyword sync runs in the background; tool/API responses expose refresh or failure state. First empty-index bootstrap and strict knowledge_read remain synchronous. Keyword sync commits in bounded batches with cross-process locking, safe resumption after interruption, and no purge from incomplete scans; see [async index sync](docs/knowledge-async-sync.md).

[![PyPI](https://img.shields.io/pypi/v/ethan-agent)](https://pypi.org/project/ethan-agent/)
[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[中文说明](README_CN.md) · [Documentation index](docs/README.md) · [Architecture](docs/architecture.md)

> This README describes the repository implementation, not a guarantee that every optional backend is installed or that a particular client has been deployed. Historical plans and benchmark records are identified separately in the documentation index. Package versions come from `pyproject.toml`; release availability comes from GitHub/PyPI, not a manually maintained badge.

## Quick start

Python 3.12+ is required.

```bash
pip install ethan-agent
ethan setup
ethan                 # Interactive REPL
ethan -p "Explain this repository"
ethan serve           # Foreground API + bundled Web UI
```

The default server address is `0.0.0.0:8900`; use `http://localhost:8900` locally. Configure `server.host`/`server.port` or explicit CLI options for other deployments. `ETHAN_SERVER_HOST` and `ETHAN_SERVER_PORT` override the resolved address. Do not expose the service publicly without appropriate authentication and network controls.

```bash
ethan serve --host 127.0.0.1 --port 8900
ethan web token       # Display your local login token; do not publish it
```

For macOS background service management:

```bash
ethan server install
ethan server status
ethan server restart
ethan server stop
ethan server uninstall
```

`serve` runs the application; `server` manages its launchd installation. See [installation](docs/installation.md), [quick start](docs/quickstart.md), and [release/deployment](docs/release.md).

### Docker

Use the deployment files under [`deploy/`](deploy/) or the artifacts available in the release you select. The basic compose file and the SearXNG variant are distinct; the basic deployment does not imply a search service is running.

```bash
mkdir ethan-agent && cd ethan-agent
curl -o docker-compose.yml https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/docker-compose.yml
curl -o .env.example https://raw.githubusercontent.com/llm011/ethan-agent/main/deploy/.env.example
cp .env.example .env
# Configure your provider, network access and persistent data mount.
docker compose up -d
```

The published image is `ghcr.io/llm011/ethan-agent`. Validate credentials and mounts for your installation; do not run local and container servers against the same live session database. See [installation](docs/installation.md).

## Architecture and execution

- `ethan/interface/` provides CLI, API routers, channel adapters and streaming transport.
- `ethan/kernel/` selects native/external kernels and bridges supported external kernels to Ethan tools.
- `ethan/core/agent.py` is the native agent facade. `agent_loop.py` orchestrates the shared loop; generation, authorization, tool execution, loop control and context policies live in separate modules.
- `ethan/core/agent_factory.py` builds the tool registry; `ethan/tools/registry.py` executes tools. Tools can be activated on demand rather than all being broadcast in every request.
- `ethan/memory/`, `ethan/knowledge/` and `ethan/skills/` own different kinds of persistence and retrieval.
- `ethan/core/services/` and `ethan/scheduler/` implement background maintenance and scheduling.

Native `chat` and `stream_chat` share orchestration while preserving their transport policies. Tool calls, results and reasoning protocol history are distinct from the final assistant summary. Checkpoints preserve completed work; unknown side effects are not automatically replayed after interruption. When the model promises an immediate action ("I'll read/check/update now") but ends the turn without the tool call, the loop gives at most one targeted continuation nudge; if it still only promises, the message is persisted and shown as `incomplete` with a resume action rather than faking completion, stop, or a network drop. Streaming replay uses event/run identity rather than deleting repeated text. Hosted agent shells reject common commands that restart their own service; restart recovery explains interrupted runs instead of treating process shutdown as a network retry failure. A durable recovery queue and independent recovery worker can resume eligible interrupted runs after the server returns; uncertain side effects require confirmation, and user-stopped work is not automatically replayed. See [durable recovery](docs/durable-run-recovery.md).

On Web and Desktop, a tool’s purpose appears beside its name. Progress explicitly reported during new native runs appears in order at the bottom of the reply, even when the action list is collapsed or there is no final answer yet. Older records without an explicit report are not moved there. Longer reports show two selectable lines, with a button to expand the available text. Older process text stays in the tool details. New updates follow the conversation only while you’re at the bottom.

While a shell command is running, Web and Desktop can expand its tool card to watch the output so far; it is sanitized, sent only to clients allowed to view that session, and never stored or replayed verbatim. Web and Desktop reconnect when the chat stream stops delivering bytes. Returning to a running conversation resumes the reply without letting the old stream create a second bubble. Hosted agent shells also reject common commands that would stop their own run.

See [agent loop](docs/agent-loop.md), [wire history](docs/wire-transcripts.md), [checkpoints](docs/run-checkpoints.md), [startup recovery](docs/session-startup-recovery.md), and [stream replay](docs/chat-stream-replay.md).

### Kernels

| Kernel | Execution | Ethan tool bridge |
|---|---|---|
| `ethan` | Native loop | Native registry |
| `claude_code` | Claude CLI | MCP configuration |
| `dsh`, `opencode`, `antigravity` | External CLI through ACP | Session-scoped MCP servers |
| `codex`, `pi` | External CLI | Not implemented in these adapters |

Availability depends on the installed CLI and adapter capabilities. Tool sharing uses `/kernel-tools` and `defaults.kernel.share_tools` (`all`, `readonly`, `off`), with a denylist even for `all`. Context injection uses `defaults.kernel.inject_context` (`rules_profile`, `full`, `off`). The number of exposed tools is not a fixed API guarantee.

See [kernel architecture](docs/kernel-architecture.md), [ACP delegation](docs/acp.md), and [Ethan as an ACP server](docs/acp-server.md).

## Memory, knowledge and experience

These are related but not interchangeable:

| Component | Purpose |
|---|---|
| Session history and working context | Conversation messages, protocol history, summaries and runtime progress |
| Structured memory | User facts with evidence, admission rules, corrections, lifecycle and relevance-aware retrieval || Profile and procedures | Narrative profile and learned behavioral guidelines |
| Experience | Tool troubleshooting notes retrieved when relevant, not injected in full |
| Knowledge | Reference documents with independent indexing, chunk retrieval and stable evidence references |

Extraction normalizes new project slug formatting conservatively without stripping entity names or rewriting existing memories. Execution logs are discouraged while explicit long-term rules and genuine temporary decisions remain eligible; see [memory](docs/memory.md).

Native eligible owner sessions prepare a persisted, immutable first-turn memory snapshot as user data, separate from the system prompt. Later turns can explicitly recall relevant memory; this is not a fresh full-memory system injection on every turn. External kernel memory use follows its briefing/tool bridge, not automatically the native snapshot path.

Memory extraction proposes candidates; admission and evidence validation are code-controlled. Configurations, thresholds and exceptional paths are documented in [memory](docs/memory.md), not collapsed into a promise that all facts will always be recalled. Nightly consolidation, stored insights and active-memory recall are separate mechanisms.

Nightly consolidation fixes its target date when the run is scheduled and runs in idempotent stages, so a retry does not repeat completed work. The regular heartbeat also backfills missed days within a bounded window. A final read-only pass reports suspected duplicates, updates backed by correction evidence, and conflicts among active memories; it never merges, deletes or marks a memory stale, and it does not judge by age.

Read [session memory](docs/session-memory.md), [memory](docs/memory.md), [experience](docs/experience.md), [knowledge](docs/knowledge.md), and [knowledge ranking](docs/knowledge-ranking.md). Historical memory redesign notes remain under [`docs/memory/`](docs/memory/).

## Tools, skills and routing

Tools cover file/shell operations, search, knowledge, memory, plans, scheduling, browser control, document delivery and optional integrations. Registration depends on toolset, channel, mode, dependencies and configuration; see [tools](docs/tools.md) for the current names and contracts.

- Directory skills use `<name>/SKILL.md` with frontmatter. Legacy single-file skills are also supported.
- Keyword and semantic matching, mode/channel filters and activation affect which skills/tools enter a request.
- `fast`/`full` are routing decisions, not guaranteed latency targets. Uncertain signals remain conservative.
- Large prose results may be compressed. `no_compress` protects outputs whose IDs, refs or structured data must be reused verbatim.
- Tool permission checks and kernel/channel guards remain separate from routing and presentation.

See [skills](docs/skills.md), [routing](docs/routing.md), [semantic router](docs/semantic-router.md), [modes](docs/modes.md), and [execution harness](docs/execution-harness.md).

## Interfaces and background work

- **Web:** Next.js UI backed by the API; production serves built static assets.
- **Desktop:** Vite/React/Tauri client sharing business components, not the same frontend build as Web.
- **Design system:** Shared Web/Desktop primitives are progressively adapting to [`@llm011/prism-ui`](https://www.npmjs.com/package/@llm011/prism-ui) 0.3.1 while preserving Ethan variant, theme and accessibility contracts; migration is incremental and does not replace every native control. Input and textarea keep native form, reset and IME semantics; avatar primitives keep sizing and fallback semantics; Checkbox, Switch, Select, Badge, Card, Separator, Alert, RadioGroup, ConfirmDialog (AlertDialog) and Progress, Spinner and the docs Table shell are now wired to Prism while preserving Ethan variant, dialog and native form/reset contracts; all business call sites of native `<input type="checkbox">` and hand-drawn `role="switch"` toggles have been migrated to the shared Checkbox/Switch primitives; native `<button>` elements in chat, sidebar, session management and knowledge views have been migrated to the shared Button primitive, and a new shared `RadioGroup` primitive (`@ethan/shared/ui/radio-group`, backed by Prism 0.3.1's RadioGroup with a segmented-button variant) replaces hand-rolled `role="radiogroup"` controls while the remaining native `<button>`s on the schedule, agenda and settings pages now use the shared Button (see [Prism migration](docs/prism-ui-migration.md) for Select grouping, positioning notes, the remaining exceptions, and why Popover/Sheet/Command remain on Ethan adapters while Tooltip and DropdownMenu are on Prism 0.3.1).
- **Multi-server connections:** Web/Desktop sidebar and the Android drawer/Servers screen manage multiple named Ethan endpoints with per-profile tokens. A candidate endpoint is verified with `POST /api/auth` before saving; switching clears server-scoped caches/drafts and restarts/reloads the client so no state leaks between servers. The legacy single URL/token is migrated into a `default` profile on first run.
- **Android/iOS:** Native client implementations; source changes do not imply a new installed binary or device validation.
- **Feishu/Lark:** `lark-cli` event consumption with SDK message sending. Execution cards show each tool call as a live step appended via CardKit, with expanded plans, collapsible details and terminal status; the final answer is sent as a plain Markdown/post message after the stream finishes, with a plain post fallback. Tool detail rendering reuses the original parser.
- **WeChat:** iLink adapter; Web/Desktop settings show login status and can enable/disable the channel, while QR login is started from the terminal (`ethan channel add wechat` / `ethan wechat login`).
- **CLI/ACP:** REPL and stdio integration. Sessions coming from Orca over ACP are tagged `source=orca`, and the channel filter in the Web/Desktop session list has an "ACP / Orca" group covering `acp`/`orca`/`pi_bridge`/`orca-pi` (historical rows included).
- **Pi compatibility bridge (`ethan-pi`):** Dedicated console entry (`ethan/pi_bridge/`) that speaks Pi's CLI flags, v3 `.jsonl` sessions, and `--mode rpc` JSON-lines protocol, so Pi-compatible clients such as Orca can use Ethan (via the `pi` command override) without code changes. It supports positional prompts, interactive terminal chat, `--session` resume, and Pi session storage under `~/.pi/agent/sessions/` (or `PI_CODING_AGENT_DIR`). Run `pip install -e .` to get the `ethan-pi` script; `ethan-pi --version` reports a Pi-compatible version (`1.5.2`) for Orca's version probe. The regular `ethan` CLI is unchanged. See [Pi bridge](docs/pi-bridge.md) and `docs/interface.md`.
- **Session archive browsing:** In the Web/Desktop All Sessions footer, pagination stays centered and “Load archived sessions” sits at the right when both fit. Controls wrap when needed, and archive status updates do not move the controls. In very short windows, the footer itself can scroll. Read-only browsing and cross-archive search are documented in the [interface guide](docs/interface.md).

Agenda on Web/Desktop supports ordered multi-tags, project-colored reminders, tag filtering and batch creation with descriptions. Each reminder can select desktop notifications, Feishu messages, or both; notification delivery is separate from task completion. The built-in `agenda` skill guides screenshot/checklist extraction and a single `agenda_add(events=[...])` batch call, with ambiguous times clarified first. Batch selection and completion-status controls sit in each row's trailing action area so titles stay aligned to the card content edge. See [Agenda usage and requirements](docs/agenda.md).

Scheduled jobs, heartbeat maintenance, external event triggers and immediate background tasks have different lifecycles and controls. Defaults in source are not the same as a user's saved settings. Sleeping machines cannot execute scheduled work.

Web/Desktop schedules support creating/editing multiple labels and OR label filtering (work/life remain built-in labels). Paused tasks are hidden by default, with a “show paused” switch. Custom labels determine stable pale card colors, overriding the work/life base colors. See [schedule search and labels](docs/schedule-filter.md). Scheduled sessions show a task banner in the chat header that opens the full task detail dialog (view all fields, edit name/scene/tags/cron/content, pause/resume/trigger) and links back to the highlighted task in `/schedule?job=<id>`.

Schedules also support multiple cron time segments per task (union of `crons`, e.g. every 5 minutes by day and hourly at night); the Web/Desktop dialog adds rows with a “+”; segments must not overlap (shared firing times are rejected with a 400 and the dialog shows the conflict and disables saving); a single cron remains unchanged.

See [interface](docs/interface.md), [Lark cards](docs/lark-progress-cards.md), [scheduler](docs/scheduler.md), [heartbeat](docs/heartbeat.md), [background tasks](docs/background-tasks.md), and [event triggers](docs/event-triggers.md).

Optional plugins include **LarkAgentX**, which connects a personal Feishu/Lark web session to a restricted Ethan bridge. It installs a pinned upstream version into `~/.ethan/plugins/larkagentx/` (study/research only; upstream has no root LICENSE and uses an unofficial protocol), deploys a Skill only to the enabling profile, exposes settings in Web/Desktop after enablement, allows manual memory management, and never returns credentials, cookies, tokens, ports or PIDs. When enabled, the main agent also gets `larkagentx_*` tools to list accounts/chats, read messages, manage memory, inspect/update account settings, toggle per-chat triggers and send messages with consent. Settings can also be controlled by editing an account's `account.json` `settings` field; a watcher applies manual per-account overrides within about 3 seconds without restarting. See [LarkAgentX plugin](docs/larkagentx.md).

Optional **GitHub** integration reuses the local `gh` CLI login (no token stored in Ethan) to expose `github_notifications`, `github_prs` and `github_ci` read-only tools plus `github_sync_knowledge` to archive unread notifications and failed Actions into knowledge `work/github/`. Enable it from the Plugins page or `tools.github`; configure muted repositories and the failed-CI scope (`all`/`mine`/`off`). See [GitHub integration](docs/github-integration.md).

History chats can be imported into the knowledge base: the Knowledge page in Web and Desktop has an "Import history chats" button for filtering by date/source/mode, previewing candidates, selecting sessions and importing with progress. Imported conversations are stored under `conversations/<source>/` with an inline metadata marker so re-imports skip unchanged sessions and only overwrite updated ones on request; see [knowledge](docs/knowledge.md#历史对话导入) and the `knowledge_import_history` tool.

Browser control uses the Ethan extension and the server's WebSocket bridge to the real browser. Desktop control and optional TTS/ASR have their own runtime requirements. See [browser](docs/browser/overview.md), [computer-use bridge](docs/computer-use-bridge.md), [search](docs/web-search.md), and [TTS](docs/tts.md).

## Configuration and data

The default root is `~/.ethan`; `ETHAN_DATA_DIR` selects a different root. Config/provider settings and system templates are global. Named profiles use `profiles/<user_id>/` for their data; the empty/default profile uses the root directly. Not every satellite store is profile-local—consult the relevant module before assuming full isolation.

```text
<root>/
  config.yaml
  system/
  db/sessions.db
  db/memory.db
  memory/user_profile.md
  memory/playbook.json
  experience/
  knowledge/
  skills/
  uploads/
  profiles/<user_id>/...
```

`ethan/core/paths.py` is the primary path contract; older `sessions.db` and `memory/memory.db` layouts are migration sources, not current primary locations.

```yaml
server:
  host: 127.0.0.1
  port: 8900

defaults:
  model: your-model-id
  kernel:
    default: ""                  # Native; or an available kernel kind
    share_tools: all
    inject_context: rules_profile

tools:
  knowledge:
    backend: filesystem          # Other backends require their own configuration
```

For provider setup, use `ethan setup` or the provider/model commands. Do not put real secrets into examples, committed files or shared logs. See [secrets](docs/secrets.md) and [privacy](docs/privacy-policy.md).

### API

Application API routes generally have the `/api` prefix; `/v1/chat/completions`, `/v1/models`, `/v1/task-review`, `/mcp`, `/kernel-tools` and browser WebSocket paths are separate integration surfaces. OpenAI-compatible clients can use the same API key as `/v1/chat/completions` to discover configured model selectors that resolve back to the intended model with `GET /v1/models`. This list is neither a complete allowlist nor a guarantee of upstream availability. `/v1/task-review` is a read-only, tool-less, stateless review endpoint with its own key scope (`network.task_review_keys`), separate from completions keys. See [task review](docs/quickstart.md#task-reviewpost-v1task-review).

```text
GET  /api/health
POST /api/chat
GET  /api/sessions
GET  /api/memory/records
GET  /api/knowledge/search
GET  /api/schedule
```

Use the running service's `/docs` OpenAPI page for exact request schemas and enabled routes. This is different from the repository documentation site.

## Development and verification

```bash
git clone https://github.com/llm011/ethan-agent.git
cd ethan-agent
uv sync --group dev
ETHAN_NO_WATCHDOG=1 uv run pytest tests/ -q
uv run ruff check ethan tests
```

Use an isolated worktree/data directory for development. `ETHAN_NO_WATCHDOG=1` avoids production watchdog/PID management, but does not turn every test into a side-effect-free sandbox. Prefer targeted tests; repository-wide tests include optional integrations. Passing mocks or fixtures is not production acceptance.

```bash
pnpm install
pnpm build:web
pnpm build:desktop
# Production Web assets must be installed into ethan/web_dist, then restart the service.
# Native Desktop distribution requires a Tauri build; a backend restart does not rebuild it.
```

Web/Desktop business changes must be kept in sync. See [installation/development](docs/installation.md), [release](docs/release.md), and the repository's development instructions.

## Documentation

[Full index](docs/README.md) · [Per-file audit](docs/documentation-audit.md)

Current implementation documents are separate from historical plans, research and benchmark observations. Performance results are meaningful only with their original dataset, version and test environment; they are not general service-level guarantees.

## License

MIT for this repository. Optional dependencies and third-party material retain their own licenses; see [third-party notices](THIRD_PARTY_NOTICES.md).
