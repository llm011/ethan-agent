# Ethan Android App

Native Android client for Ethan Agent, using the self-hosted backend's REST + SSE API.

- **Package**: `com.ethan.agent`; min SDK 26, compile/target SDK 35
- **Stack**: Kotlin 2.1.10 · Jetpack Compose · Material 3 · Koin · Ktor (Android OkHttp engine)
- **Version**: read at build time from the repository-root `pyproject.toml`

[PRD.md](PRD.md) describes product requirements; [TASKS](TASKS/README.md) and the [optimization report](OPTIMIZATION_REPORT.md) preserve historical plans with current implementation notes, not fresh test results.

## Build and check

Run from the repository root (a feature worktree for development):

```bash
cd app/android
export JAVA_HOME=$(/usr/libexec/java_home -v 17)  # macOS; use your JDK 17 path elsewhere
export ANDROID_HOME="$HOME/Library/Android/sdk"  # macOS; adjust for your SDK location
export PATH="$ANDROID_HOME/platform-tools:$PATH"
# Install SDK platform 35 and build-tools 35.0.0 through Android Studio/sdkmanager.
./gradlew :app:assembleDebug
./gradlew :app:lintDebug :app:testDebugUnitTest
```

APK: `app/build/outputs/apk/debug/app-debug.apk` relative to `app/android`.
Open `app/android` in Android Studio. The Gradle wrapper is checked in; do not run these commands from the repository root without changing directory. KMP source tests also live in `core/*/src/commonTest` and `shared/src/commonTest`; the app unit-test task is not a substitute for all shared tests.

For release: `./gradlew :app:assembleRelease`. Signing reads `ANDROID_STORE_FILE`, `ANDROID_STORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD` from the environment or `~/.gradle/gradle.properties`; without signing configuration the current build falls back to the debug key, not a production signing identity. See [CI configuration](../../.github/workflows/android.yml).

## Backend and connection

Use an existing Ethan backend where possible. Default port is 8900; the phone must reach the server, not its own `localhost`. For worktree testing, avoid the resident instance and use an unused port between 8901–8999. Example from the repository root, with 8987 first confirmed unused:

```bash
ETHAN_NO_WATCHDOG=1 uv run ethan serve --host 0.0.0.0 --port 8987
```

Keep `ETHAN_NO_WATCHDOG=1` for development; do not start another watchdog-managed instance. Binding all interfaces exposes the service to the local network; use a trusted network/firewall and HTTPS for remote access.

On the login screen, enter the **server origin**, without a required `/api` suffix:

- Android emulator → host: `http://10.0.2.2:8987`
- Physical phone → host LAN address: `http://192.168.1.100:8987`
- Existing default-port backend: use the same addresses with `8900`

Use the token from the active Ethan config's `network.auth_token` (default data directory `~/.ethan/config.yaml`), or the appropriate configured user `users[].web_token`. The app authenticates through `POST /api/auth`; subsequent requests use `Authorization: Bearer <token>`. [Backend config](../../ethan/core/config.py), [auth endpoint](../../ethan/interface/routers/sessions.py) and [auth dependency](../../ethan/interface/routers/deps.py) are the source of truth. Swagger is at `<server-origin>/api/swagger`.

### Multiple servers

The drawer's server row and Settings → Connection → **管理多个 Server 连接** open the Server connections screen. Each profile stores a name, origin and token in DataStore (`server_profiles_json` / `active_server_id`); the legacy single `server_url` + `auth_token` is seeded as a `default` profile on first run. Add/edit verifies the candidate with a one-shot 8 s client (`ConnectionVerifier` → `POST /api/auth`) before saving, so a wrong token is rejected without touching the active connection. Selecting another profile (or saving changed URL/token on the active one) synchronizes the Ktor caches, clears `LocalCache` and session drafts, and restarts the process so no ViewModel/SSE state leaks across servers. Renaming the active profile is save-only and does not restart. The same profile semantics live in `core/model` (`ServerProfiles`) with commonTest coverage, mirroring `packages/shared/src/lib/server-profiles.ts`.

Current Android [network security config](app/src/main/res/xml/network_security_config.xml) permits HTTP globally for self-hosted/LAN use; this is not an HTTPS security guarantee. Connection URL/token/theme are saved through DataStore.

## Current structure

```text
app/            Compose UI, MainActivity, native biometric/share/update adapters
core/model/     KMP models and utilities (src/commonMain + commonTest)
core/network/   KMP Ktor REST + SSE; Android OkHttp / iOS Darwin engines
core/datastore/ KMP DataStore config; platform-specific file locations
shared/         KMP Repository, JSON cache, ViewModels, Koin DI and platform hooks
```

The modules are registered in [settings.gradle.kts](settings.gradle.kts). `core/repository` has a source file but is not a registered module. Current Repository/ViewModels are in `shared/src/commonMain`, not the old `app/data` or `ui/*/*ViewModel.kt` paths. iOS targets/bridges exist in KMP, but the current [iOS app](../ios/README.md) is Flutter/Dart and does **not** consume this shared runtime.

## Implemented source paths

| Area | Current capability |
|------|--------------------|
| Navigation | Side drawer, sessions and business routes; not the historical four-bottom-tab shell |
| Chat | REST + SSE, Stop/Resume/Inject, queued sending, tool timeline, consent/user prompts, attachments, quotes, drafts, reading/share mode |
| Sessions | Search/category/source filters, rename/delete, regenerate title/summary, pinning/read status, polling |
| Memory | Facts / Insights / Procedures / Records; pagination, filtering, editing, confirmation, consolidation and summaries |
| Knowledge / Skills | CRUD/search; knowledge tag chips; skills grouping |
| Schedule / Agenda | Task create/trigger/pause/delete and timeline actions; agenda UI |
| Settings | Connection, providers/channels/prompts/profile/keys, Fast Rules/Tool Tiers, knowledge validation, kernel/voice, themes |
| Extra routes | Documentation, logs, background tasks, PPT preview and annotation management; route registration does not imply a More-screen entry |
| Native | Biometric app lock, system share intents, APK update/download/install, JSON file cache and cache clearing |

Do not infer full parity from route/API presence: the current PPT ViewModel passes an empty project path to `getDeck`, so successful deck loading is not certified. No FCM, Room or chat SSE foreground service is currently registered; the foreground service downloads APKs. Code blocks have copy/scroll but no syntax highlighting; Mermaid uses a CDN without bundled offline rendering. See per-track notes for remaining historical optional items.

This documentation audit checked tracked source and build declarations only; it did not run Gradle, start the backend, install the app, access a device or validate runtime behavior.
