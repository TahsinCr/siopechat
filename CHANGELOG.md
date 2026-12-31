# Changelog

All notable changes to SiopeChat are documented here.

The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/).
Release versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html);
Python distributions use the corresponding PEP 440 version (`1.6.2b0` for `v1.6.2-beta`).

## [Unreleased]

## [2.6.7] - 2026-12-31

### Added

- Add universal entity disambiguation, short-ID suffix resolution, and scoped flag filtering (`src/tui/commands/entities.py`) across `accounts`, `projects`, and `chats` completers and handlers:
  - Keep unique names plain; disambiguate same-name items across different accounts as `<name> -a:<account>`; disambiguate same-name items inside the same account with a minimal unique leaf-ID suffix (starting at 6 characters and extending automatically on collisions).
  - Resolve targets by exact full ID, exact name (case-insensitive), or ID tail suffix (minimum 4 characters, optional leading ellipsis stripped), and display an explicit ambiguity toast listing `-a:<account>` or short ID suffixes instead of silently picking the first match.
  - Match name, full ID, leaf ID suffix, account key, and account label while typing in completion pickers, and strip compound prefixes (`acct::proj::notebooks/...`) from picker detail lines.
- Register position-independent colon flags across `project-*` (`-wp:`, `-a:`, excluding `-np`/`-p:`), `chat-open`/`chat-delete` (`-np`, `-p:`, `-wp:`, `-a:`), `chat-move` (`-wp:`, `-a:`), and `account-*`/`sync` (`-wp:`), with automatic double-quoting via `format_flag_value` whenever a flag value contains whitespace or quotes.
- Add unit and slash-picker regression tests in `tests/test_universal_entity_resolution.py`.

### Fixed

- Upgrade `siopechat-backend` dependency to `>=2.0.6,<3` (bundling `webai-provider 3.3.4`), clamping ChatGPT list page requests to `limit=50` so `/sync` no longer fails with HTTP 422 and properly fetches all projects and project chats (including `project_only` workspaces). Assert `siopechat_backend.__version__ >= (2, 0, 6)` in `.github/workflows/release.yml`. This also pulls in nested `gizmo.memory_scope` / `gizmo.gizmo.memory_scope` flattening and the 60-second `projects.list(sync=True)` sync budget.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.7`.
- Fix `/sync` ignoring `-wp:<provider>` flags; parse `-wp:`, stop cleanly on ambiguous account labels, and sync matching enabled accounts when only `-wp:` is provided (`src/tui/commands/handlers/system.py`).
- Fix `resolve_account_key` silently discarding ambiguous duplicate account labels; emit explicit ambiguity toasts suggesting exact account keys instead of `-a:` and abort cleanly in account and schedule handlers (`src/tui/commands/handlers/_shared.py`, `account.py`, `schedule.py`).
- Fix `format_ambiguous_message` emitting duplicate `-a:<account>` hints when two matches have different names in the same account, and fall back to full ID in `_minimal_unique_suffixes` when distinct IDs share an identical leaf tail (`src/tui/commands/entities.py`).
- Resolve cross-account projects consistently in `/project-rename`, `/project-instructions`, `/project-files`, `/project-attach`, and `/project-detach` by unifying them on `_resolve_project_with_flags(..., all_accounts=True)`.
- Deduplicate `-np`/`-p:` filtering across `/chat-open` and `/chat-delete` via `_filter_chats_by_project_flags` (`src/tui/commands/handlers/chat.py`).
- Fix `parse_multi_delete_queries` only skipping tokens that match registered flags in `COMMAND_FLAGS` so quoted names starting with `-` and unknown flags are no longer dropped (`src/tui/commands/handlers/_shared.py`).
- Prevent `/account-delete` from resetting panes bound to accounts whose deletion failed, and avoid hiding multiple accounts sharing an ambiguous label in the `/account-delete` completer.
- Preserve unclosed quoted flag values (e.g., `-a:"my work`) inside `split_arg_tail` so live flag value completion keeps working while typing spaces.

### Changed

- Deduplicate project/chat picker builders in `src/tui/commands/completer/chat_project.py`, scope filtering in `completer/tags.py`, `is_project_only` checks across completers/handlers, schedule card loading in `handlers/schedule.py`, and `UpdateInfo` construction in `updater.py`; drop unused `name_fn` from `format_ambiguous_message`.
- Remove duplicated test blocks in `tests/test_commands_and_selection.py` and `tests/test_composer_and_tags.py` and consolidate stubs in `tests/test_universal_entity_resolution.py`.
- Open the flag/value completion menu before argument completers only when typing bare `-`/`--` or a flag value prefix (`-a:`, `-wp:`, `-p:`, `-m:`, `-c:`), preserving live filtered picker results while typing flags before or after positional queries (e.g., `/chat-open Modelled -np`, `/chat-open Modelled -n`, `/chat-open -p:Remote`).
- Fix `matches_account_filter(..., fuzzy=False)` allowing unintended substring matches in exact mode, and replace `matches_project_filter` in chat handlers with `resolve_entities` so `-p:` supports full IDs, exact names, short ID suffixes, and `-a:`/`-wp:` scoping consistently.
- Ignore `-flag:...` tokens in `parse_multi_delete_queries` before enforcing strict quoting on multi-item deletes (`project-delete`, `chat-delete`, `account-delete`).

## [2.6.6] - 2026-12-27

### Fixed

- Upgrade `siopechat-backend` dependency to `>=2.0.4,<3` (bundling `webai-provider 3.3.2`), fixing `/auth login` hanging indefinitely after completing sign-in when a provider uses chunked session cookies (such as ChatGPT's `__Secure-next-auth.session-token.0`/`.1` or Claude's chunked `sessionKey`) or alternative cookie names (`__Secure-authjs.session-token`, Grok's `sso-rw`), plus post-login companion cookie settling, `--remote-allow-origins=*`, `Network.getAllCookies` fallback, graceful CDP `Browser.close`, and in-place credential refresh on `DuplicateSession`.
- Assert `siopechat_backend.__version__ >= 2.0.4` during Windows MSI staging and install/upgrade smoke tests in `.github/workflows/release.yml`.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.6` (SHA256 checksums will be refreshed once `v2.6.6` publishes).

## [2.6.5] - 2026-12-27

### Changed

- Upgrade `siopechat-backend` dependency to `>=2.0.3,<3`, pulling in the removed 10-second client RPC timeout for interactive `/auth login` and `wait_research`, the 10-minute daemon login default (`600_000 ms`), the extended 60-second RPC timeout for slower sync/browser/download/transcription calls (`projects.sync`, `accounts.auth_from_browser`, `accounts.verify`, `downloads.*`, `audio.transcribe`), and `--target` daemon binary discovery fallback.
- Assert `siopechat_backend.__version__ >= 2.0.3` during Windows MSI staging and install/upgrade smoke tests in `.github/workflows/release.yml`.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.5` (SHA256 checksums will be refreshed once `v2.6.5` publishes).

## [2.6.4] - 2026-12-27

### Fixed

- Relocate `siopechat-daemon.exe` from `--target` `bin/`/`Scripts/` into `runtime\Lib\site-packages\siopechat_backend\siopechat-daemon.exe` in `.github/workflows/release.yml` so `find_daemon_binary()` always resolves the bundled daemon inside the Windows MSI instead of failing with `FileNotFoundError: [WinError 2]` on startup.
- Extend Windows MSI staging and install/upgrade smoke tests to assert `find_daemon_binary()` points to an existing file and actually spawn and query `siopechat-daemon.exe --mock` over a Windows Named Pipe before releasing.

### Changed

- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.4` (SHA256 checksums will be refreshed once `v2.6.4` publishes).

## [2.6.3] - 2026-12-27

### Changed

- Upgrade the Windows x64 MSI embeddable runtime from Python 3.12.10 to Python 3.13.17 (`python-3.13.17-embed-amd64.zip`, SHA256-verified, `python313._pth`) so `python.exe` has a strictly higher PE file version than both v2.6.1 (CPython 3.12.16) and v2.6.2 (Python 3.12.10).
- Set explicit `Schedule="afterInstallValidate"` on `<MajorUpgrade>` in `siopechat.wxs`.
- Add end-to-end Windows MSI smoke tests in `.github/workflows/release.yml` covering fresh install, `v2.6.1` `MajorUpgrade`, `v2.6.2` self-update via `pending.json` + `apply_update.ps1` + `siopechat.cmd`, and sourceless `.pyc` resource checks (`mascot.bin`, `apply_msi_update.ps1`).
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.3` (SHA256 checksums will be refreshed once `v2.6.3` publishes).

### Added

- Add generic localized `yes` and `no` UI strings across all 24 language packs (`src/tui/lang/*.json`) so delete, autostart, and project-detail prompts do not reuse URL-opening confirmation labels.

### Fixed

- Close `open_confirm_picker` immediately upon pressing `Enter` before invoking `on_yes`/`on_no`, and mark options with `kind="yes"`/`kind="no"` (`src/tui/controllers/picker.py`).
- Use `t("yes")` / `t("no")` instead of URL-specific `confirm_yes` / `confirm_no` (`"Yes — open URL"` / `"Evet — bağlantıyı aç"`) in multi-delete confirmations (`src/tui/commands/handlers/_shared.py`), `/backend-autostart` confirmations (`src/tui/commands/handlers/schedule.py`), and `/project-details` (`src/tui/commands/handlers/project.py`).
- Open the model picker (`Ctrl+N`) instantaneously from cache (`prefer_cache=True`) and refresh changed entries silently in the background instead of blocking on remote catalog RPCs (`src/tui/controllers/picker.py`).
- Prevent `runtime\python.exe` from going missing after upgrading from v2.6.1 (3.12.16) to embeddable MSI builds (avoiding Windows Installer file-version downgrade with shared Component GUIDs) and keep `siopechat.cmd` byte-layout compatible across upgrades so `cmd.exe` does not jump to a shifted offset after `msiexec` replaces the batch file mid-execution.
- Replace `Get-FileHash` with .NET `System.Security.Cryptography.SHA256` and rename `$args` to `$msiArgs` in `src/tui/apply_msi_update.ps1` so Windows PowerShell 5.1 succeeds even when launched from PowerShell 7 (`PSModulePath` mismatch) and does not shadow the automatic `$args` variable.

## [2.6.2] - 2026-12-27

### Added

- Add `/project-details [project]` (sharing a rich scrollable card with `/project-info`) showing the project ID, account, memory scope, project-only flag, instructions, attached files, and all chats with total counts; falls back to the focused pane's project when set or opens a live project picker otherwise (`src/tui/commands/registry.py`, `src/tui/commands/handlers/project.py`, `src/tui/commands/completer/chat_project.py`).
- Add interactive panel swap target selection (`Ctrl+X s`) with visual source (`⇄`) and target (`◎`) border/header markers, arrow/Tab navigation skipping the source pane, `Enter` to confirm, `Esc` to cancel, and continued digit-index swapping (`src/tui/app.py`, `src/tui/controllers/actions.py`, `src/tui/widgets/workspace.py`, `src/tui/widgets/chat_pane.py`, `src/tui/widgets/chat_renderer.py`, `src/tui/theme.py`).
- Support strict quoted multi-delete across `/account-delete`, `/project-delete`, `/chat-delete`, `/schedule-delete`, and `/tag-remove`: single unquoted tokens remain allowed while 2+ tokens require quotes on every argument; delete pickers insert quoted values without trailing spaces or auto-execution (`PickerModel.no_trailing_space`), quote duplicate names by ID, exclude already-added items when `Space` re-opens the picker, prompt confirmation via `open_confirm_picker` for all account/project deletes, multi-deletes, and ambiguous duplicate-name matches, and emit localized summary toasts (`src/tui/commands/registry.py`, `src/tui/commands/handlers/_shared.py`, `src/tui/commands/completer/`).
- Add localized UI strings for panel swap, multi-delete confirmation/summaries, `/project-details`, and `/chat-sync` across all 24 language packs (`src/tui/lang/*.json`).
- Add `UxPolishFeaturesTests` unit tests covering multi-delete quoting/confirmation/completion, `/project-details`, `Ctrl+X s` panel swap navigation, `/chat-sync` localized toasts, and clean `/sidebar` descriptions (`tests/test_commands_v2_audit.py`).

### Changed

- Switch the Windows x64 MSI runtime in `.github/workflows/release.yml` to the official Python 3.12.10 Windows embeddable package (`python-3.12.10-embed-amd64.zip`, SHA256-verified) with sourceless legacy `.pyc` compilation for `site-packages` (removing `__pycache__` and sibling `.py` files), an end-to-end import/locale/theme smoke test, and payload file-count logging to shrink the installer and speed up Windows Installer extraction.
- Remove the `src/tui/assets/` package folder: move `mascot.bin` to `src/tui/mascot.bin`, extract the Windows MSI updater script from `src/tui/updater.py` into `src/tui/apply_msi_update.ps1`, and load both via `importlib.resources.files("tui")` (`pyproject.toml`, `setup.py`, `src/tui/mascot.py`, `src/tui/updater.py`).
- Remove `"animated"` / `"animasyonlu"` from the `/sidebar` command description across all 24 language packs.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.2` (SHA256 checksums will be refreshed once `v2.6.2` publishes).

### Fixed

- Re-export `quote_double` cleanly from `src/tui/commands/completer/core.py` for sibling completer modules.
- Pass `theme.warn` and use `bg_picker` in `_build_tcss_cached` (`src/tui/theme.py`) for panel swap source/target styles.
- Fall through to `backend.tags.delete(name)` on single-tag cache misses in `/tag-remove` before reporting `toast_delete_none_found` (`src/tui/commands/handlers/system.py`).
- Fix `toast_chat_sync_up_to_date` in `src/tui/lang/pt.json` so it no longer collides with `toast_chat_sync_updated`.
- Update the `/project-delete` missing-project assertion in `tests/test_commands_and_selection.py` to match the localized toast across all locales.

## [2.6.1] - 2026-12-27

### Added

- Support staged self-updates for the per-user Windows MSI installer via `/update` (`src/tui/updater.py`, `src/tui/commands/handlers/system.py`): downloads the release MSI from GitHub Releases into `%LOCALAPPDATA%\SiopeChat\updates`, verifies its official SHA256 digest before staging, and writes `pending.json` and `apply_update.ps1` so restarting `siopechat` installs silently (`msiexec /qn /norestart`) with clean console output before launching the new version.
- Add localized `auth_browser_not_found` guidance across all 24 languages for missing Chromium executables (`WP_BROWSER_BIN` / `ProfileDependencyError`).

### Changed

- Upgrade `siopechat-backend` dependency to `>=2.0.2,<3` (pulling in `webai-provider 3.3.1` with Windows Chromium discovery, shared cookie DB snapshotting, UTF-8/UTF-16 path handling, and dynamic loopback CDP port fixes) and rebuild the Windows x64 MSI against it.
- Prune unused Python runtime directories (`tcl`, `include`, `libs`, `Doc`, `Tools`, `Scripts`, `Lib/test`, `Lib/tkinter`, `Lib/idlelib`, `Lib/turtledemo`, `Lib/ensurepip`, `Lib/venv`, `Lib/lib2to3`, `Lib/pydoc_data`) and debug/Tk binaries (`*.pdb`, `tcl*.dll`, `tk*.dll`, `_tkinter.pyd`) and enable `CompressionLevel="high"` in `siopechat.wxs` and `.github/workflows/release.yml` to reduce MSI file count, download size, and installation time.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.1` (SHA256 checksums will be refreshed once `v2.6.1` publishes).

## [2.6.0] - 2026-12-26

### Added

- Migrate the TUI to the shared local Rust daemon (`siopechat-backend>=2.0.1,<3`) communicating over Unix Domain Sockets on Linux/macOS and Named Pipes on Windows, with client-side UI settings (`src/tui/tui_config.py`), one-time legacy config migration (`src/legacy_migrate.py`), a bottom-right `daemon` status indicator (`src/tui/widgets/status_bar.py`), and a `/version` command.
- Add background schedules (`/schedule`, `/schedule-list`, `/schedule-add`, `/schedule-edit`, `/schedule-enable`, `/schedule-disable`, `/schedule-delete`, `/schedule-missed`, and `/backend-autostart`) backed by the daemon scheduler, supporting friendly local-timezone positional syntax (`once`, `daily`, `weekdays`, `weekly`, `hourly`, relative durations, bare `YYYY-MM-DD`, and 5-field cron), multi-account `-c:` chat picker, `-nc`/`-tc` target flags, universal flag and choice completion (`src/tui/commands/flags.py`), a welcome-screen `/schedule` quick-action hint, and localized Markdown schedule cards across all 24 languages.
- Add client-side update checks (`src/tui/updater.py`) for both `siopechat` and `siopechat-backend` with a 24-hour atomic cache, and locale-aware date/time formatting (`src/tui/datetime_fmt.py`).
- Add `ACCOUNT_*` (`ACCOUNT_ADDED`, `ACCOUNT_UPDATED`, `ACCOUNT_REMOVED`, `ACCOUNT_AUTH_CHANGED`, `ACCOUNT_AUTH_REQUIRED`) and `UPDATE_AVAILABLE` broadcast event handling, plus `research_progress` and `verification_begin` stream event handling.
- Add `/search projects` (`SearchScope::Projects`), `/auth login` `profile_id` forwarding and completion, `/chat-move none` project unassignment, and capability-aware `/tool` completion.
- Add end-to-end integration tests against the real `siopechat-daemon --mock` binary (`tests/test_real_daemon_integration.py`) along with 46 regression, v2-contract, 24-locale parity, and performance-budget tests (`tests/test_commands_v2_audit.py`, `tests/test_core_controllers_and_stream.py`, `tests/test_render_perf.py`).
- Add a schedules showcase GIF (`assets/schedules.gif`) and section across `README.md`, `README-TR.md`, and `README-RU.md`.

### Changed

- Upgrade `siopechat-backend` dependency to `>=2.0.1,<3` (pulling in `webai-provider 3.3.0` and self-contained macOS static linkage) and `flowcoord` to `1.1.0`; refresh `uv.lock` and bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.6.0` (SHA256 checksums will be refreshed once `v2.6.0` publishes).
- Coalesce rapid full-text and thinking replacements during streaming while keeping the first and final updates visible.
- Optimize UI rendering and streaming hot paths (`src/tui/markdown/`, `src/tui/widgets/`, `src/tui/theme.py`, `src/tui/mascot.py`): add incremental top-level block caching and thread-local Markdown/Pygments caching (`7.2x`–`16.3x` faster streaming Markdown with 42/42 GFM parity), bounded FIFO `_turn_cache`, zero-allocation message snapshots with `_messages_version`, precomputed `TurnMinimap`/`ChatBodyView` strip caches (`29.4x`–`34.7x` faster paint/scroll), `bisect`-based turn navigation, deduplicated `ComposerWidget` highlight rebuilds, and cached `Theme.build_tcss` (`6.9x`) with bounded `_THEME_CACHE`.
- Optimize audio, shortcut, and startup hot paths (`src/tui/audio/capture.py`, `src/tui/shortcuts.py`, `src/tui/app.py`, `src/bootstrap.py`, `src/tui/controllers/session.py`): add an `audioop` C fast-path and integer-decimation pure-Python fallback for Python 3.13+ in `analyze_pcm16_frame` and `resample_pcm16_mono`, coalesce buffered `pre_roll` voice chunks into a single IPC frame, cache `ShortcutManager`/`normalize_key` (`28.8x`), parallelize `restore_session_layout`, bound `warmup_sounddevice` startup/shutdown waits, and trim redundant startup RPCs.
- Optimize slash and `@` completion (`src/tui/commands/`): cache grouped and ranked `eligible_models_for_pane` (`17.7x`), add early-exit `@chat:` completion (`9.1x`), speed up `/model ` (`3.5x`) and `/chat-open` (`2.3x`) pickers, cache command/flag specs, and deduplicate `expand_tags_for_send` RPCs.
- Remove dead code across TUI modules: `--prepare-accounts` CLI flag, stale `MANIFEST.in` excludes, `WorkspaceManager.swap_indices`, unused `effort_index:` branch in `ActionsController`, `ChatPaneView._frame_idx`, unused `InlinePicker` `hdr` allocation, unused `StatusBarWidget` `backend_version` signature, and orphan `toast_schedule_created` i18n key.
- Document upstream Gemini web transport behavior (retained non-browser `StreamGenerate`/`batchexecute` path, no headless browser bridge, occasional slower persistent turns and `code=1097` cookie-rotation errors) and update the ecosystem table across `README.md`, `README-TR.md`, and `README-RU.md`.

### Fixed

- Target the saved user message for `/edit` and the assistant response for `/retry`, restoring the previous turn on failure; preserve queued draft chat bindings across navigation; deduplicate `(ordinal, role)` entries in temporary chats; clean orphan `pending_u_` draft messages on stream errors.
- Handle `"error"`, `"rate_limited"`, and `"account_paused"` `StreamUpdate` events in `StreamController._on_update` with localized `toast_auth_expired` and `toast_stream_error` toasts across all 24 languages instead of silently stalling.
- Fix `format_tool_trace_line` argument order and `/research-start` → `/research start` toast in `StreamController`.
- Fix real backend v2 `ManagedAudioSession` compatibility (`RateLimitedError` handling, `AudioStreamEvent(kind="error")`, `finish()` returning `None` with bounded event wait and `voice_empty` toast, concurrent `start()`/`cancel()` cleanup, PortAudio initial sample-rate/channel setup before `stream.start()`, and non-blocking `executor.shutdown`).
- Refresh `_accounts_cache` after `SessionController.run_background_sync()` completes so live provider capabilities replace cold-start defaults, report partial manual sync failures, and fall back to `BroadcastEvent.data` for `account_key` and `chat_id`.
- Persist theme, `show_thinking`, and shortcuts cleanly across restarts (`tui_config`), fix `_shutdown_runtime` self-cancellation, guard `load_chat_into_pane` against rapid-switch races, use atomic off-loop `updater.py` cache writes, fix grouped chatmode `step_effort`, and fix `ShortcutManager.clear` return semantics.
- Fix `/pane-focus` and `/panel-move` completion `AttributeError` (`ctx.cmd` → `ctx.cmd_name`), `FLAG_WEB_PROVIDER.long_name`, `/schedule` Markdown card rendering, `/schedule-edit` kind and `_parse_when("once")` UTC RFC3339 conversion, `/attach-remove` with spaces in filenames, and active stream/task cancellation on `/chat-new`, `/chat-temp`, `/chat-delete`, and `/account-delete`.
- Fix CJK/emoji horizontal wrapping and truncation overflow, stale CSS/style caches on `ChatBodyView` and `TurnMinimap`, same-length message refresh detection in `RightSidebar`, and `NaN`/`±inf` guards in `sparkline` and `datetime_fmt`.
- Move misplaced top-level `model_switched_temporary` and `model_switched_project_only` keys under `ui` across all 24 locale packs (`src/tui/lang/*.json`), translate missing schedule/command/UI keys across all non-English locales (including `zh.json`), and add `"azerbaijani"` and `"turkmen"` locale extraction aliases.

## [2.5.3] - 2026-12-20

### Added

- Group same-version ChatGPT `chatmode` variants dynamically into a single main model entry (ordered efforts: `auto`, `instant`, `standard`, `extended`) and a separate `Mini` entry (efforts: `instant`, `thinking`), preserving models with their own effort lists or non-standard variants (e.g. `gpt-5-pro`).
- Label non-work-mode models with `(chatmode)` whenever an account mixes work-mode (`-wm`) and standard models (`format_model_title`).
- Sort the unified model picker (`Ctrl+N`) and `/model` completer globally across all providers in two tiers: latest versions first, older versions below (keeping only the single highest numeric version for ChatGPT `chatmode` in Tier 0, including temporary/project-only views).
- Add localized `model_switched_temporary` and `model_switched_project_only` notifications across all 24 language packs (`src/tui/lang/*.json`).

### Changed

- Upgrade `siopechat-backend` requirement to `>=1.4.2,<2` (bringing `webai-provider 3.2.5`, model context flags, project `memory_scope`, and ChatGPT retry `parent_message_id` resolution).
- Filter models in `eligible_models_for_pane` by provider-reported context flags (`supports_temporary` and `supports_project_only`).
- Automatically switch away from incompatible work-mode (`-wm`) models when entering temporary chats (`/chat-temp`) or project-only memory projects (`/project-chat-new`), defaulting to the Tier 0 compatible model (`instant` effort when available) with a brief localized toast notification (`ensure_compatible_model_for_pane`).
- Document the temporary ChatGPT `-wm` vs `chatmode` exception briefly under the model-picker section in `README.md`, `README-TR.md`, and `README-RU.md`.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.5.3` (SHA256 checksums will be refreshed once `v2.5.3` publishes).

## [2.5.2] - 2026-12-19

### Changed

- Upgrade `siopechat-backend` requirement to `>=1.4.1,<2` (pulling in `webai-provider[browser-auth]>=3.2.3,<4`).
  - **Architecture & dependencies (`webai-provider` 3.x):** Migrates the provider engine, transport, operation/stream pipeline, and browser cookie extraction to the unified C++20/C99 ABI core with the zero-thread A2 async reactor and native `webaiprovider-browser-auth` add-on, dropping the legacy pure-Python dependencies (`browser-cookie3`, `curl-cffi`, `lz4`, `pycryptodomex`, `pywin32`, `shadowcopy`, and `wmi`).
  - **Model catalogs:** Adds ChatGPT's unified work-mode endpoint (`GET /backend-api/tpp/models/?iim=false&include_icons=false`) with all 12 `-wm` models and 5 typed thinking efforts (`min`, `standard`, `extended`, `xhigh`, `max`) across static catalogs (21 total `ChatGPTModels`), and renames Gemini `56fdd199312815e2` from `HYDROGEN`/`gemini-hydrogen` to `HELIUM`/`gemini-helium` (`Gemini 4 Helium`).
- Update offline test fake `FakeAudioCollection` to `FakeAudio` (`AsyncAudio`) in `tests/fakes.py`.
- Add the provider & quota note to the scope-note section across `README.md`, `README-TR.md`, and `README-RU.md`.
- Bump packaging manifests (`siopechat.rb`, `PKGBUILD`, `winget.yaml`) to `2.5.2` with published `v2.5.2` SHA256 checksums.

### Fixed

- Inherit cross-platform runtime CA bundle discovery from `webai-provider 3.2.2+` (honors `SSL_CERT_FILE`, `CURL_CA_BUNDLE`, `SSL_CERT_DIR`, and native OS CA stores on Windows/macOS/Linux/Android), resolving `CURLE_SSL_CACERT_BADFILE` (error 77) in prebuilt wheels.
- Inherit `webai-provider 3.2.3` browser authentication fixes: RFC 6265 target-host cookie scoping and deduplication across Chromium SQLite, Firefox SQLite, and CDP (preventing sibling-subdomain `CookieMismatch` redirects on Gemini), browser-specific OS keyring lookup inferred from profile paths (fixing `brave-origin` decryption), `SHA256(host_key)` + printable ASCII validation on Chromium `v10`/`v11` cookies, and clean `WP_ERR_PROFILE_DECRYPTION` handling for `v20` App-Bound Encryption cookies (so `/auth login` guidance is shown).
- Inherit `siopechat-backend 1.4.1` `GeminiDeepResearchTool` import path fix (`webaiprovider.providers.gemini`).

### Notes

- **Provider & quota status:** ChatGPT and Claude consume unified/work-mode quota and share account usage limits; Gemini maintains a separate web quota.

## [2.5.1] - 2026-12-14

### Changed

- Rank only matching file suggestions and scan directories off the UI thread so large directories leave the composer responsive.
- Refactor audio capture and voice session/UI helpers for lower overhead and zero duplicate logic: avoid per-frame slice copies in `analyze_pcm16_frame()`, unify FFmpeg fallback command construction via `_ffmpeg_cmd()`, consolidate capture teardown and account ambiguity matching (`_pick_match()`), share `ComposerWidget._insert_normalized()` / `reset_input()`, fit streaming-bar partial transcripts accurately by terminal cell width (`_tail_fit()` / `_append_right_hint()`), and deduplicate voice autocomplete option builders via `_voice_account_options()`.
- Update `siopechat.rb`, `PKGBUILD`, and `winget.yaml` SHA256 checksums for `v2.5.0` and bump manifests to `2.5.1`.

### Fixed

- Prevent `#composer-top-rule`, `#composer-sigil`, `#composer-bottom-rule`, and initial chrome from intermittently disappearing on startup by isolating `LinuxDriver` ANSI output onto a private duplicated `stderr` file descriptor (immune to PortAudio/`sounddevice._initialize()` redirecting `fd 2` to `/dev/null`) and pre-warming `sounddevice` concurrently with `SiopeBackend.open()` before entering the alternate screen (`src/bootstrap.py`).
- Stream live partial transcription events in `VoiceController` as soon as `session.__aenter__()` finishes, refresh `StreamingBarWidget` immediately on live `partial_text` changes, and surface mid-recording downlink errors cleanly instead of waiting for `Enter`.
- Keep voice commands responsive during microphone setup and file transcription: coordinate capture/session cancellation with revision guards so cancelled dictation cannot restart capture or insert a late transcript, and release failed microphone streams before retrying.
- Keep a delayed catalog refresh from replacing suggestions for newer composer input.
- Handle Python 3.10 `asyncio.TimeoutError` cleanly during `/update` subprocess execution and clear `_update_task` once finished.
- Expand `tests/test_voice.py` and `tests/test_composer_and_tags.py` to cover real POSIX PTY `fd 2` redirection immunity, immediate partial streaming and downlink error surfacing, cancellation/late-transcript races, and non-blocking filesystem completion.

## [2.5.0] - 2026-12-13

### Added

- Add modular cross-platform voice dictation and transcription package (`src/tui/audio/`):
  - `capture.py`: `SoundDeviceCapture` (PortAudio `RawInputStream` with zero `numpy` dependency, dedicated per-session worker thread cleaned up on stop/cancel/error, startup `warmup_sounddevice()` preload, and automatic mono 16 kHz resampling when hardware rejects 16 kHz) plus `SubprocessCapture` fallback (`pw-record`, `parecord`, `arecord`, `ffmpeg`, `rec`), paired with pure-stdlib PCM16 RMS level & zero-crossing tone analysis (`analyze_pcm16_frame`, `AudioLevelMeter`).
  - `routing.py`: `resolve_voice_target` and `match_voice_account` defaulting `voice_account_key` and `voice_language` to `auto` (following the active chat account and forwarding `chat_id` context when matching) while letting users pin a specific STT account via `/voice-provider` (and cleanly omitting mismatched `chat_id`).
  - `controller.py`: `VoiceController` (`app.voice`) coordinating instant microphone start with a `pre_roll` buffer while `session.__aenter__()` connects in parallel, `AudioLimits` caching, parallel `finish()`/`capture.stop()`, recording duration limits, partial event previews, `Enter` cursor-exact insertion, `Esc` cancellation, and local audio file transcription (`/voice-file`).
- Add `/voice [account] [-lang:<code>]`, `/voice-provider [auto|account]`, `/voice-lang [auto|<code>]`, and `/voice-file <path> [account] [-lang:<code>]` slash commands with live inline autocomplete pickers, no-arg current-default toasts, and flag completion (`-lang:`).
- Add default `ctrl+h` shortcut to start/finish `/voice` dictation (`Enter` inserts transcript at `ComposerWidget.insert_at_cursor()` without touching surrounding text; `Esc` cancels), a vocal-tone-reactive 14-bar equalizer in `StreamingBarWidget`, and full natural translations across all 24 language packs (`src/tui/lang/*.json`).
- Add Azerbaijani (`az`, Azərbaycanca) and Turkmen (`tk`, Türkmençe) localization packs, expanding built-in UI and command-help coverage from 22 to 24 languages across `src/tui/lang/`, `README.md`, `README-TR.md`, and `README-RU.md`.
- Add offline voice unit and Textual integration tests (`tests/test_voice.py`) and fake audio collection/session doubles (`tests/fakes.py`).

### Changed

- Require `siopechat-backend>=1.4.0,<2` and `sounddevice>=0.5,<1` in `pyproject.toml`, include `tui.audio` in packaged modules, update `README.md`, `README-TR.md`, and `README-RU.md` for voice dictation, and reassign `ctrl+h` from backward word-deletion to `/voice` (`ctrl+backspace` and `alt+backspace` remain word-delete).
- Update `siopechat.rb`, `winget.yaml`, and `PKGBUILD` SHA256 checksums for `v2.4.2`.

### Fixed

- Prevent the composer `›` prompt sigil (`#composer-sigil`) from intermittently disappearing on height changes or clears by replacing direct `composer.styles.height = 1` writes with `composer.sync_height()` and `composer_sigil.refresh()`, refreshing `#composer-row` layout when composer height changes, and enforcing `min-width: 3` / `min-height: 1` / `content-align: left top` in `src/tui/theme.py`.

## [2.4.2] - 2026-12-09

### Added

- Add 12 natural-language localization packs (`it` Italian, `pl` Polish, `uk` Ukrainian, `id` Indonesian, `nl` Dutch, `vi` Vietnamese, `zh-tw` Traditional Chinese, `sv` Swedish, `cs` Czech, `ro` Romanian, `hu` Hungarian, `fi` Finnish), expanding built-in UI and command-help coverage from 10 to 22 languages with regional `zh-tw` / `zh_HK` / `zh_MO` / `zh-Hant` OS locale detection and base-language fallback.
- Add 7 terminal showcase GIFs (`welcome.gif`, `auth-and-model.gif`, `streaming-and-artifact.gif`, `projects-and-tags.gif`, `split-panes-and-filters.gif`, `themes-and-languages.gif`, `mcp-side-by-side-sync.gif`) and a refreshed `assets/social-preview.png` across `README.md`, `README-TR.md`, and `README-RU.md`.

### Changed

- Clarify in `README.md`, `README-TR.md`, and `README-RU.md` scope notes that available models, features, and usage limits depend on your web AI subscription and provider account tier.

- Require `siopechat-backend>=1.3.5,<2` (bringing active-text stopwatch `tokens_per_second`/`spark` metrics excluding thinking and tool pauses, incremental CJK token estimation, and `webai-provider>=2.2.3,<3` with Gemini's updated `otAQ7b` field 25 model policy parsing).
- Add a 15-minute job timeout (`timeout-minutes: 15`) and verbose test output (`-v`) to `.github/workflows/ci.yml` so hung runners surface the exact test and fail fast.
- Use incremental FIFO strip-cache eviction in `ChatBodyView`, avoid redundant cache resets on welcome animation ticks, and short-circuit `ComposerWidget.sync_height()` once the 4-line cap is reached.
- Memoize rendered Braille mascot frames in `src/tui/mascot.py` (`_render_mascot_frame`) so welcome-screen animation loops reuse cached `Rich.Text` lines across frames.
- Remove hardcoded locale codes from `src/tui/commands/registry.py` (`CommandDef("lang", is_picker=True)`) so `src/tui/lang/__init__.py` remains the single source of truth for locale discovery, and normalize case/underscore variants (e.g. `/lang zh-TW`, `/lang zh_TW`) in `_h_lang`.
- Reorganize `README.md`, `README-TR.md`, and `README-RU.md` Highlights to align 1-to-1 with each showcase GIF, expand `/auth login` and Windows `v20`/App-Bound Encryption guidance, move `Updates` under `Installation`, remove legacy static PNGs and `tools/generate_screenshots.py`, and update `siopechat.rb`, `PKGBUILD`, and `winget.yaml` for `v2.4.1`.

### Fixed

- Strip the leading `"4 "` prefix from Gemini model display titles (e.g. `"4 Hydrogen"` -> `"Hydrogen"`) in `CompletionCache` (`src/tui/commands/completer/core.py`).
- Surface provider errors in `_h_auth` (`src/tui/commands/handlers/account.py`) even when other providers succeed during multi-provider `/auth` imports, instead of silently dropping `errors`.
- Render proportional, full-history resampled throughput sparklines in `src/tui/theme.py` (`sparkline()`) instead of min-max stretching the final 8 samples, eliminating artificial `▁` cliffs on steady streams and preserving early/mid-stream trends across the response.
- Refresh `RightSidebar` when message metrics/sources/artifacts finalize or pending attachment names change, resolve provider icons from `account_key` when `pane.provider` is empty, and measure CJK label prefixes with `cell_len()` to avoid sidebar line overflow.
- Compute right-aligned hint and badge padding using `rich.cells.cell_len()` in `StreamingBarWidget`, `StatusBarWidget`, and `InlinePicker` so wide CJK strings never overflow narrow terminals, and skip redundant status/streaming bar repaints when display state is unchanged.
- Remove the default 10-item truncation in `/lang` and `/theme` inline autocomplete pickers (`limit=None` in `src/tui/commands/completer/account_system.py`) so all 22 languages and custom themes/locales are listed.
- Drain background `safe_sync_chat` tasks without busy-spinning on already-completed tasks whose done callbacks are queued in Python 3.14 (`_drain_bg_tasks` in `tests/test_commands_and_selection.py`), preventing Windows 3.14 CI hangs in `test_background_sync_project_info_and_live_ui_updates`.

## [2.4.1] - 2026-12-07

### Added

- Add reusable position-independent command flag infrastructure (`src/tui/commands/flags.py`) supporting flags before, after, or between query terms (including partial flag typing without dismissing live pickers), with `-np` (no project), `-p:<project>`, `-wp:<provider>`, and `-a:<account>` across `/chat-open`, `/project-chat-open`, all 10 language packs, and READMEs.
- Add `.github/FUNDING.yml`, `Sponsor` README badges, and 1280x640 GitHub social preview image (`assets/social-preview.png`).

### Changed

- Draw split-pane divider borders only between adjacent panes (removing the unused outer-left border on leftmost panes) and display the chat title header without pane index or active dot when a chat is open in single-pane mode.
- Require `siopechat-backend>=1.3.4,<2` (bringing cross-process storage coordination, Python 3.10 `total_changes` write-count fixes, live handle reuse, background `prepare()` race fixes, and `auth_from_browser` provider error isolation + rotated browser-profile deduplication).
- Update `siopechat.rb` to `2.4.0` with verified PyPI sdist SHA-256 checksum.
- Reuse preview lines while archived turns are formatted and reuse the Markdown rendering console within each rendering thread.

### Fixed

- Read from the OS system clipboard (`wl-paste`, `xclip`/`xsel`, `pbpaste`, PowerShell `Get-Clipboard -Raw`) on `Ctrl+V`/`Cmd+V` instead of only Textual's internal clipboard, normalize `\r\n`/`\r` line endings on paste, route unfocused `Ctrl+V` and bracketed `Paste` events (including on the welcome screen) straight to the composer, and copy composer selections reliably on `Ctrl+C`/`Cmd+C`.
- Migrate renamed legacy shortcut keys (`split-h`/`split-v`/`split`/`downloads`/`copy-chat`/`account-sync`/`copy-response`) in `ShortcutManager.from_settings_extra()`, prune removed or unknown action names, and persist the cleaned shortcut map on startup so stale entries never remain in user settings or evict valid defaults such as `ctrl+x h`, `ctrl+x v`, or `ctrl+r`.
- Cancel queued requests along with the running response when stopping a chat. Show the first text chunk immediately and preserve buffered text when an end event has no text of its own.
- Keep queued prompts and their replies in order when a draft becomes a persistent chat or a previous response is still being finalized.
- Keep deferred history rendering independent in each pane so opening a second conversation leaves the first pane's history rendering active.
- Save workspace layouts atomically and fall back to the default workspace when a saved layout is malformed.

## [2.4.0] - 2026-12-06

### Added

- Add `!new v{version}` welcome screen indicator in `theme.accent_bright` next to the current version and localized `toast_update_available` startup notifications across all 10 language packs (`check_update_on_startup` and `/update`).
- Add headless screenshot generator script (`tools/generate_screenshots.py`) and terminal screenshots under `assets/` (`welcome.png`, `split-3-panes.png`, `model-picker.png`, `streaming-speed.png`).
- Add 7 natural-language localization packs (`zh` Simplified Chinese, `es` Spanish, `de` German, `fr` French, `pt` Portuguese, `ja` Japanese, `ko` Korean) with full UI/command/placeholder parity against `en.json`, native labels in `locale_label()`, and `/lang` completions.
- Add `-np` (projectless chats) and `-p:<provider>` filter flags with localized picker title hints (`picker_chat_open_hint`, `picker_project_chat_open_hint`) to `/chat-open` and `/project-chat-open` (`-p:<provider>`).
- Add `/panel-move <index> [index2]` command and locked `ctrl+x s` interactive panel-swap mode (keeping the active pane highlighted until target selection or `Esc`), raise `MAX_PANES` from `9` to `10`, and switch panel indexing & `ctrl+x 0..9` focus shortcuts to 0-based numbering.
- Add right-aligned `prompt_expand` / `prompt_collapse` shortcut hints (`ctrl+r`) immediately below collapsible user prompts in `src/tui/markdown/blocks.py`.
- Add cross-platform OS locale auto-detection on first startup (`detect_system_locale` in `src/tui/lang/__init__.py` supporting Linux, macOS, and Windows), persisting the initial selection once (`language_initialized`) without overriding subsequent user choices.
- Add localized notifications (`toast_rate_limited`, `toast_rate_limited_retry`, `toast_chat_rate_limit`, `toast_prompt_too_long`, `toast_account_paused` in `en.json`, `tr.json`, and `ru.json`) for stream `RateLimited`, `ChatRateLimit`, `PromptTooLong`, and `AccountPaused` errors in `src/tui/controllers/stream.py`.

### Changed

- Remove unused `/settings` and `/general` commands and their picker menu in favor of direct `/theme`, `/lang`, `/thinking`, `/shortcut-edit`, and `/account-list` actions.
- Separate `collapse-prompts` (`ctrl+r`) and `thinking` (`ctrl+x r`) into independent toggles with dedicated shortcut hints, removing the combined `/details` action.
- Unify `/copy [response|prompt|think]` into a single command (removing `/copy-response`, `/copy-message`, and `/copy-think`).
- Unify `/sync` and `/sync [account]` into a single command (removing `/account-sync`), rename `/downloads` to `/download-list`, `/copy-chat` to `/chat-copy`, and `/split*` to `/panel-split*` (`/panel-split`, `/panel-split-h`, `/panel-split-v`), and remove the default `ctrl+x p` binding for `/project-list`.
- Update `siopechat.rb`, `PKGBUILD`, and `winget.yaml` package manifests to `2.3.0` with verified PyPI sdist and Windows MSI SHA-256 checksums.
- Rewrite `README.md`, `README-TR.md`, and `README-RU.md` with product-first structure, visual walkthroughs, SiopeChat ecosystem overview (`SiopeChat`, `SiopeChat Backend`, `SiopeChat MCP`), multi-account and `/tag-add` prompt template guides, and layered dependency details (`WebAI Provider` and `Flow` family).

### Fixed

- Preserve `-np` and `-p:<provider>` filter flags in `/chat-open` and `/project-chat-open` completion payloads and exclude them from `should_auto_execute_arg_payload` argument counting so duplicate titles across providers resolve accurately and two-step project chat selection does not auto-execute early.
- Exit turn selection mode automatically after executing `/copy` (matching `/edit` and `/branch`) instead of leaving `selected_turn_index` active.
- Drain all deferred off-thread turn precompute batches, reset `_defer_uncached_turns` on chat switch, render user prompts properly in deferred fallback, and wrap deferred lines to column width so replies/prompts are never clipped or left stuck without a scrollbar.

## [2.3.0] - 2026-12-05

### Added

- Add `/auth login <provider> [browser]` command flow opening a temporary Chromium profile via CDP (`webai-provider`) to bypass offline `v20` / App-Bound cookie encryption.
- Add localized `auth_v20_decrypt_failed` guidance in `en.json`, `tr.json`, and `ru.json` redirecting decryption/v20 failures directly to `/auth login <provider>`, plus localized `/account-update`, `/account-verify`, `/account-delete`, and `/account-sync` messages.
- Add localized `auth_profile_locked` guidance in `en.json`, `tr.json`, and `ru.json` instructing users to close the browser completely (including background and system tray processes) when Windows locks browser profile cookie files during `/auth` or `/account-verify`.

### Changed

- Require `siopechat-backend>=1.3.0,<2` (bringing `auth_with_login()`, `rename()`, `verify()`, SQLite schema v5 auth provenance, `webai-provider>=2.2.0,<3`, and pure-Python Firefox LZ4 decoding).
- Separate `/auth` and `/account-*` boundaries cleanly: rename `/account-auth` to `/account-verify` (checking session freshness and auto-refreshing via each account's stored method/browser/profile provenance) and `/account-remove` to `/account-delete`, narrow `/account-add` to manual JSON cookie import (removing `/account-cookies` and `/account-logout`), repurpose `/account-update <account> <new_name>` to account renaming, and require an explicit `<account>` argument for `/account-sync` (model/chat-list sync only, without syncing chat contents).
- Update `siopechat.rb`, `PKGBUILD`, and `winget.yaml` package manifests to `2.2.0` with verified PyPI sdist and Windows MSI SHA-256 checksums, and point `winget.yaml`'s `$schema` comment to the working Microsoft `winget-cli` raw schema URL.
- Update the welcome screen's no-accounts prompt (`no_accounts_hint` in `en.json`, `tr.json`, and `ru.json`) to recommend `/auth` first for automatic default-browser import while briefly showing optional `/auth [provider] [browser] [profile]` parameters.

### Fixed

- Resolve provider icon and color in `StatusBarWidget` and `StreamingBarWidget` from `account_key` (`<provider>:<label>`) whenever `pane.provider` is unset, and populate `pane.provider` in `SessionController.load_models_catalog()`, so the provider icon (e.g. ChatGPT `◎`) appears immediately instead of the fallback purple dot `●`.
- Stop pinning empty `()` model lists inside `CompletionCache.get_models()`, raise first-fetch model timeout from 6s to 15s, and trigger background model/chat-list sync automatically after `/auth`, `/auth login`, and `/account-add` so models are immediately available without restarting the app.

## [2.2.0] - 2026-12-05

### Changed

- Require `siopechat-backend>=1.2.0,<2` (bringing portable `.siopechat` path resolution, atomic downloads, Turkish/literal search, edit/retry turn ordering, project ownership validation, and sync failure propagation).

### Added

- Store built-in themes as extensible hex JSON packs (`#rrggbb`) under `src/tui/themes/*.json` (including `extra` metadata support for future theme pack sections and `config_dir/themes` user overrides).
- Support lazy dynamic discovery of custom themes (`config_dir/themes`) and language packs (`config_dir/lang`) via `available_theme_names()` and `available_locales()` without eagerly reading JSON contents.

### Fixed

- Omit the stray fallback provider dot (`●`) in `StatusBarWidget` when `provider`/`model` is empty, and backfill missing `provider` metadata in `sanitize_restored_panes()`.
- Complete missing UI and command-help keys in partial language packs from the English fallback bundle without failing, while validating JSON/schema format and displaying a toast notification (`lang_format_error` / `theme_format_error`) when a locale or theme pack is malformed.
- Keep Textual's extended keyboard input enabled on Linux so Shift+Enter inserts a newline in Konsole and other terminals that report it separately. Keep Enter for submission and Ctrl+J as the default newline fallback. Restore Ctrl shortcuts and macOS Command aliases across legacy and extended input encodings.
- Enable Textual's extended keyboard input when launching from a source checkout as well as from the installed command.
- Send system clipboard writes off the UI loop so copying long responses does not block input.
- Bind active streams in `StreamController` and `SiopeApp._pane_for_chat()` to their originating `chat_id` so switching a pane to another chat prevents old stream updates from rendering into the wrong chat.
- Clear live streamed text on empty `text_replace=""` updates instead of skipping empty strings.
- Use `asyncio.gather(asyncio.shield(prev_task), return_exceptions=True)` in `StreamManager.start_stream()` so cancelling a queued send aborts before invoking its stream factory.
- Respect `settings.auto_sync_chats` and `settings.check_updates_on_start` during `SessionController.startup_catalogs_and_sync()`.
- Set `SIOPECHAT_PORTABLE_ROOT` to the repository root in `siopechat.sh`, `siopechat.ps1`, and `siopechat.py` when `SIOPECHAT_PORTABLE` is enabled so portable data resolves under `.siopechat` regardless of working directory.
- Pass `highlight_cursor_line=False` to `TextArea.__init__()` in `ComposerWidget` only when supported by the installed Textual version.
- Kill and reap timed-out upgrade subprocesses on `TimeoutError` in `/update apply`.
- Allow the `github-release` workflow job to run when `publish` is skipped (`already_published == 'true'`) so release re-runs can still attach assets.
- Show sequential localized toast notifications in `/auth` as each provider connects or refreshes (`auth_scanning`, `auth_scanning_provider`, `auth_provider_connected`, `auth_provider_updated`, `auth_completed`, `auth_none_found`, `auth_failed`, `auth_unknown_provider` in `en.json`, `tr.json`, and `ru.json`).

### Removed

- Remove hardcoded `_FALLBACK_THEME`, `_AMETHYST_MASCOT`, and `_KNOWN_THEME_LABELS` dictionaries from `src/tui/theme.py`; theme labels and defaults are read dynamically from JSON theme packs.
- Remove the custom POSIX keyboard mode and Windows input monitor patches. Use Textual's terminal drivers on all platforms.

## [2.1.4] - 2026-12-04

### Added

- Support macOS `Command` (`super+<key>`) aliases alongside `Ctrl+<key>` for shortcuts, copy/paste/select-all, `Cmd+X` chords, and `Cmd+Enter` newline, and keep Kitty keyboard protocol enabled on macOS so `Shift+Enter` and `Command` shortcuts work in supported terminals.

### Fixed

- Harden Windows `win32.EventMonitor` input handling (`_win32_keys.py`) to restore `ESC` and `Ctrl+A..Z` bytes when `wVirtualKeyCode` / `dwControlKeyState` drops them and drain split CSI-u escape sequences (`[27;129u`, `[120;133u`, `[13;130u`) atomically.

## [2.1.3] - 2026-12-04

### Fixed

- Fix Windows `Esc` (`[27;129u`) and `Ctrl+X` Kitty/VT escape sequences being dropped when `NumLock`/`CapsLock`/`Ctrl` sets `dwControlKeyState` in Textual's `win32.EventMonitor`.
- Require `siopechat-backend>=1.1.3,<2` fixing `AccountsService.auth_from_browser()` (`AttributeError` on `_list_sync_accounts` / `_accounts_cache`).

## [2.1.2] - 2026-12-04

### Added

- Support optional `[profile]` selection and autocompletion in `/account-add <name> <provider> [browser] [profile]` and `/auth [provider] [browser] [profile]` (with `all` provider scanning across browser profiles without failing when at least one session is found).
- Refresh cached browser profiles in SQLite and memory during `/account-sync` while keeping startup zero-scan when the SQLite cache is already populated.

### Changed

- Require `siopechat-backend>=1.1.2,<2` for `browser_profiles` SQLite caching and multi-profile browser authentication.

## [2.1.1] - 2026-12-04

### Changed

- Require `siopechat-backend>=1.1.1,<2` (protecting open/streaming chats from sync pruning and preventing `FOREIGN KEY constraint failed` errors).

### Fixed

- Detect any installed Python 3.10+ interpreter in `siopechat.rb` (falling back to `python@3.10` only when missing) instead of hardcoding `python@3.12`.
- Remove the `uv` build dependency from `siopechat.rb` and use `python@3.12`'s built-in `venv` and `pip` so Homebrew installs do not trigger Rust/LLVM source builds on Intel Macs.

## [2.1.0] - 2026-12-04

### Added

- Add `/project-chat-new <project> [title]` (`Ctrl+P`) to start a new chat directly inside a project before sending the first message, and move `/chat-temp` to `Ctrl+X t`.

### Changed

- Update `siopechat-backend` dependency to `>=1.1.0,<2` (bringing `local_<uuid>` draft binding, WebAI remote-deleted chat pruning, and `webai-provider>=2.1.5` `gizmo_interaction` project chat creation).
- Split `SiopeApp`, slash command handlers, autocomplete builders, markdown rendering, and chat pane rendering into focused domain modules (`tui.controllers`, `tui.commands.handlers`, `tui.commands.completer`, `tui.markdown`, and `tui.widgets.chat_renderer`), and centralize pane lifecycle transitions on `PaneState`.
- Batch off-thread turn precomputation per pane, update theme/language views in place without rebuilding the workspace grid, route toast notifications through `_sync_chrome_only()`, prefer cached model lookups when switching effort or accounts, and remove the no-op `schedule_precreate_chat()` call from `/project-chat-new`.

### Fixed

- Include all refactored `tui.*` subpackages (`tui.commands.completer`, `tui.commands.handlers`, `tui.controllers`, `tui.markdown`) in `[tool.setuptools].packages` and add the `$schema` header to `winget.yaml`.
- Stop pre-mutating `_scroller.virtual_size` inside `ChatPaneView` before Textual's layout pass so `_scroll_update()` always runs, keeping the vertical scrollbar visible and scrollable when a chat grows beyond the viewport height.
- Fix windowed chat ordinal collisions on send, guard `evict()` against temporary `pane_*` keys and active pane streams, clean up unconfirmed `pending_u_` prompts on failed new-chat streams, allow double-`Esc` cancellation for all active streams, reset pane state when switching accounts, guard cold project caches in `handle_backend_event()`, reap clipboard subprocesses, and preserve `_follow_bottom` across grid rebuilds.
- Cancel active pane streams cleanly (by both `chat_id` and `pane_id`) before starting a new send, guard `StreamManager` against stale generation updates, refresh UI on stream errors, and handle `editing_turn_index` when `editing_ai_msg_id` is `None` so editing or cancelling (`Esc`) an unanswered turn never gets stuck.
- Clear `project_id` and `project_name` unconditionally on `/chat-new` (`Ctrl+T`) so creating a new chat after a project chat does not inherit the previous project.
- Support `Ctrl+Backspace` (including `\x08`, `ctrl+\x08`, `ctrl+\x7f`, and `ctrl+h` terminal sequences), `Alt+Backspace`, `Ctrl+Delete`, and `Alt+Delete` word deletion in the composer.
- Keep auto-scrolling to the bottom during streaming (including the first prompt in a new chat and large multi-line chunks) whenever the user has not manually scrolled up (`_follow_bottom` tracking in `ChatPaneView`).
- Rewrite `README.md`, `README-TR.md`, and `README-RU.md` for v2 split-pane features, shortcuts, `siopechat.sqlite3` paths, Homebrew/Winget/MSI/PyPI install instructions, dynamic PyPI badge, and v2 dependencies, removing the outdated v1 screenshot asset (`assets/siopechat.png`).
- Populate `v2.0.0` SHA-256 checksums in `winget.yaml`, `siopechat.rb`, and `PKGBUILD`.
- Fix `siopechat.ps1` on Windows to accept standalone local Python runtimes and fall back to system `python` / `python3` / `py -3` (3.10+) in `PATH` instead of failing when no local `.venv` exists.

## [2.0.0] - 2026-12-03

### Added

- Rebuild `main` from scratch on Textual (`textual>=3,<9`) backed by `siopechat-backend>=1.0.1,<2`, `flowcoord>=1.0.0,<2`, and `orjson>=3.10,<4`, preserving the legacy v1 (`prompt_toolkit`) codebase on the `v1` branch (`ed233b1`).
- Support up to 9 N-ary horizontal/vertical split panes with continuous T-junction borders, `Ctrl+X 1..9` and `Alt+Arrow` focus navigation, `Ctrl+B` scrollable right sidebar, 9 built-in themes, EN/TR/RU localization, and workspace restore on restart.
- Add `/chat-sync` for active-chat background sync, `/branch-split` to branch any turn into a side-by-side pane without interrupting active streams, and non-blocking `ctrl+s` selection, `/edit`, `/retry`, and `/branch` during active streams.
- Add clickable turn minimap, page scrolling, `/chat-top`, `/chat-bottom`, `/chat-prev`, `/chat-next`, `/chat-close`, interactive prompt editing, provider-scoped turn actions, and sidebar inspection for chat/turn details, sources, artifacts, token/duration metrics, activity sparklines, and compact tool summaries.
- Add project details, project-scoped chat pickers, cross-account global pickers, model/effort restore on chat reopen, composer input history, indentation, backtick arguments, highlighted `@tags`, and automatic multiline height.
- Add `tui.__version__` dynamic package versioning, background startup update checks, `/update` details card with `/update apply` self-upgrade (`uv_tool`, `pipx`, POSIX `pip`), CI/CodeQL + PyPI OIDC Trusted Publishing (`release.yml`), automated Windows x64 `.msi` builds (embedded standalone Python 3.12 + WiX v5 via `siopechat.wxs`), and root packaging definitions for AUR (`PKGBUILD`), Homebrew (`siopechat.rb`), and Winget (`winget.yaml`).

### Changed

- Depend directly on `siopechat-backend>=1.0.1,<2` (which manages `webai-provider>=2.1.4,<3`, `SQLite`, `FlowEvent`, `FlowPipeline`, `platformdirs`, `SIOPECHAT_*` OS/portable paths, and `SIOPECHAT_INSTALL_METHOD` update detection) and remove redundant direct `webai-provider` and `exceptiongroup` dependencies from `siopechat`.
- Optimize split/close, resize, sidebar toggle, and chat switching using `batch_update()`, `_layout_lock` serialization, viewport-windowed lazy turn rendering with scroll-triggered upgrades, adaptive ~45 ms stream pacing with preserved `tok/s` metrics, reuse of rendered prefix lines and mascot styles, and immediate cache cleanup (`_turn_cache`, `_last_turn_lines`) on chat switch or `/chat-close`.
- Render Markdown with syntax-highlighted code blocks, tables, nested/task lists, strikethrough, and interleaved thinking/answer blocks while preserving active prompt lines during live updates.
- Show local SQLite history immediately before model catalogs resolve, indicate archive/provider/branch loading states, and share/reuse completion catalogs across short and full pickers via backend events.

### Fixed

- Preserve Windows path separators in slash-command arguments (including UNC/network paths), add macOS (`pbcopy`) and Windows (`Set-Clipboard` / `clip`) clipboard fallbacks alongside Wayland/X11 selection copying, and keep Alt shortcuts from inserting stray characters.
- Remove unreliable `Ctrl+<n>` / `Alt+<n>` digit bindings and legacy control-code aliases in favor of universal `Ctrl+X 1..9` chorded pane focus, and fix `LanguageBundle.t()` keyword-argument collisions and localized shortcut conflict messages.
- Redraw same-length message/stream corrections, keep earlier loaded pages on history refresh, guard single-chat `sync_chat()` during background `/sync`, prevent nested split containers from collapsing sibling panes (`width: 1fr; height: 1fr`), preserve scroll viewport on resize/thinking toggles/scrolled-up streaming, and avoid re-rendering streaming Markdown on idle animation ticks.
- Make `tests/fakes.py` self-contained for cross-platform CI (`ubuntu-latest`, `windows-latest`, `macos-latest`) and enable `workflow_call` on `.github/workflows/ci.yml`.

## [1.6.2-beta] - 2026-11-29

### Changed

- Update the `webai-provider` dependency to `>=2.1.2,<3`.

- Run terminal, CLI, and provider operations on a shared asynchronous event loop. Stream replies through the native asynchronous WebAI Provider client and keep account refresh concurrency bounded.
- Keep blocking SQLite, browser integration, and rendering work off the event loop. Coalesce tab-session saves and keep remotely fetched full histories out of the application chat handle cache.
- Cancel background reads during terminal shutdown and finish accepted writes before closing the archive.

### Fixed

- Resume the requested conversation when using an account other than the default ChatGPT account.

## [1.6.1-beta] - 2026-11-28

### Added

- Add an `Artifacts` message toolbar action (`❖`), generated artifact viewer (`_show_message_artifacts`), inline artifact saving through the download manager (`AccountsTransfers.save_artifact` / `Downloads.save_export`), `Source.cited` tagging, and synchronized `en`, `tr`, and `ru` translations.

### Changed

- Update the `webai-provider` dependency to `>=2.1.0,<3`, preserve inline `Artifact.content` (`content` / `content_b64`) and `Source.cited` in message metadata, and keep empty-text artifact responses visible.
- Prioritize active-tab hydration and active catalog loading ahead of multi-account background warmup on startup, expand `BackgroundReads` (`workers=8, capacity=48`), and skip redundant UI-thread `visible_chat_messages(merge_conversation(...))` re-parsing when loading empty tabs.

### Fixed

- Preserve Google media cookie scope across `*.google.com` / `*.googleusercontent.com` `302` redirects in `Downloads._fetch()` via `_shares_cookie_scope`.
- Deduplicate `artifact_items()` by both `url` and `id` so metadata file records and `extract_message_files()` results never appear twice.

## [1.6-beta] - 2026-11-24

### Added

- Prepare the provider session and conversation context in the background when a chat becomes active or the user starts composing. Reuse that preparation for the next send and refresh it after a completed reply.
- Extend opt-in send timing with the delay before the send worker starts and the time from the first streamed text to the terminal frame that actually displays it.

### Changed

- Move ChatGPT, Claude, Gemini, and Grok to the published [WebAI Provider 2.0.0](https://pypi.org/project/webai-provider/2.0.0/) package. SiopeChat now uses its synchronous API for accounts, chat history, message operations, model catalogs, projects, and attachments.
- Consume WebAI Provider's ordered response parts so one reply can display multiple visible text blocks and published reasoning summaries in order. Apply corrected parts when the provider supplies them after verification, and retain discovered sources and generated files with the completed reply.
- Stop the generation indicator when the provider reports that generation has ended. Keep final verification and operation completion separate so visible text can appear before the send is confirmed.
- Make the SQLite archive and saved workspace layouts built-in features. Move their actions and interface settings into the application, and package the English, Turkish, and Russian translations with the terminal UI.
- Update the shared event bus to FlowEvent 2.0 and refresh the dependency lock for the new provider package.
- Open the project edit form with the details already shown on screen and submit only fields the user changes.
- Append `Instant` or `Thinking` suffixes to ChatGPT variant model titles (mapping `t-mini` to `Thinking`).
- Route file downloads directly through `NativeDownloadClient` (`curl_cffi`) instead of `httpx`.
- Speed up `Settings.snapshot()`, `Accounts` active-account lookups, `MessageRenderer` (`Console` reuse), single-pass OSC-8 link parsing in `transcript_fragments()`, `TranscriptGutter` role prefix caching, `orjson` archive encoding/hashing, and idle `animate_activity` polling.

### Removed

- Remove the `httpx` dependency and redundant `webai-provider`-internal test modules (`test_profiles`, `test_remote_deletion`, `test_download_sources`, `test_backend_provider_discovery`).

### Fixed

- Render the first visible assistant text without waiting for the normal streaming redraw intervals. Later chunks continue to use batched redraws.
- After a confirmed project deletion, check known member chats in small concurrent batches. Keep chats in the local archive when they still exist or their remote status cannot be verified.
- Keep the terminal background queue running after an individual job fails. On exit, stop accepting new work, request provider cancellation, and let running terminal jobs finish before closing application services.
- Release render locks during Markdown conversion in `VirtualTranscript` and `MessageRenderer`, reset `TranscriptPrefetch` on tab switch, increase `VirtualTranscript.CACHE_BYTES` to `8 MiB` and render workers to `4`, and show a single-line `" · "` placeholder instead of filling every uncached row.
- Abort remaining `prepare_enabled` warmups on shutdown and close multiple open providers and temporary conversations concurrently on exit.

### Removed

- Remove the external Python extension loader, extension manifests, and the Extensions settings screen. The archive and split workspace features remain available as built-in modules. Existing third-party extensions are no longer loaded.

## [1.5.6-beta] - 2026-11-06

### Added

- Localize profile verification errors across English, Turkish, and Russian language packs using typed `webai_provider.errors.ProfileError` exception codes.

### Changed

- Migrate 100% of provider imports across application services (`src/`), extensions (`extensions/`), and test suites (`tests/`) to consume strictly from the canonical public facade `webai_provider.api`.
- Eliminate deep module couplings to internal provider submodules (`webai_provider.auth`, `webai_provider.session`, `webai_provider.projects`, `webai_provider.profiles`).
- Update all provider imports and test patch targets across application services, CLI, extensions, and test suites to the canonical `webai_provider` namespace.
- Route utility imports (`attachments`, `cdp`, `files`, `history`, `timing`) to `webai_provider.utils` and `confirm_deleted` to `webai_provider.base`.
- Bump pinned `webai-provider` dependency to `1.3.0b0` (`v1.3-beta`).

### Fixed

- Default optional-reasoning models (such as Gemini 4 Argon) to fast generation mode without reasoning, preserve provider default effort across catalog refreshes, and indicate provider default in the effort palette.
- Prevent duplicate sidebar chat rows during response streaming by canonicalizing incoming bound conversation identifiers and matching in-flight tabs against existing library items.
- Verify database mutation when recording download history in the archive extension.

## [1.5.5-beta] - 2026-11-05

### Added

- Add Grok web-session accounts with live account model discovery, streaming, published thinking summaries and web-search citations. Support Grok workspaces, instructions, project resources up to 3 MiB, chat document and vision image attachments up to 3 MiB per file, user message editing (`MESSAGE_EDIT`), chat membership changes, and retrying assistant replies; keep unsupported effort and branching unavailable.

### Changed

- Install the standalone [webai-provider](https://github.com/TahsinCr/webai-provider) v1.2-beta release from PyPI as the pinned `webai-provider==1.2.0b0` dependency. Keep provider source, tests, CI and release history in its own repository instead of a SiopeChat Git submodule.
- Resolve Grok's account-available chat options against its server model metadata, so names such as Grok 3 appear consistently with their mode across subscription tiers. Support server-defined model routes and their reasoning defaults, cache both catalogs together and exclude unsupported Build, Imagine and Voice workflows from the chat picker.
- Clean Grok's render and tool-card protocol markup and leading whitespace from thinking and answers, and format returned Grok model IDs as readable names.
- Reduce repeated Grok history loading before follow-up sends while keeping retries on full active-branch validation.
- Show confirmed ChatGPT and Grok generation activity in the conversation status without adding another network request; show elapsed time only when the provider supplies a valid start time.
- Keep the Accounts footer indicator green while at least one account is active, and gray when none are active.
- Use project-local portable storage by default with repository launchers and platform-standard per-user directories with the installed command. Keep each path independently configurable, including application state.
- Support Python 3.10+ for the application, using the `exceptiongroup` backport only on Python 3.10.
- Replace the vendored `utils.events` module with [`flowevent`](https://github.com/TahsinCr/python-eventflow)'s `eventflow.EventBus`; remove the old event copy and its local license and notice files.
- Reopen current archive and workspace databases without repeating schema writes or acquiring a writer lock. Consolidate archive membership and deletion SQL, remove unused repository APIs, and check account tombstones without decoding JSON.

### Fixed

- Stream Grok responses concurrently outside the send preparation lock, parse multi-line SSE payloads while ignoring keep-alive comments, defer protocol text cleaning until stream reconciliation, and restore user file attachments when reopening Grok chats.
- Guard virtual transcript failure signature checks against missing attributes when switching tabs.
- Keep transcript render callbacks tied to their originating request, so cancellation after switching tabs cannot clear or stall the newly selected tab's render.
- Preserve late Grok answer corrections after text completion, avoid duplicate completion notifications, and reduce protocol-filter overhead while preserving streamed output.
- Apply partial Grok project updates without rereading unchanged fields, support instructions during creation, and delete uploaded project files by path. Reuse verified source metadata, reject duplicate uploads, and cover mutation confirmation, chat detachment and move rollback in provider tests.
- Bound Grok stream lines before buffering and clear stale session state when a stream reports an expired login.
- Focus the downloads list after its history loads only while its search field still owns focus, so row actions work without a background refresh stealing focus from another tab.
- Keep provider send cooldowns distinct from authentication failures; retry attempts stay rate-limited until the provider window expires without marking a verified account as logged out.
- Parse server `Retry-After` dates in the provider package so rate-limit cooldowns can expire at the time the server specifies.
- Use the same readable Grok model names in the picker and selected chat header, without duplicating the choice as a status notification.
- Keep account archives intact on logout, hide data until verification, and allow individual accounts to be disabled or re-enabled.
- Remove the temporary-chat action from the project assignment picker while keeping it available in the chat controls.
- Verify browser-profile Grok cookies with the Grok adapter and its authenticated user-settings resource.
- Keep multi-query archive reads on one SQLite snapshot so concurrent synchronization cannot mix history revisions, message positions or file references.
- Keep the latest answer and its toolbar rendered while only conversation loading or synchronization status changes.
- Display Claude web-search result links and published answer citations in the assistant response sources.
- Retry from the original user prompt, replacing the complete response turn and removing later turns. Answer-version navigation restores every visible reasoning and response message in that turn.

### Removed

- Remove obsolete file-based account credential, model-catalog and verification imports, the shared `SIOPECHAT_HOME` option and automatic storage migration.

## [1.5.4-beta] - 2026-11-02

### Added

- Offer retry on all Gemini assistant responses matching Claude and ChatGPT. Retrying earlier turns seamlessly branches from the parent turn using the original turn prompt and attachments, switching to native retry once the regenerated response becomes the latest turn.
- Copy or save the full visible conversation from the conversation toolbar as formatted text or JSON. Exports read archived messages in bounded SQLite windows, include unsaved transcript updates, and save through the configured download folder and history.
- Show each conversation tab's provider icon before its title.

### Changed

- Preserve the active composer draft and queued prompt separately across restarts. Restored prompts are never sent automatically; use `Esc`, then `S` to switch between them. Queued text is saved, while staged file attachments remain temporary and must be added again.
- Retry Claude model discovery with the bootstrap-confirmed workspace only when the saved workspace returns 404 and the account has exactly one chat workspace. Accounts with multiple workspaces still require an unambiguous selection.

### Fixed

- Refill evicted visible transcript rows after a completed render so restored tabs do not remain blank.
- Keep ChatGPT history sync working across both conversation routes, and load only the active branch when the response uses a message map.
- Clear the cached-history syncing status when provider synchronization finishes and briefly confirm completion only after the archive reports the conversation ready.
- Show ChatGPT sync HTTP status codes without exposing conversation IDs in the status line.
- Let the mouse wheel move through long project and chat lists, keep the selected conversation attached to its identity while synchronized rows are reordered, and name the conversation when its sync fails.
- Cancel provider reads and unfinished streams before draining TUI worker pools; allow text-finished responses up to one second for final confirmation, while preserving shielded archive writes.
- Finish synchronous runtime cleanup when Ctrl+C arrives during shutdown, instead of leaving services open and printing an asyncio traceback.
- Keep staged attachments owned by their originating tab when uploads or background sends finish or fail; release only the attachments belonging to closed or logged-out tabs.
- Remove first-render timing callbacks when a stream finishes without rendering in its tab, while retaining measurement when active text still needs its first render.
- Parse ChatGPT SSE data only at event boundaries so consecutive `data:` lines remain part of one standard event.
- Expire cached Gemini continuation metadata after 60 seconds and clear its verification time whenever the entry is invalidated.

## [1.5.3-beta] - 2026-11-01

### Added

- Add canonical shortcut actions: `command.settings.keybindings` (open settings on keybindings tab), `command.settings.accounts` (open settings on accounts tab), `accounts.verify_profile` (verify active profile/subscription), `accounts.logout` (logout active account), `chat.retry` (retry latest assistant response), and `navigation.focus_transcript` (focus chat transcript for keyboard scrolling/navigation).
- Support non-editable system keybinding protection (`app.quit` and `app.quit_eof`), displaying them as fixed/disabled in the keybinding settings UI and blocking modification attempts.

### Changed

- Open archived conversations immediately from their local 25-message tail on tab switch, including after a cold provider fetch. Read the SQLite viewport without waiting for the worker pool or background synchronization, then load older history chunks progressively.
- Prime the sidebar and model catalog synchronously from local SQLite and account caches on startup, so saved conversations and available models appear without waiting for network synchronization. Refresh provider conversation pages concurrently, show each account's first page as it arrives, and increase the background read pool from four to six workers.
- Defer background history hydration while the initial viewport render is pending to avoid render-lock contention; cancel obsolete queued renders, render toolbars only for requested transcript rows, and reuse gutter markers across scroll frames.
- Reuse verified ChatGPT continuation snapshots for up to 60 seconds on recent follow-up turns, avoiding duplicate history downloads while limiting stale cross-device state. Keep HTTP connections alive for 60 seconds to avoid repeated TLS handshakes.
- Fetch Claude's bootstrap data and saved organization's model catalog concurrently during discovery when a valid organization ID is available.
- Route Gemini Flash defaults without explicit model selector IDs or sequence numbers to avoid server-side resolution stalls; retain explicit IDs and sequence numbers for Lite variants.
- Limit Gemini web activity pings to a 300-second window and reuse turn metadata across turns to reduce transport overhead.

### Fixed

- Restore provider refresh for cached conversations when the archive service is unavailable.
- Keep cached workspace entries unique while provider pages arrive, even when refreshes partially fail; avoid repeating a provider page request after its callback fails.
- Keep startup usable when local archive reads fail or contain malformed records.
- Keep new chats at the top of the sidebar, preserve a provider-bound chat ID if a stream stops early, refresh its title against the originating conversation after tab switches, and defer restored-tab hydration until the TUI event loop starts.
- Return focus from sidebar search on `Escape` without arming response cancellation. Dismiss forms, dialogs (`SettingsDialog`, `SessionDialog`), overlays, and search fields without exiting the application or changing settings. Use `Tab` and `Shift+Tab` to move focus when completion is unavailable; pressing `Enter` in the transcript submits a draft or focuses the composer.
- Keep message toolbars attached to the correct messages while scrolling and loading older history, including in split panes. Check message capabilities and version before retrying; show account actions in the session panel and preserve logout confirmation.
- Report cache read type errors instead of retrying with a different history window.
- Avoid waiting for Markdown rendering when closing tabs and run one background memory cleanup per close. Release message and transcript references, ChatGPT and Gemini continuation state, prepared layouts, and temporary ChatGPT conversation state; keep per-send stream messages local so failed sends do not retain partial responses.
- Schedule progressive transcript hydration at 50 ms intervals and start active-tab hydration after the initial transcript is prepared. Dispatch full garbage collection and platform allocator trimming off the UI thread after tab cleanup, where supported on Linux, Windows, and macOS.
- Deliver ChatGPT SSE events as transport chunks arrive while retaining the 2,000,000-byte event and line-count limits. Coalesce streamed reasoning and response deltas at UI refreshes, and scope deferred completion updates to their originating send.
- Show queued user prompts in the transcript immediately and restore them cleanly after cancellation or failure. Preserve follow-ups as session drafts across restarts without duplicating them in the active composer during the current session, and allow queuing on a busy tab even when four background requests are active.
- Omit the redundant post-send ChatGPT history fetch when SSE deltas omit parent message IDs. Do not automatically repeat ambiguous ChatGPT or Claude sends; verify Gemini sessions remotely and keep ChatGPT stream buffering bounded.
- Keep server-declared Gemini FAST models, including versioned Flash models, on the selector-free route while preserving explicit IDs and sequence numbers for Lite variants.
- Remove downloads only through paths inside the configured directory; unlink symbolic links without deleting their targets.

## [1.5.2-beta] - 2026-10-31

### Added

- Group profile-based cookie import around Chromium and Firefox engine families, keeping only platform profile roots and Chromium keyring identities browser-specific; retain Safari's separate macOS WebKit reader.

### Changed

- Queue one follow-up during a response, keep it with the conversation when its tab moves to the background, and restore its prompt and attachments if the current response fails.
- Show the completed response status and freeze its displayed duration as soon as answer generation ends; keep provider confirmation and send serialization running in the background.
- Port the ChatGPT Sentinel runtime (`SentinelRuntime`, `SentinelVM`, `SentinelSpec` and proof-of-work solver) completely to pure Python under `src/providers/chatgpt/sentinel/` (`spec.py`, `proof.py`, `vm.py`, `runtime.py`), supporting initial fingerprint generation, FNV-1a proof-of-work and the supported Turnstile challenge path; retain an explicit SDK-source profile parser without any JavaScript engine.
- Compare the same initial-proof stage in 60 offline samples on Linux x86_64 (Python 3.14.8, Node.js 26.12.1), with a 33,820-byte SDK fixture for both JavaScript paths and the matching Sentinel profile for native Python. Warm pure Python measured 0.329 ms median / 1.925 ms p95; QuickJS-NG measured 3.526 / 11.220 ms with a reused context and 8.831 / 17.285 ms with a fresh context. Node/V8 in an already-running process, creating a fresh VM per sample, measured 4.140 / 6.742 ms. V8 beat QuickJS-NG on fresh contexts in this fixture, while spawning Node per operation raised the total to 57.944 / 62.409 ms (no-op Node process-launch baseline: 32.004 / 32.448 ms). Pure Python had the lowest local proof-generation median and does not execute the JavaScript SDK. These are local timings, not network or end-to-end message latency.
- Reuse a recently verified ChatGPT conversation snapshot for ordinary continuations on the same provider client, avoiding a duplicate pre-send history request while leaving message actions and branch sends on the authoritative fetch path; render TUI updates at a 16 ms minimum interval and collect opt-in, content-free send-stage latency data with `SIOPECHAT_SEND_TIMINGS=1`.
- For existing ordinary conversation continuations, reuse the completed SSE messages when their parent confirms the submitted message, avoiding the extra post-send conversation request.
- Keep browser discovery, session capture and local CDP access in the Python provider package.

### Removed

- Remove `quickjs-ng`, the external Node.js dependency, `src/providers/chatgpt/resources.py` and `src/providers/chatgpt/scripts/` from the runtime, packaging and test suite.
- Remove the unused Sentinel SDK cache path from ChatGPT session setup; credential stores now take an explicit browser profile directory.

### Fixed

- Generate a missing initial Sentinel proof without recursively acquiring the runtime lock and keep VM rejection details out of provider errors.
- Bound Chromium profile-state reads before allocation.
- Bound individual CDP messages and the queued event buffer; fail explicitly on queue overflow instead of silently discarding session-capture events.
- Reuse the validated local DevTools endpoint check for ChatGPT browser readiness and reject malformed provider cookies before filtering.

## [1.5.1-beta] - 2026-10-29

### Added

- List built-in and registered extension actions in Settings → Shortcuts, including actions without a default shortcut; allow users to leave shortcuts unassigned.
- Add shared copy and paste actions and support shortcuts for registered extension actions.
- Split the terminal chat view into focused sync, account, tab, sidebar, project, transcript, message-action, history, and send components composed by `ChatView`.
- Move built-in action titles and group labels into the English, Turkish, and Russian locale bundles.

### Changed

- Replace emoji and full-width UI glyphs with monochrome, single-cell symbols and an ASCII spinner to reduce platform-dependent rendering and terminal-width drift.
- Keep application and provider glyphs together in the typed `ICONS` dictionary in `src/tui/styles.py`; each `IconStyleItem` owns its symbol and colors, while provider registry entries contain only provider metadata.
- Distinguish transcript roles with a prompt-style `>` for user messages, a filled `◆` for assistant replies, and an outlined `◇` for reasoning.
- Use the transcript surface behind role gutter icons when their style has no explicit background, while preserving each role's icon color.
- Store terminal and Markdown styles as typed records with separate foreground, background, and text-attribute fields; require named fields and a glyph on every icon-style entry.
- Give user, assistant, and thinking messages distinct dark surfaces, with separately configurable text and role-icon colors.
- Permit duplicate shortcut assignments and mark every conflicting action in red in Settings.
- Reduce the sidebar width on narrow terminals so the transcript and its controls retain usable space.
- Resolve built-in action labels from the active locale and use the existing English catalog fallback for untranslated keys.
- Show the localized temporary-chat label without textual enabled/disabled status; preserve its state icon and color.

### Removed

- Remove obsolete UI-literal translations for built-in action labels after moving them to stable action keys in each locale bundle.

### Fixed

- Drain TUI-owned background work before application services or temporary SQLite files are closed, avoiding Windows file locks in shared terminal tests.
- Keep the response-version counter visible in compact message toolbars and simplify chat footer values by removing field labels.
- Keep the project information icon inset from the sidebar divider, including when the sidebar is narrow.
- Close the active provider connection correctly when a user stops a response.
- Format elapsed time as a static helper so the running footer redraw does not crash.
- Keep dynamic running/completed reply markers formatted correctly in English, Turkish, and Russian help text.
- Mark the transcript message-key helper static so initial rendering does not fail on an unexpected bound `self` argument.
- Keep transcript role markers in content coordinates so reply-version controls remain aligned and visible as the pane narrows.

## [1.5-beta] - 2026-10-28

### Added

- Add provider-specific error types for Claude and Gemini and stable error codes plus prompt-submission state to the shared provider contract.
- Add conversation renaming to the active-chat toolbar and inline rename/delete actions to supported sidebar chat rows, including chats nested under projects.
- Add Gemini's native chat rename action through its authenticated web GraphQL mutation and confirm the returned server title before reporting success.
- Add a per-answer Sources action that opens provider-published citations with validated links, titles, and descriptions in a scrollable panel.
- Show provider-published thinking summaries and web-search activity with the assistant reply they belong to, without presenting them as private reasoning.
- Show generated-file cards inside assistant replies with available file type and size.
- Carry generated-file descriptors through the common provider metadata event and SQLite history; file-card clicks use the shared background download manager and authenticated provider resolution.

### Changed

- Move provider protocol, transport, catalog, session, history, upload, and message-action tests into the standalone `src/providers/tests` suite; keep application integration tests under `tests/`.
- Run application, standalone provider, provider-package smoke, and JavaScript tests from `run_tests.py`; prefer the existing `python/` virtual environment before other environment fallbacks.
- Capture all browser cookies scoped to `gemini.google.com` during Gemini verification instead of restricting the provider session to a fixed name allowlist.
- Read Gemini thinking choices, disabled states, and defaults from the account's native web model policy; display each available effort's provider identifier unchanged in the shared picker.
- Resolve per-user data, state, cache, and runtime directories from the normalized project name in package metadata; pass the caller-owned cache path to the Sentinel process instead of maintaining a second hardcoded cache root.
- Batch title-override reads while saving provider conversation pages, avoiding one SQLite metadata query per conversation.
- Preserve the unchanged message prefix when syncing archived histories; SQLite now replaces only the changed suffix instead of deleting and reinserting every message.
- Show cited sources as wrapped, real-URL links with their provider-supplied title and description in a mouse- and keyboard-scrollable popup.
- Let title changes proceed during active generation: ChatGPT uses an isolated request client, Claude bypasses its generation lock, and Gemini separates authenticated session bootstrap from model-catalog discovery. Rename-only locks still coordinate ChatGPT/Claude shutdown.
- Reuse ChatGPT's prepared HTTP client for sends; discard the pool after canceled or failed streams while preserving interruption behavior.
- Make the sidebar divider width explicit, add a magnifier action for the existing chat-search popup, and allow mouse focus in the inline sidebar filter.
- Center the empty-chat prompt and show one localized instruction instead of repeating the SiopeChat brand in the transcript.
- Translate the remaining English Turkish UI strings, including conversation loading, command-palette descriptions, and workspace actions.
- Make split-group lookup read-only during redraws and reconcile pane state only when group membership changes.
- Consolidate extension-facing view contracts and their registry in `src/extension.py`; route extension TUI access through its lazy public API loader.
- Keep `tui.api` as the TUI extension surface, loaded through `extension.load_tui_api` only when needed.
- Separate the command-line entry point (`src/cli.py`) from the terminal UI package (`src/tui/`).
- Import ChatGPT discovery functions directly so the HTTP client no longer depends on the public package initializer.
- Display per-response model and effort at the right of the message toolbar, immediately before reply-version controls when present; remove the separate details popup.
- Move conversation deletion and split-pane controls beside the upper synchronization button.
- Add a trash icon to the conversation delete action in the upper toolbar.
- Present generated files as compact inline links with natural wrapping, matching the assistant background and using blue underlined text.
- Group project pagination checks with provider UI tests and cursor-boundary checks with terminal responsiveness tests.

### Removed

- Remove the stale setuptools declaration for the retired top-level `views` module so package builds do not warn about a missing source file.
- Remove the app-suite test that copied and reran the full provider suite; `run_tests.py` now runs provider tests once from an isolated temporary package copy, while CI checks the installed wheel and source distribution.
- Remove the unused `data_dir` path helper and replace misleading legacy-path naming with explicit application-root and user-data paths.
- Remove static locale-key/source scans and the source-tree JavaScript file-set check; keep runtime text-format validation, architecture boundaries, and built-package smoke checks.

### Fixed

- Keep rapid previous/next answer-version clicks in order while an archived version is loading; report a missing archive version instead of silently ignoring the selection.
- Keep answer-version arrows inside the transcript's clickable area, clear of the scrollbar margin, and separate toolbar presses from transcript text selection.
- Preserve Gemini's total generation deadline on Python 3.10, the standalone provider package's minimum supported version, while keeping caller cancellation distinct.
- Preserve ChatGPT Sentinel incompatibility errors through the provider/task layers, report clearly that the prompt was not sent, and release the chat operation so the user can try again after an update.
- Keep signer diagnostics out of user-visible errors and exceptions; the Sentinel failure reports a safe compatibility message without exposing raw subprocess output.
- Separate Gemini's total request deadline from visible response events; the transport read timeout handles actual network silence without canceling a stream that is still delivering non-visible frames.
- Parse Gemini's length-prefixed stream frames by UTF-16 code units, including multiple frames and Unicode split across network chunks.
- Send Gemini's `bard_activity_enabled` activity RPC with the upstream JSON nesting immediately before generation; this is one request per send, without periodic polling.
- Cancel and join Gemini's streaming HTTP transfer on interruption so a stalled connection cannot keep the provider's generation gate occupied after cancellation.
- Send Gemini's selected thinking level consistently in the request body and model header, including native Medium; match the temporary-chat flag in both locations.
- Bind Gemini conversations at the server's initial acknowledgement instead of waiting for answer text, preserving the remote identity during slow or interrupted generation.
- Build the Sources popup from the transcript's already validated citations before scanning raw provider metadata, so large web-search payloads cannot exhaust the bounded source traversal and leave the popup empty.
- Render the Sources popup in an opaque, explicitly sized frame whose width matches the overlay; keep long citation lists scrollable without exposing transcript text through the popup.
- Route sidebar renames through the conversation's owning provider account, and retain confirmed names when an older in-flight history read completes.
- Restore the visible tab state when opening a saved conversation after the last chat tab was deleted.
- Read source citations from both archived provider metadata and prepared transcript rows; source titles and URLs open the validated citation URL directly instead of entering the file-download flow.
- Removed deleted conversations from open tabs, selected the preceding tab when the active chat was deleted, and released its transcript/render state without replacing it with a visible new-chat tab.
- Kept renamed conversation titles canonical in SQLite and cached listing pages; stale provider responses retain the confirmed title until the provider reports it, after which later provider renames are accepted.
- Passed declared provider capabilities through the lazy sidebar row renderer, so supported rename/delete actions render at the far right instead of disappearing; unsupported provider actions remain hidden.
- Kept empty cached conversations in a loading state until the background provider read and its current archive snapshot finish; stale snapshots that race a provider write are discarded instead of briefly hiding messages.
- Kept restored conversations eligible for independent archive hydration, retried temporary background-read queue saturation, and preserved the loading state so a saved tab cannot become a permanent empty conversation.
- Scoped Sources popup navigation keys to that visible popup, restoring transcript PageUp/PageDown behavior immediately after it closes.
- Kept the transcript pinned to its bottom edge while switching archived answer versions.
- Preserved bounded source snippets/descriptions in the shared citation metadata so the Sources popup can display them below each URL.
- Keep validated ChatGPT, Gemini, and Claude citations on their assistant answer so the Sources action remains with that answer, including when thinking is absent or loaded from another SQLite page.
- Read Gemini's published web-search activity labels and result links from both history and streaming, combining those labels with its published thought summary without inferring private reasoning.
- Refresh cached conversations from their provider in the background on open, then apply the archive update without blocking the composer or replacing an in-progress local turn.
- Exit the one-shot Sentinel signer after its JSON result is flushed instead of waiting for the SDK's residual five-second fallback timer.
- Enable Claude's native web-search tool in web-session completion requests so it can search when a prompt needs current information.
- Keep the sidebar divider aligned with its search/filter row at supported terminal widths.
- Use ChatGPT's current public Sentinel SDK methods for request signing instead of matching private minified names; surface signer failures as request errors instead of falsely disabling chat.
- Align Gemini's stream read timeout with its 120-second idle limit and translate curl timeouts into a clear provider error without retrying an ambiguous send.
- Stop tab-bar redraws from triggering split-layout cleanup; index tabs once when building grouped titles and release stale pane state after close, restore, split, or unsplit actions.
- Resolve Gemini's published `[cite: N]` groups into validated source links, deduplicate them by citation order, and associate them with the matching thinking row. Responses without citations remain source-free.
- Traverse bounded nested citation and annotation lists in shared provider metadata, including wrapped URL citations, without inspecting answer text or retaining arbitrary provider payloads.
- Preserve confirmed response settings, source metadata, and resource metadata when a provider refresh omits them; refresh saved Gemini image references when downloading.
- Hide unknown provider model identifiers from reply toolbars; show only names resolved by the active account's model catalog.
- Keep a per-tab archive refresh pending when provider history finishes during an active response, then apply the refreshed SQL window after the response instead of losing the update behind the global archive revision.
- Reset conversation-specific history cursors, versions, pending reads, and scroll anchors when reusing a tab for another chat.

## [1.4.2-beta] - 2026-10-26

### Added

- Added provider-aware message editing, reply retries for ChatGPT and Claude, and separate conversation branches for ChatGPT and Gemini. Gemini also exposes its native retry action on the latest eligible reply.
- Added native message identities and available actions to the standalone provider API, with streamed source metadata kept separate from published thinking summaries.
- Kept ChatGPT's native branch preview available locally until its first accepted reply; Gemini branches remain out of the sidebar until Gemini lists them.
- Saved successful retries only in the SQLite archive and added compact previous/current/next controls shared by all providers.

### Changed

- Shortened transcript toolbar labels to one word in English, Turkish, and Russian.
- Require Python 3.11+ for the application, replace local Python 3.10 backports with standard-library types, and keep the standalone provider package's separate support range.
- Scope application CI test discovery to `tests/`; the independent provider package continues to run its own test suite in its wheel and source archive jobs.

### Removed

- Remove the global JSON conversation-cache read fallback. Those files are left untouched but are no longer imported; account-scoped cache-to-SQLite migrations remain to preserve local records.

### Fixed

- Built realistic older SQLite states in archive migration tests by removing schema-v6 tables before replaying migrations; isolated clipboard-selection assertions from the UI event-loop timer.
- Reconciled confirmed message edits and retries with the archive without allowing older background reads to restore replaced messages.
- Preserved ChatGPT branch previews across local reloads and bound them to the server conversation after the first accepted turn.
- Saved refreshed ChatGPT credentials through caller-owned storage without assuming a filesystem path.
- Displayed published web and file citations without inventing download URLs or treating answer-text links as sources.
- Removed superseded provider replies from the active transcript after retries while preserving them as selectable archived versions.
- Kept retry replacement anchored at the archived answer even when the provider returns only a partial history page.
- Kept Gemini's returned branch title and source project on the open tab without presenting an unlisted branch as a provider conversation.
- After the first successful reply in a provider-created branch, checked its provider conversation or project list once in the background; unconfirmed branches remain usable in their open tab and are not polled.
- Showed copy confirmation in the status line for two seconds, restoring its prior message unless a newer status replaced it.
- Kept message toolbar actions within the rendered row, used terminal-cell widths for mouse hit testing, and made disabled version arrows non-clickable.
- Restored ChatGPT transcript reads to its active message-path endpoint; reply versions now come only from locally captured SQLite retries.

## [1.4.1-beta] - 2026-10-25

### Added

- Added compact copy controls to user and assistant messages. Assistant replies also show provider-supplied sources and model details.
- Added Claude Incognito chats and restoration of open conversations and the selected tab after restart.

### Changed

- Refined the downloads workspace and transcript cards, with distinct styling for user messages and assistant content.
- Combined consecutive thinking summaries and removed blank rows between them.

### Fixed

- Kept the downloads panel compatible with the supported Prompt Toolkit layout API so startup succeeds.
- Displayed cached project conversations immediately, then reconciled them with provider history in the background.
- Preserved inactive transcript state across tab switches and bounded scroll positions to the available history.
- Kept split-pane message toolbars scoped to their chat and skipped stale transcript ranges during redraw.
- Added translated errors for saving the tab layout.

## [1.4-beta] - 2026-10-24

### Added

- Add one-time Linux, macOS and Windows installers that check Python and Node.js, reuse known virtual environments and install the checkout's dependencies.
- Add a root-level `run_tests.py` command for application and provider tests, provider smoke checks, and JavaScript tests.
- Add section-level project and conversation creation buttons to the sidebar using the existing creation actions.
- Store account sessions, model catalogs and verification records in a private, account-scoped SQLite repository with an injectable provider credential contract.
- Add clean-install wheel and source-archive checks for the standalone provider package to CI.
- Expand the optional process-tree profiler to record CPU, RSS/USS/PSS memory, disk I/O, handles, threads and processes, with metadata-only storage snapshots categorized by browser profile, cache, account data, archive and downloads.
- Publish a host-independent provider client, account factory and complete typed backend contract; the provider directory includes standalone packaging and portable API tests.
- Show a stop button in place of Send while the active chat is generating; pressing Esc twice within three seconds also stops it, with an inline status hint after the first press.

### Changed

- Exclude the application test tree from the root source distribution while retaining tests in the repository and CI.
- Make launch scripts select an existing supported environment consistently and check Python 3.10+ and Node.js 22+ without installing dependencies at startup.
- Make archive repository operations explicit and required; remove optional-method fallbacks that could load a complete conversation during a send or synchronization race.
- Discard unknown application settings while loading configuration so removed preferences do not prevent startup; unsupported settings are not exposed in the application.
- Remove redundant file/service-presence, duplicate import, README-text and stale-setting tests while keeping provider boundaries, data migration, lifecycle and user-visible behavior coverage.
- Organize tests around neutral shared fixtures and focused archive, history, provider UI, profile and workspace modules; merge small related suites to avoid over-fragmenting the test tree.
- Isolate streamed event handling and provider snapshot reconciliation from the chat send coordinator without changing the send lifecycle.
- Move legacy per-account conversation caches, active-chat pointers and deletion markers into the existing SQLite stores. The account database migration is additive and preserves its session/catalog schema; the archive remains the canonical history store when enabled.
- Count models across selected accounts of enabled providers and show how many provider catalogs are ready; fetch missing catalogs in the background without holding up chat startup.
- Share the failed model-catalog request cleanup used by startup refresh and the model picker, while preserving their separate UI refresh behavior.
- Keep the composer available while a known chat's local history and provider refresh load; merge late history with any turn already sent from the tab.
- Continue provider chat, project and expanded-project-chat pagination in the background so cached first pages remain usable while the rest of the library fills in.
- Cache Gemini and Claude model catalogs for five minutes with explicit refresh support, and decode large Claude JSON and Gemini RPC responses off the provider event loop.
- Reuse ChatGPT's account HTTP pool for project options and edits; stream project source files from disk instead of loading their entire content into memory.
- Prepare enabled accounts with saved sessions in bounded background workers at chat startup; provider requests share or wait for the same first-session initialization.
- Reuse ChatGPT's account-scoped HTTP client and keep-alive pool for normal reads, while uploads and cancellable generation retain their isolated clients.
- Replace the Gemini SDK and subclass wrappers with native HTTPS authentication, model discovery, RPC, disk uploads and bounded streaming parsing.
- Remove the Gemini SDK dependency and its application-level cookie-cache initialization.
- Render large fenced code messages through bounded transcript windows, avoiding full-message ANSI buffers and syntax tokenization.
- Keep uploaded file metadata without retaining their bytes, and remove legacy archive copies during the schema v5 migration.
- Document the irreversible schema v5 cleanup and pre-upgrade backup scope in all README versions.
- Show each provider's projects as soon as its background refresh completes.
- Read cached chats in SQLite batches of at most 80 visible messages and a 262,144-character serialized-record budget; read complete edge ranges off-thread for direct top/bottom navigation and reject mixed archive revisions.
- Share lean source strings with transcript layouts, compress large ANSI cache entries within 256 KiB, and retain warm inactive tab layouts under a shared 4 MiB eviction budget.
- Release queued render payloads and closed-tab caches immediately; detached generation keeps only the current turn until persistence completes.
- Persist accepted turns by reconciling a bounded SQL tail. Upgrade archives transactionally to schema 5, retaining ordered messages and native provider metadata without duplicating full bodies in listing headers or the hot cache.
- Reuse bounded Markdown caches across streaming updates, share message ordering across transcript views, and prepare inactive split panes off the terminal thread.
- Prioritize the visible transcript before rendering a two-screen buffer above and below it, keep recently visited rows in a one-megabyte LRU, and avoid rescanning the full message list on every terminal paint.

### Removed

- Remove file-based account credential, model-catalog and verification imports; SQLite-backed records remain the single source of truth.
- Remove settings-catalog row-presence assertions from the download-path behavior test; default, validation and changed-directory behavior remain covered.
- Remove selectable application themes and theme contributions from the extension API; the CLI now uses one fixed default appearance and extensions must use API v3.

- Remove the vendored dependency-injection container. Runtime now keeps explicitly owned service instances, and extension API 2 uses `context.provide()` and `context.on_dispose()` without container scopes or injection decorators.
- Remove deprecated CLI aliases `/quit`, `/delete-project`, `/proje`, `/private`, `/sync` and `/file`; canonical commands remain available.
- Remove the legacy single-record download-history write API and its fallback; all history writes use the revision-aware batch contract.
- Remove the `CHATGPT_WEB_MODEL` environment override in favor of the selected account's model catalog and current chat preference.
- Require extensions to provide a manifest and an explicit matching API version; remove the implicit version-1 and manifest-less extension paths.
- Remove the archive history import shim and use the provider package's shared history module directly.
- Call the required archive repository history methods directly during partial-history merging; remove optional method-discovery fallbacks.

### Fixed

- Serialize Gemini session shutdown and credential removal with connection setup so an in-flight login cannot recreate a session after sign-out; retry transient refresh network/server failures with bounded backoff.
- Drain queued active-chat persistence before the archive becomes unavailable during shutdown, and compensate account settings if credential deletion fails.
- Bound partial-history reconciliation to the merge prefix and tail, and process schema v5 cleanup in 256-row keyset batches instead of loading whole tables into memory.
- Close Claude and Gemini transports even when provider-specific editor cleanup raises, while preserving the original cleanup error.
- Run every standalone provider test in wheel and source-archive CI jobs, including credential tests.
- Pin GitHub Actions to Node 24-compatible releases and prevent parallel `uv` cache saves from racing across CI jobs.
- Fix Ruff import-order and formatting failures so CI can continue to the test and package checks.
- Compare project upload paths by canonical file identity in CI tests, accounting for macOS temporary-directory symlinks.
- Keep the CLI startup scheduling test independent of a native console on headless Windows runners.
- Add the missing synchronization failure status to all three language catalogs.

- Route transcript PageUp/PageDown and Home/End through shared history navigation so keyboard scrolling loads adjacent SQL pages instead of stopping inside the current window; preserve Home/End editing in the composer.
- Extend loaded history with older SQLite batches without removing already loaded messages; preserve provider order and message-ID scroll anchors through rapid direction changes.
- Use the newly published transcript geometry for wheel and page-key bounds before the next terminal repaint, preventing stale heights from skipping visible content.
- Stop history windows from oscillating between short thinking pages and long answers while idle: page transitions now consume the latest wheel or page-key direction instead of being triggered by every repaint.
- Page displayed history over visible messages so hidden tool records cannot consume entire SQL windows; navigate older windows backwards across sparse ordinal gaps and retain raw archive records.
- Display text contained in structured ChatGPT response blocks, including cached audio transcriptions, without requiring a history resync.
- Preserve the latest explicit top/bottom history navigation during an in-flight SQL read and distinguish manual scrolling from automatic layout position changes.
- Reuse bounded, content-keyed message line counts across SQL history windows even after rendered strings are evicted, avoiding full Markdown conversions solely to rebuild scroll geometry.
- Share one latest-viewport render queue between main and split views; reuse unchanged message geometry and rendered rows when history grows instead of repeating Markdown conversions.
- Keep cached transcript rows visible while Markdown pages render, and preserve the latest visible message when scrolling during an older history page's render preparation.
- Clear a chat's background-sync marker on refresh failure while retaining the last cached history.
- Serialize Gemini credential rotation and finish in-flight credential writes before cancellation releases their lock; persist the final Gemini cookies during shutdown.
- Coalesce Claude's initial bootstrap, workspace selection and model discovery so simultaneous warmup and chat reads do not repeat the first handshake.
- Read Gemini notebook membership from the general conversation list so notebook chats stay under their projects; preserve known membership when stale listing pages omit it during archive refresh or pagination.
- Keep the sidebar divider aligned and default all project groups to collapsed, including projects inferred from conversation listings; load chats only when their group is opened.
- Report accounts with missing sessions in listing errors instead of silently excluding their conversations and projects. Explicit refresh and project-chat expansion await fresh results while retaining the cached page if refresh fails; bound account listing workers.
- Do not reuse a prepared transcript for a different conversation, and show the actual loading or failure state while a cold history is being fetched.
- Keep cached ChatGPT project details readable without repeating an account-wide missing-login error on every project; live refresh and edits still require a verified session.
- Hash conversation records incrementally before SQLite writes, avoiding a second full-history JSON string during provider sync.
- Merge a concurrent local send from a bounded SQL tail when the provider returns complete history, and keep partial-history merges lossless.
- Parse ChatGPT, Claude and Gemini histories off their shared asynchronous provider loop.
- Preserve the user's latest scroll anchor when an older SQLite history page finishes loading late.
- Keep previously loaded provider projects visible when loading the next project page.
- Fix the provider wheel and source-archive CI command blocks so the workflow can be parsed and start jobs.
- Stop ChatGPT file uploads by cancelling the synchronous transfer, and reject files changed after preflight.
- Keep split-pane transcript render caches bounded and release inactive pane pages.
- Retain failed provider backends for a later `close()` retry instead of discarding them.
- Persist the provider runtime's canonical response snapshot even after a UI callback fails, so archived answers and reasoning are not truncated.
- Keep response cancellation available while staged files are re-uploaded to another provider account; cancellation now stops the in-flight upload before chat submission.
- Repaint the old and newly selected download-history rows when their cached fragments are reused.
- Run attachment path, type and size preflight on the background read pool, and use a file-neutral prompt when sending attachments without text.
- Stream attachment files into the content-addressed archive in bounded chunks instead of reading each file fully into memory.
- Remove the obsolete example-README source-manifest exclusion while retaining exclusions for local configuration and memory files.
- Declare the resource-only helper and translation packages explicitly so setuptools builds the wheel without namespace-discovery warnings.
- Release closed-tab and split-pane source, selection and render references; stop startup frames and archive polling from retaining complete conversation bodies.
- Preserve drafts, text selections and live responses when older SQL pages finish loading, and refresh streamed thinking even before the final answer changes.
- Count distinct files across Claude's full conversation tree before sending attachments, limit the new files to the remaining conversation quota, and stop safely when the provider cannot confirm current usage.
- Close the runtime before removing the paging test's temporary SQLite directory, fixing the Windows CI file-lock failure.
- Avoid re-queuing first-page records already fetched by an explicit library sync, pace ChatGPT history pages, honor provider retry delays after HTTP 429, and identify rate-limited sync failures in the status line while retaining cached data.
- Keep an existing archive intact when a partial provider history page cannot prove contiguous coverage, and report a response as completed if cancellation arrives during its durable save.
- Bound in-memory transcript history to the active page window during scrolling and refresh, while keeping the complete conversation in SQLite.

## [1.3-beta] - 2026-10-22

### Added

- Provider-aware attachment selection with a desktop file chooser, path-based fallback, size/type/count preflight and review, removal of excess files, and background uploads.
- Keep staged attachments in a shared queue across chat tabs, show the queued file count beside the composer action, and allow clearing the entire queue.
- Use the same provider-aware desktop file picker for project sources and chat attachments, with an all-files filter available on desktop platforms.

### Changed

- Bound formatted transcript memory to a one-megabyte cache, discard closed-tab render entries, and prepare only viewport pages in background workers.
- Coalesce redundant streaming scroll updates while retaining every response and reasoning fragment.
- Re-upload staged files for the destination account when a message is sent from another provider; keep queued files after failed sends and remove them only after success or explicit clearing.
- Use `uv.lock` for the cross-platform CI matrix and check upgraded dependency versions separately on Linux.
- Render only visible download-history rows and cache formatted fragments until their content changes.
- Reconcile download history with revision-guarded bulk SQLite writes, avoiding full-history rewrites on startup; check each download directory once when refreshing file status.

### Fixed

- Serialize concurrent writes to each provider session file so Windows cannot reject overlapping atomic replacements with `WinError 5`.
- Match queued file paths using normalized filesystem identities, including macOS symlink aliases and Windows path casing, so selecting an already queued file does not add it twice.
- Drain account persistence writes before stopping provider workers, and await archive workers during async shutdown so SQLite files are not left in use after runtime teardown.
- Keep expected provider failures during cancellation from turning a clean shutdown into an error.
- Clear submitted files from the composer immediately when sending starts, restore them if the send fails, and retain their local data until the provider finishes using it.
- Clear the exact attachment snapshot after a successful send even when a provider omits file IDs, while preserving files queued during that send; allow switching to existing or loading chats during background attachment uploads.
- Isolate task observer failures from provider streaming and completed-response persistence.
- Keep a provider event loop open when cleanup times out or its thread misses the shutdown deadline, allowing a later retry.
- Reject HTML login or verification pages returned in place of named downloads, while allowing explicit HTML attachments.
- Parse ChatGPT SSE `data:` fields with or without a space and join multiline event payloads while retaining the existing provider stream format.

### Security

- Prevent stale concurrent download-history snapshots from overwriting newer SQLite records.

## [1.2-beta] - 2026-10-21

### Added

- Downloads workspace between Help and Settings, with live transfer progress, searchable history, collapsible dates, status filters, sorting and links back to source chats. Open it with `/downloads` or Alt+J.
- Archive-backed download history with an atomic v1-to-v2 SQLite migration, periodic file reconciliation, interrupted-transfer recovery, and separate file deletion and history removal.
- GitHub Actions checks for Python 3.10/3.14 and Node 22/24 on Linux, Windows and macOS, including lint, tests and distribution builds.
- Save open conversation references, split direction and active pane through layout.create; restore saved arrangements from the workspace sidebar.
- Archive inspection and reference-safe, preview-first cleanup with shared-content protection and a one-hour grace period.

### Changed

- Update English, Turkish and Russian documentation for job ownership, safe downloads, extension manifests, archive maintenance and saved split workspaces; state the remaining live-platform and credential-storage boundaries explicitly.
- Use separate bounded pools for terminal reads, mutations and Markdown preparation, with queue rejection and shutdown handling.
- Publish Claude text and thinking as incremental events and count SSE event size without rescanning accumulated lines.
- Route application sends through the shared TaskService with account-specific provider factories, bounded responses, stable job identity and persistence inside the account queue.
- Keep archive listing order explicitly based on remote IDs; presentation sorting remains independent.

### Fixed

- Avoid cancelling provider-loop shutdown on Python 3.10, and keep Gemini history media parsing independent of the optional transport SDK.
- Retry transient Windows file replacement locks; normalize cross-platform paths, preserve Markdown links on Windows and use a compatible selector loop in terminal tests.
- Always fetch uncached archive records on fresh system starts, even when the monotonic clock has been running for less than a minute.
- Isolate malformed legacy IPC requests, sanitize failure responses and accept bounded concurrent clients without blocking ping behind a long send. Keep mutations serialized and temporary conversation context shared.
- Bind send activity and background completions to stable job/tab identity so closing or switching tabs cannot redirect a late result.
- Require a confirmed ChatGPT stream ending and a visible assistant channel; reject malformed or CID-only responses without resending the request.
- Handle explicitly permitted empty ChatGPT mutation responses, use real IANA timezone information, validate Gemini notebook envelopes and share session parsing errors.
- Drain cancelled sends before releasing account state, expose cancellation in progress, and preserve successful remote sends when local archival fails.
- Read back project children after deletion and tombstone only confirmed missing chats; keep surviving or uncertain histories available without the deleted project.
- Reject future archive schemas before changing their structure and flush archived content before publishing its filename.

### Security

- Discover extension metadata from manifests and defer Python imports until activation, including disabled legacy packages; retain dependency and API-version checks.
- Validate and pin download addresses, block private networks by default, reject HTTPS downgrades and preserve account/origin boundaries across redirects.
- Limit downloads to a configurable 512 MiB by default, enforce both declared and streamed sizes, and expose local-network opt-in and size settings in all three languages.
- Restrict Sentinel SDK origins, redirects, source size and fetch duration; validate cached SDK paths and limit the helper process environment.

## [1.1-beta] - 2026-10-20

### Added

- Background file downloads with a configurable General → Download folder (default: project downloads/), two concurrent transfers, streamed writes, collision-safe filenames and incomplete-file cleanup.
- Drag to select and copy part of a rendered response or thinking summary; Ctrl+A still selects the complete message.
- Provider-owned file resolution for ChatGPT sandbox links and Gemini generated images, shared with cached history and split views.

- Edit a selected account’s display name from the account toolbar or the accounts.edit action (Alt+C), preserving its saved session and history.

- Close a streaming conversation tab without interrupting its response; the sidebar marks running chats in green and completed background replies with a check mark. Reopen them without restarting the request.

- Zen profile import through the shared Firefox reader, including current XDG, legacy and Flatpak locations; Firefox Snap discovery and installs.ini profile selection.
- Confirmed local account removal, credential/preference cleanup and automatic selection of another enabled account, with an account-settings action and Alt+Backspace shortcut.
- Verify from profile in account settings: import the selected provider's session from the default browser's existing profile without launching a browser or enabling debugging flags.
- Default-profile discovery for Chrome, Chromium, Brave/Brave Origin, Edge, Vivaldi and Firefox standard locations, with localized import status and errors.

### Changed

- Render only visible sidebar rows and reuse the filtered, sorted navigation list until its source data changes.
- Keep tab rendering in cli/layout.py and library row assembly in cli/library.py; share chat-only model lookup instead of repeating it throughout the view controller.
- Share atomic JSON persistence between application settings and cached records, reuse provider session persistence for ChatGPT, and centralize project-source file validation without changing limits or provider error messages.
- Start new installations with an empty account list. Accounts are added explicitly; the first added account becomes active, and existing configurations are preserved.

- Simplify account settings to profile verification and logout, and remove the unused login-profile sharing selector from account creation.

### Removed

- Browser-launch and separate browser-verification controls from account settings; profile import is now the account login flow.
- Retired browser-based conversation and project transports plus their private scripts; the HTTP providers and login/session-signing path remain in place.
- Unused terminal rendering state and obsolete controls; shared Markdown and account-routing tests remain in place.

### Fixed

- Remove the formatted-text newline from each lazy sidebar row so it is not shown as a blue `^J` control character.
- Authenticate ChatGPT Estuary file downloads with the selected account instead of treating protected URLs as public CDN links, fixing HTTP 403 on generated files.
- Use the native streaming HTTP transport for Gemini and Claude downloads, with scoped account cookies and no credential forwarding across origins.
- Resolve Claude sandbox and computer file links through the owning conversation's file listing and download endpoint.
- Keep incomplete HTTP 206 media responses out of the downloads folder while the provider is still generating the file.

- Resolve Gemini image_generation_content placeholders from actual provider media records instead of opening placeholder URLs that return 404.
- Make plain web URLs clickable without turning code examples into links; dragging across a link selects text without opening it.

- Retry locked Firefox/Zen cookie reads from a private SQLite snapshot, preserving committed WAL data and leaving the source profile untouched.

- Include Firefox/Zen session-store cookies when importing a profile, rather than reading only persistent SQLite cookies. Read one current recovery snapshot without combining containers or old backups.

- Keep role gutters aligned with the rendered transcript snapshot when toggling F1 help or replacing history, and ignore obsolete message indices safely.
- Allow switching away from and closing the Settings tab with global shortcuts; reopening Settings reuses its existing tab, including while another conversation is running.

- Open message links with the native desktop URL launcher, ignoring a stale BROWSER override that could silently select a removed browser. Add a terminal mouse-protocol regression for rendered links.

- Make Markdown web links clickable in conversation messages, cached history and split panes; preserve link targets during ANSI rendering and scrolling.

- Apply shortcut changes immediately across previously focused controls; replaced keys no longer remain active in cached layouts.

- Allow opening other conversations and the history picker during response generation; keep synchronization independent of streaming.

- Route streaming updates to their original conversation state instead of a shifting tab index. Background responses count toward the concurrency limit.

- Align account creation and removal beneath the account list with equal button widths and shared columns; keep profile verification and logout together below session details, with compact labels in narrow terminals.

- Clear obsolete account/provider filters after local account removal so the remaining history stays visible.
- Request extended terminal key reporting so Shift+Enter inserts a newline and Enter sends, preserve modified Ctrl/Alt shortcuts, and reset keyboard modes on exit. Modified Enter no longer cancels text forms through its Escape prefix.
- Account-row clicks now update the selected row, keyboard focus and managed account together; full row width is clickable.
- Distinguish missing profile-reader dependencies, filesystem permissions, cookie database failures, keyring access and decryption errors without exposing cookie values or raw exceptions.
- Keep default-browser diagnostics out of the terminal UI while reporting launch failures.

### Security

- Scope profile imports to provider authentication cookies, exclude Firefox containers, bound keyring work, and validate candidate sessions before replacing existing account credentials.

## [1.0-beta] - 2026-10-19

First public beta.

### Added

- Independent ChatGPT, Gemini and Claude providers with account-scoped saved web sessions, model catalogs and reasoning effort selection.
- HTTP conversation, history and project operations after explicit login verification; normal operations do not require a running browser.
- A terminal workspace with separate drafts and reading positions, reply indicators, mouse controls and a searchable command palette.
- Up to four panes per split group, click-to-activate across inactive panes, group-only keyboard navigation and close-all-tabs controls.
- ChatGPT/Claude project support and Gemini notebooks with native container identity, instructions, sources and provider-specific creation options.
- New project conversations directly from the details composer, with account-scoped model/effort selectors hidden during project editing.
- Shared project creation, editing, source and permanent-deletion forms, including cross-provider project pickers and direct Yes/No confirmation.
- Account filters and date/name ordering for projects and conversations, expandable project sections and paginated history.
- Multiple account records with one selected account per provider, isolated credentials and explicit login-profile reuse.
- A SQLite archive with ordered messages, published thinking summaries, container memberships, resource metadata and content-addressed local files.
- Bounded caches and background synchronization, replaceable storage/provider mappings, and retention of the last usable data after refresh failures.
- Local extensions with shared actions, services, views, settings, translations, themes and dependency lifecycle.
- JSON and Python themes with semantic colors, Markdown styles and configurable terminal dimensions.
- English, Turkish and Russian interface catalogs, including command descriptions, project/account forms, status messages and bundled extension settings.
- English, Turkish and Russian READMEs with installation, usage, extension/theme development and provider limitations.
- Linux/macOS shell, macOS Finder, Windows batch and PowerShell launchers; Python package metadata for `1.0b0`.

### Changed

- New conversations expose models from selected enabled accounts; existing conversations remain scoped to their original account.
- Model and effort preferences are remembered per account. Provider account catalogs replace global or upgrade-only model listings where availability is reported.
- Project and conversation library visibility is independent of the draft's model; the project membership picker follows the draft account.
- Personal configuration is generated locally from Python defaults and excluded from version control.

### Fixed

- Installed distributions discover all bundled extensions from their package path, including the archive, rather than assuming a source checkout.

- UI stalls while opening large histories: transcript preparation and archive reads run outside the UI event loop, with bounded render reuse.
- Late history and synchronization results overwriting another tab's state, drafts, newer replies or published thinking.
- Local archive failures reporting an already accepted remote response or project update as a remote failure.
- Stale synchronization indicators, old account rows, superseded background callbacks and failed catalog refreshes clearing usable choices.
- Permanent deletion retaining remote records or allowing stale background results to resurrect locally deleted entries; provider readback is required before archive cleanup.
- Empty shared forms, narrow inline project editors, tab sizing, keyboard interception and multiline input handling.
- Help accumulating in transcripts: F1 now toggles it and restores the previous reading position.
- Missing localization at UI boundaries; source-string translations retain dynamic model names, account labels and user content.

### Security

- Remove personal `config.json` from every historical commit while retaining the commit sequence; rewrite and verify signatures with the configured SSH signing key.
- Keep session files private and account-scoped; isolate alternate application roots and tests from real credentials.
- Reject unsupported temporary-mode fallbacks and avoid local conversation snapshots for temporary chats.
- Validate origin ownership and native project writes; never automatically replay ambiguous remote mutations.
- Preserve third-party notices and document that local extensions/Python themes execute trusted code.
