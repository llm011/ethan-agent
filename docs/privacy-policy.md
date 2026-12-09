# Privacy Policy — Ethan Browser Extension

**Policy scope: browser-extension source at audited HEAD (extension version 0.8.2; Ethan Agent 1.0.0b93).**

## Overview

Ethan Browser connects Chrome to an Ethan Agent server. The default server is local (`ws://localhost:8900/ws/browser`), but the server address is configurable. **Local connection does not mean all data stays on your device:** a remote server receives data remotely, and the Agent may send page text, screenshots, or conversation content to the AI providers and services you configure.

This policy describes the extension's code paths, not a guarantee about third-party providers, websites, or a separately configured server.

## What the extension does

The extension supports browser automation, page extraction, reading mode, highlighting, translation, knowledge saving, and tab management. It can act on a selected or agent-targeted tab, not only the currently active tab. Results travel to the configured Agent through WebSocket and authenticated HTTP requests.

## Permissions and purposes

| Permission | Purpose |
|---|---|
| `debugger` | Uses Chrome DevTools Protocol to inspect pages, capture screenshots, interact with elements, evaluate JavaScript, and monitor network activity when requested. |
| `tabs`, `tabGroups` | Reads tab URLs/titles and manages tabs and groups. |
| `storage` | Saves server settings, preferences, tab/session state, and caches locally. |
| `alarms`, `offscreen` | Keeps the connection alive and reconnects through an offscreen document. |
| `scripting` | Injects reading, selection, and tab-management interfaces into pages. |
| `contextMenus` | Provides page and selection actions from browser menus. |
| `notifications` | Displays extension notifications. |
| `clipboardWrite` | Copies content when requested. |
| `sessions` | Retrieves recently closed browser tabs/windows for tab search and restoration. |

Host permissions include **all HTTP and HTTPS sites**, as well as local HTTP/WebSocket addresses. Content scripts match HTTP/HTTPS pages. The extension is **not restricted to localhost** and can interact with external websites. It does not request the separate Chrome `history` permission; nevertheless tab metadata and recently closed sessions are processed for tab management.

## Local storage

`chrome.storage.local` stores more than a server URL and Token:

- Server URL, authentication Token, and client name.
- Preferences such as cookie-overlay handling, tab resting, and shortcuts.
- Saved browser-session/tab state and tab-open timestamps, potentially including URLs and titles.
- Cached Feishu document content used by reading features.

This storage is local to the Chrome profile, not `chrome.storage.sync`. It is not an encrypted vault. Remove extension data through Chrome's extension/profile controls when no longer needed; previously saved Agent-side content must be deleted separately.

## Data processed and transferred

Depending on the command or feature used, the extension processes page text, DOM/accessibility structure, screenshots, selections, highlights, tab URLs/titles/IDs, recently closed tab information, and network information captured through CDP.

- Browser-command results are sent to the configured Agent server.
- Reading annotations and content saved to knowledge are sent through HTTP APIs and may be persisted by the Agent.
- Translation, chat, or other AI features may cause the Agent to forward content to configured external model providers.
- Navigating or interacting with websites causes ordinary website requests; those sites apply their own privacy policies.

A plain `ws://` / `http://` connection is not encrypted in transit. Use a trusted local server, or secure `wss://` / `https://` transport for remote deployment. Only configure a server you trust: it receives your Token and may issue browser commands.

## Analytics and third parties

The audited extension code does not implement a dedicated analytics or advertising telemetry service. This is not a claim that no data ever leaves the device: configured Agent servers, AI providers, and websites may receive data as described above. Review their policies before processing sensitive pages or enabling broad automation.

## Policy changes and contact

This policy should be reviewed when permissions, storage, or data-transfer behavior changes. Current setup instructions: [Installation](installation.md). Questions: **https://github.com/llm011/ethan-agent/issues**.

Source references: `browser-extension/src/manifest.json`, `src/offscreen/offscreen.ts`, `src/popup/popup.js`, `src/background/chat-proxy.ts`, `src/background/reading-injector.ts`, and `src/background/session-store/`.
