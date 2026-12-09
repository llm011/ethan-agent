# Ethan iOS (Flutter)

The current runnable iOS client is **Flutter/Dart**, with its own REST + SSE implementation. It mirrors Ethan's mobile information architecture but is not a SwiftUI app and does not currently consume the Android KMP runtime. KMP iOS targets/bridges in [app/android/shared](../android/shared/build.gradle.kts) are separate migration groundwork, not proof of integration.

## Toolchain and commands

Use macOS with Xcode and its iOS SDK/simulator runtime, CocoaPods, and a Flutter SDK compatible with the [pubspec](pubspec.yaml) Dart constraint (`>=3.3.0 <4.0.0`). The checked-in Runner project declares iOS deployment target **13.0**; `ios/Podfile` has its global platform line commented out. Installed Flutter/plugins can require a newer target, so resolve toolchain compatibility rather than treating 13.0 as a tested guarantee.

From the repository root/worktree:

```bash
cd app/ios
flutter doctor -v
flutter pub get
flutter analyze
flutter test
flutter devices
flutter run -d <device-id>  # use an actual simulator/device ID from flutter devices
# Xcode workspace, after dependencies have been generated:
open ios/Runner.xcworkspace
```

`flutter run -d ios` is not a reliable universal device selector. For simulator-only packaging use `flutter build ios --simulator`; physical-device builds require suitable signing/team configuration. Run `pod install` from `app/ios/ios` if CocoaPods needs regeneration, after `flutter pub get`. These are instructions, **not commands executed in this audit**; no device build/install or user app access was performed.

## Backend and login behavior

Connect to an existing Ethan backend when available. For worktree development only, choose an unused port between 8901–8999; from the repository root, for example after confirming 8987 is unused:

```bash
ETHAN_NO_WATCHDOG=1 uv run ethan serve --host 0.0.0.0 --port 8987
```

Keep the environment switch to avoid resident watchdog/PID conflicts. Restrict the LAN/firewall and use HTTPS for remote access. The default resident backend port remains 8900.

- iOS simulator on the backend's Mac: `http://127.0.0.1:8987`
- Physical iPhone: the backend's LAN address, e.g. `http://192.168.1.100:8987`; `127.0.0.1` on a phone refers to the phone itself.
- Use port 8900 instead for an existing default-port backend.

Enter the server origin and a real access token from the active `network.auth_token` (normally `~/.ethan/config.yaml`) or configured `users[].web_token`. [ApiConfig](lib/models/app_models.dart) normalizes origin/API URLs; [API client](lib/data/api_client.dart) appends `/api` and uses Bearer authentication. Backend references: [config](../../ethan/core/config.py), [auth endpoint](../../ethan/interface/routers/sessions.py), [token dependency](../../ethan/interface/routers/deps.py). Swagger: `<server-origin>/api/swagger`.

[App startup/login](lib/app.dart) restores saved URL/token and theme from [shared_preferences](lib/data/config_store.dart); **it does not always reopen the login screen or reauthenticate saved config**. On a fresh login, [LoginScreen](lib/screens/login_screen.dart) currently prefills localhost and `mock-token`. That token bypasses only the initial health/auth calls; all business calls still reach the configured backend and may fail. For non-mock login, health/auth are attempted, but caught errors are advisory: the config is saved and the shell opens with a connection warning. Entering the shell therefore does **not** prove successful authentication. `shared_preferences` is local persistence, not secure token storage.

Current [Info.plist](ios/Runner/Info.plist) permits arbitrary HTTP loads for self-hosted development; prefer HTTPS for real deployments.

## Source layout and implemented paths

- [lib/app.dart](lib/app.dart): startup, theme, shell and connection changes.
- [lib/data/api_client.dart](lib/data/api_client.dart), [API service](lib/services/api_service.dart), [repository](lib/data/ethan_repository.dart): Dart network/data implementation, independent of KMP.
- [chat sources](lib/screens/chat_screen.dart): session history, incremental SSE, Stop/Inject/resume and connection recovery, tool/user prompts, media cards, quote/share interactions.
- [sessions](lib/screens/sessions_screen.dart), [workspace screens](lib/screens/workspace_screens.dart), [more](lib/screens/more_screen.dart): session paging/search and business/settings screens.
- [test](test/): API/config/repository, paging, media, tool timeline and widget test sources; existence is not a passing-test claim.
- [Runner.xcodeproj](ios/Runner.xcodeproj/project.pbxproj): Flutter Xcode build scripts and CocoaPods, not KMP framework integration.

Android/iOS feature parity requires separate verification; API wrappers alone do not certify complete UI/native functionality. This audit read current tracked source/config only and did not start a server, run Flutter or perform device verification.
