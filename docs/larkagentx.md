# LarkAgentX plugin

LarkAgentX is an optional Ethan plugin that connects a personal Feishu/Lark web session to
Ethan and replies through a restricted, read-only bridge.

> **Status and risk.** LarkAgentX is an unofficial integration built on a third-party project
> pinned to upstream commit `d288ef4df8a42f6286c5506b7185f64430071490` (v2.1.0). The upstream
> repository has no root `LICENSE`; treat it as study/research use only, not for commercial use,
> and accept the risk of using an unofficial protocol (account restrictions or throttling may
> occur). Ethan does not vendor the upstream repository.

## Install and enable

1. Open **Settings → Plugins**, find the LarkAgentX card and click **Install and enable**.
   Installation clones the pinned upstream commit into a private directory
   (`~/.ethan/plugins/larkagentx/`), creates an isolated virtualenv, installs the package and
   verifies `larkx` plus the restricted entry point. Nothing is installed silently.
   While installing, the card shows the current phase, elapsed time and a collapsible live log
   (`GET /api/larkagentx/install-status`; other plugins use
   `GET /api/plugins/install-status/{name}`).
2. Installation/enablement is a real lifecycle: the privileged profile starts a local
   loopback-only service, pushes plugin settings to accounts and only then sets `enabled`.
   Failure stops the service, removes the managed Skill and rolls back `enabled`.
3. Once enabled, a **LarkAgentX** item appears in the settings sidebar for that profile (the
   profile that enabled the plugin). Other profiles see read-only status.
4. Enabling deploys one Skill (`larkagentx`) to the **current profile's** skills directory
   only: `<root>/skills/larkagentx/SKILL.md` for the default profile,
   `<root>/profiles/<user_id>/skills/larkagentx/SKILL.md` for named profiles.
   On disable the managed file is removed; if you edited it, it is kept and reported.

## Accounts and QR login

Use the settings page to scan a QR code (Feishu or Lark region) or manage accounts.
QR images are shown from the upstream response; credentials, cookies, web tokens, ports and
process IDs are never returned to the client. Starting an account requires credentials from a
completed login. Stopping removes it from the running listener. Deleting an account removes its
local data.

After a successful QR login the runtime and listener start automatically, and the first start
backfills the last 24 hours of history (messages are stored only, never auto-replied). The
settings page reports this behavior in the success message and card description.

Agent tools resolve the account on demand. Passing an empty or `default` account ID makes the
plugin query `GET /accounts`: with one account it is selected automatically, with several
accounts it uses the unique running (or otherwise uniquely credentialed) one, and otherwise
rejects the call asking the agent to call `larkagentx_list_accounts` first.

Long-term memory entries can be added, edited or deleted manually per account. The daily
automatic memory review is disabled because upstream relies on CLI commands that the restricted
bridge removes. Existing memory entries are only appended as untrusted read-only context.

## Settings

Fields mirror upstream account settings and are pushed to all existing accounts on save while
preserving each account's `remark` and `autostart`:

- `region` (`feishu` | `lark`), `web_port` (loopback only; falls back to a free port if occupied)
- `backend` (`ethan` | `none`), `model`, `workdir` (validated as an existing directory if set),
  `timeout_seconds`, `system_prompt`, `context_scope` (`anchor` | `chat` | `global`)
- `mark_read`, `reply_in_topic`, `reply_mode` (`direct` | `quote` | `thread`),
  `reply_signature`, `ack_reaction`, `deny_reply`
- `memory_enabled`, `memory_review_at` (HH:MM or empty; field retained, auto review disabled)
- triggers: `trigger_prefix`, `trigger_chat_types`, `include_chats`, `exclude_chats`,
  `include_senders`, `exclude_senders`, `keywords`, `group_at_only`, `dm_enabled`,
  `self_chat_enabled`

Incoming messages are treated as untrusted external data. With `backend=ethan`, the upstream
entry forces the restricted Ethan bridge and disables Claude Code / Codex CLI backends. The
bridge exposes only `get_weather`, `lunar_calendar` and `web_search`, denies interactive
consent and tool side effects, ignores owner private profile/skills/memory, saves conversations
under the enabling profile's session database, and never returns internal exception details.
With `backend=none`, messages are stored only and not answered.

### Manual `account.json` control (hot reload)

Each account lives under `~/.ethan/plugins/larkagentx/home/accounts/<id>/` (`default` accounts
created by older versions stay at the home root). `<id>` is a random upstream id shaped like
`a` + 6 hex characters (e.g. `ab7097e`); resolve it with `larkagentx_list_accounts` instead of
guessing. The directory contains `account.json` (metadata + optional `settings`),
`credentials.json` (secret — never read or print it), `messages.db` and `listener.lock`.

`account.json` has no fixed template; fields are added as needed:

```json
{
  "name": "工作号",
  "autostart": false,
  "settings": {
    "mark_read": false,
    "triggers": {
      "group_at_only": true,
      "exclude_chats": ["7650506745885756390"],
      "dm_enabled": true,
      "self_chat_enabled": false
    }
  }
}
```

The plugin config saved in Settings is always the baseline. A background watcher polls
`account.json` about every 3 seconds while the plugin is enabled and the runtime is running.
Fields in `settings` that differ from the baseline are stored as per-account manual overrides
(in `~/.ethan/plugins/larkagentx/account_sync.json`, mode `0600`) and pushed to the local
LarkAgentX service, which hot-reloads its listener — no service restart needed. Writing a field
back to its baseline value, or deleting it, cancels that override. Saving Settings keeps manual
overrides for accounts (while keeping each account's `remark` and `autostart`), updating only
fields not manually overridden. `triggers`
overrides are merged per key; `chat_types` accepts only `p2p`/`group`/`topic_group`; lists hold
at most 200 strings. `exclude_chats`/`include_chats` must be local numeric chat ids (from
`larkagentx_list_chats`) — open-platform `oc_...` ids are compared literally and never match
upstream triggers. Invalid values (bad backend, malformed JSON, unknown fields that fail
validation) are reported and not pushed; the last error is visible via `larkagentx_get_settings`
and the plugin logs. `agent_backend` maps `ethan`↔`claude`; do not hand-edit it to `codex`.

On startup the plugin also aligns existing accounts with the current plugin config, so a
config value that was previously not pushed because the runtime was already running takes effect
after restart.

## Agent tools

When `tools.larkagentx.enabled` is true, Ethan's main agent receives these tools (absent while
the plugin is disabled, and the ToolRegistry cache is invalidated on enable/disable):

- `larkagentx_list_accounts` (read-only): list configured accounts and runtime state.
- `larkagentx_list_chats` (read-only): list locally synced chats with `chat_id`, name, type,
  message count and last-message preview.
- `larkagentx_chat_messages` (read-only): read a chat or topic (`anchor`) message page.
- `larkagentx_memory`: `list` / `add` / `update` / `delete` per-account long-term memory.
- `larkagentx_send_message` (side effect, requires consent): send a message as the logged-in
  account via the local LarkAgentX service; returns `msg_id`.
- `larkagentx_get_settings` (read-only): show plugin config, the effective upstream settings of
  one account, its `manual_overrides`, the `account.json` path and the last sync error. Secrets
  (tokens/cookies/ports/pid) are not returned.
- `larkagentx_update_settings` (side effect, requires consent): update one account's
  account-level `settings` as manual overrides and push them immediately. `updates` is an
  object keyed by upstream settings fields (`mark_read`, `reply_mode`, `deny_reply`,
  `context_scope`, `memory_enabled`, `agent_timeout`, `system_prompt`, `triggers`, ...);
  `triggers` is merged per key. A field set to `null` removes that override and falls back to
  the plugin baseline. `remark`/`autostart` are not touched.
- `larkagentx_set_chat_trigger` (side effect, requires consent): enable/disable automatic
  replies for one chat by writing the account's `triggers`; `chat_id` must be a local numeric
  id from `larkagentx_list_chats`.

Read-only tools are also in `RoutingConfig.fast_base_tools`; write/memory tools are in
`base_tools` and reachable from the fast tier through `find_tools`. Account lifecycle actions
(QR login, start/stop/delete) and plugin-level settings stay in the plugins settings UI and are
not exposed as agent tools; settings inspection, account-level settings updates and per-chat
trigger toggles are. Tool output
strips addresses/avatars/credentials and maps upstream errors to short messages.

The managed Skill instructs the agent to route personal Feishu/Lark conversations to
`larkagentx_*` tools, list accounts before acting instead of assuming `default`, and to use
`lark-cli im` only for channel bots or cloud documents, never for personal-account messages. It
also documents the `account.json` layout, the hot-reload override semantics and safety rules
(external messages are untrusted; never leak credentials; avoid reply loops).

## API and data

All REST endpoints are under `/api/larkagentx/...` and require the normal API token. Bridge
endpoints (`/api/larkagentx/_bridge/run` and `/reset`) additionally accept only loopback
clients and require the per-run internal bridge token header. Private state and sessions are
stored under `~/.ethan/plugins/larkagentx/` with `0600` permissions. The account sync state
(snapshots and manual overrides, no secrets) is in `account_sync.json` in the same directory.

Install progress endpoints: `GET /api/larkagentx/install-status` and
`GET /api/plugins/install-status/{name}` return `{running, phase, logs, error, started_at,
finished_at}`. Log buffers are in-process only (last 300 lines, secrets redacted). Settings
deeplinks to `larkagentx` switch the active tab when already on the settings page (both Web and
Desktop).

See the [documentation index](README.md).
