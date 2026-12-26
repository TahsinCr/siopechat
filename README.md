[![CI][ci-shield]][ci-url]
[![PyPI][pypi-shield]][pypi-url]
[![Python 3.10+][python-shield]][python-url]
[![GPL-3.0-only][license-shield]][license]
[![Sponsor][sponsor-shield]][sponsor-url]

**English** | [Türkçe][readme-tr] | [Русский][readme-ru]

# SiopeChat

[Repository][repository] · [Changelog][changelog] · [Latest release][releases] · [SiopeChat Backend][siopechat-backend] · [SiopeChat MCP][siopechat-mcp] · [GPL-3.0 License][license]

**Bring ChatGPT, Gemini, Claude, and Grok web chats together in one keyboard-first terminal workspace.**

Stop juggling browser tabs. Manage all of your AI accounts, projects, and chat history from a single screen, compare answers side by side across different models, jump back into past conversations instantly with a local SQLite archive, and run your entire workflow without leaving the keyboard.

![SiopeChat welcome screen](assets/welcome.gif)

> **Scope note:** SiopeChat is an independent client for web chat sessions. It uses your existing browser sessions and requires **no API keys or extra subscriptions**. It does not connect to official developer APIs and does not replace coding agents such as Codex, Claude Code, or Google Antigravity CLI. Available models, features, and usage limits depend on your web AI subscription and provider account tier.
>
> **Provider & quota note:** ChatGPT and Claude consume unified/work-mode quota and share account usage limits; Gemini maintains a separate web quota.

> **Gemini note:** Google tightened bot checks on Gemini's newer web flow. Because SiopeChat does not run a hidden browser or try to bypass those checks, it uses the established direct web method under the hood. Temporary Gemini chats usually feel fast, while saved chats and follow-ups can occasionally be slower than in a browser or ask you to refresh your login (for example after `code=1097`).

[Highlights][features] · [SiopeChat Ecosystem][ecosystem] · [Installation][install] · [Updates][updates] · [Quick Start][account] · [Provider Capabilities][providers] · [Shortcuts][shortcuts] · [Architecture & Performance][performance] · [Dependencies][dependencies]

---

## Highlights

### Multi-Account Auth (`/auth`, `/auth login`), Model Picker & Provider Tools

Connect **as many web accounts as you need**—across different providers (ChatGPT, Gemini, Claude, Grok) or **multiple accounts on the same provider** (such as personal + work ChatGPT accounts)—without API keys or extra subscriptions, and switch models across them instantly.

![SiopeChat browser authentication and model picker](assets/auth-and-model.gif)

- **Automatic browser import (`/auth`):** Automatically detects and imports logged-in sessions from Firefox and unlocked Chromium-based browsers (Chrome, Edge, Brave, Chromium, Vivaldi, Arc). Target a specific provider, browser, or profile anytime with `/auth [provider] [browser] [profile]`.
- **Temporary browser login (`/auth login <provider> [browser]`):** On Windows, modern Chromium browsers protect cookies with **`v20` / App-Bound Encryption**, which blocks direct offline cookie extraction; some browsers (such as **Safari** or locked running profiles) also cannot be auto-imported. Run `/auth login chatgpt` *(supports `chrome`, `edge`, `brave`, `chromium`, `vivaldi`, `arc`)* to sign in once through a clean temporary browser window—also ideal for adding a second account on the same provider.
- **Manual fallback & unlimited account control:** Using an unsupported browser (e.g. Safari) or custom setup? Export cookies as JSON and import them under any label via `/account-add <name> <provider> <cookies_path>`. Switch accounts per pane with `F3` (`/account-list`), verify/refresh sessions with `/account-verify`, rename with `/account-update`, toggle with `/account-disable` / `/account-enable`, or inspect state with `/account-status`.
- **Model picker, thinking effort & built-in tools:** Switch models across your connected accounts with `Ctrl+N` (`/model`) and adjust thinking effort on supported models with `Ctrl+E` (`/effort`). Enable provider web search, image generation, or Deep Research via `/tool` (`none`, `web`, `research`, `image`), and manage long-running research jobs with `/research` (`start`, `pause`, `cancel`, `wait`).

> *Note (temporary ChatGPT exception):* Work-mode (`-wm`) models currently apply only to standard chats and global-memory projects. In temporary chats or project-only memory projects, SiopeChat automatically switches to the latest compatible `(chatmode)` model (defaulting to `instant` when available) and shows a brief notice.

---

### Live Streaming, Attachments, Detail Sidebar & Artifact Preview

Attach local files, follow responses in real time with live token throughput (`tok/s`) and reasoning blocks, inspect sources in the right detail sidebar, and preview generated code artifacts directly inside your terminal.

![SiopeChat file attachments, live streaming, sidebar, and artifact preview](assets/streaming-and-artifact.gif)

- **File attachments & controlled background streaming:** Attach local files with `/attach` and watch live `tok/s` speed with a streaming sparkline as tokens arrive; press `Esc×2` anytime to stop generation. Active streams keep running in the background when you switch panes, and you can queue your next message while a reply is still streaming.
- **Right detail sidebar (`Ctrl+B`) & in-terminal artifact preview:** Toggle the right sidebar to inspect chat info, projects, cited sources, uploaded attachments, and generated artifacts without leaving your thread. Preview generated code or documents right inside the terminal with `/artifact-open`, or save generated files and images via `/artifact-download` (`/download-list`).
- **Independent folding & turn actions (`Ctrl+S`):** Collapse or expand long user prompts (`Ctrl+R`, `/collapse-prompts`) and model thinking blocks (`Ctrl+X r`, `/thinking`) independently. Select any turn with `Ctrl+S` to copy (`/copy response|prompt|think`), edit (`/edit`), regenerate (`/retry`), or fork into a side pane without interrupting your current thread (`/branch`, `/branch-split`).
- **Clear localized error notices:** Rate limits, overly long prompts, and paused accounts surface as readable notifications in your active language.

---

### Live Voice Dictation, Shortcuts & Audio Transcription

Dictate directly inside your terminal with real-time streaming or transcribe local audio files right at the cursor:

![SiopeChat live voice dictation, vocal-tone equalizer, and /voice commands](assets/voice-dictation.gif)

- **Keyboard shortcuts (`Ctrl+H`, `Enter`, `Esc`):** Toggle dictation anytime with `Ctrl+H` alongside a live vocal-tone-reactive equalizer. Press `Enter` to finish and insert strictly at the **current cursor offset** without altering surrounding text, or press `Esc` to cancel immediately.
- **`/voice` (default & per-session overrides):** Run `/voice` with no arguments to record using your saved defaults (`auto` follows the focused pane's active chat account). Pass `/voice [provider|account] -lang:[lang]` (for example `/voice gemini -lang:tr` or `/voice -lang:en`) to override the STT provider/account and/or language for a single recording.
- **Inspect & update defaults (`/voice-provider`, `/voice-lang`):** Both default to `auto`. Run either command with no arguments to see the current default in a toast notification, or update them persistently with `/voice-provider <auto|account>` *(pins a specific account or tracks the focused chat in `auto` mode)* and `/voice-lang <auto|lang>`.
- **Audio file transcription (`/voice-file`):** Run `/voice-file <path> [provider|account] -lang:[lang]` to transcribe local audio files (`wav`, `mp3`, `ogg`, `webm`, etc.) and insert the text cleanly at the cursor.

---

### Projects, `@` Context Tags, Prompt Templates & Chat Lifecycle

Manage long-running work alongside the projects, reusable context, full-archive search, and chat controls it depends on:

![SiopeChat projects, @ context tags, prompt templates, archive search, and temporary chat](assets/projects-and-tags.gif)

- **Unified project management:** Update instructions (`/project-instructions`), attach or detach reference files (`/project-attach`, `/project-detach`), start a new project chat (`Ctrl+P`), or move an existing conversation into a project (`/chat-move`) across ChatGPT and Claude projects, Gemini notebooks, and Grok workspaces.
- **Chainable `@` context tags & reusable prompt templates:** Reference previous chats, projects, attachments, artifacts, or sources inline with autocompleted, atomic `@chat`, `@project`, `@attach`, `@artifact`, and `@sources` tags. Save frequently used **prompt templates**, system instructions, or text snippets with `/tag-add <tag> <text>` (`/tag-list`, `/tag-remove`) and insert them in any chat with `@<tag>`.
- **Archive search, exports & flexible chat lifecycle:** Search across chats, messages, sources, and artifacts with `Ctrl+F` (`/search`), export conversations as Markdown or JSON (`/chat-download`), start temporary chats that stay out of your local archive with `/chat-temp` (`Ctrl+X t`), and manage conversations with `/chat-rename`, `/chat-delete`, `/chat-copy`, and `/chat-older` without leaving the terminal.

---

### Split-Pane Workspace & Smart Chat Filters

Don't lock yourself into a single model when working through a tough problem. Split your terminal horizontally and vertically into **up to 10 panes** (`#0`–`#9`), compare answers from ChatGPT, Claude, and Gemini side by side, and jump straight to any conversation with smart filters.

![SiopeChat 3-pane split workspace and chat filters](assets/split-panes-and-filters.gif)

- **Instant splitting, navigation, and swapping:** Open a new pane with `Ctrl+X h` (horizontal) or `Ctrl+X v` (vertical), jump across panes with `Ctrl+X 0..9` or `Alt+Arrow`, swap the focused pane in one keystroke via `Ctrl+X s` (`/panel-move`), and close with `Ctrl+X w`.
- **Independent context per pane:** Every pane tracks its own account, model, thinking effort, and active chat—even running two accounts from the same provider side by side—and your layout is restored automatically on restart.
- **Smart chat filtering and on-demand sync:** Filter `/chat-open` (`Ctrl+O`) with `-np` (projectless chats), `-p:<project>`, `-wp:<provider>`, or `-a:<account>` in any argument order; `-wp:<provider>` and `-a:<account>` also work in `/project-chat-open` (`Ctrl+X o`). Refresh a single account or chat anytime with `/sync [account]` or `/chat-sync`.

---

### Background Schedules & Automated Prompts

Run recurring briefs, digests, or one-shot reminders automatically in the background through the shared `siopechat-daemon`—even when no terminal window is open:

![SiopeChat background schedules, live chat picker, and /schedule summary card](assets/schedules.gif)

- **Friendly local-timezone syntax (`/schedule-add`):** Create one-shot or recurring jobs without memorizing UTC cron math. Pass natural positional timing such as `daily 09:00`, `weekdays 08:30`, `weekly 10:00`, `hourly 15`, relative durations (`30m`, `2h`, `1d`), `once 2026-12-30 09:00`, or standard 5-field cron expressions (for example `/schedule-add "Morning Brief" daily 09:00 "Summarize overnight alerts" -tc`).
- **Flexible chat targets, accounts & live pickers:** Route scheduled runs into an existing conversation with the multi-account `-c:` chat picker, open a fresh persistent conversation each run with `-nc`, or keep output out of your archive with `-tc` (temporary chat). Pin a specific account, model, thinking effort, or desktop notification setting anytime via `-a:`, `-m:`, `-e:`, and `-n:on|off`.
- **Inspect, pause, edit & control offline catch-up (`/schedule`, `/schedule-edit`, `/schedule-enable`, `/schedule-disable`, `/schedule-delete`, `/schedule-missed`):** Open a live Markdown summary card with `/schedule` (`/schedule-list`), update schedules in place via `/schedule-edit`, pause or resume them without deleting via `/schedule-disable` and `/schedule-enable`, remove them with `/schedule-delete`, and choose whether missed runs while offline are skipped or executed once via `/schedule-missed <skip|run_once>` (or per job with `-ms:`).
- **Optional daemon boot autostart (`/backend-autostart`):** Enable `/backend-autostart on` so `siopechat-daemon` starts automatically on login and keeps your schedules running reliably across Linux, macOS, and Windows.

---

### 9 Built-In Themes, 24 Languages & Custom Shortcuts

Tailor SiopeChat to your terminal aesthetic and muscle memory in seconds:

![SiopeChat themes and live language switching](assets/themes-and-languages.gif)

- **9 built-in themes (`/theme`):** Ships with `amethyst` (default), `amethyst-clear` (transparent terminal background), `amethyst-obsidian`, `amber`, `cyber`, `neon`, `original`, `serika`, and `sunset`. Add your own hex JSON theme packs under `<config_dir>/themes`.
- **24 built-in languages (`/lang`):** **English** (`en`), **Türkçe** (`tr`), **Azərbaycanca** (`az`), **Türkmençe** (`tk`), **Русский** (`ru`), **简体中文** (`zh`), **繁體中文** (`zh-tw`), **Español** (`es`), **Deutsch** (`de`), **Français** (`fr`), **Português** (`pt`), **日本語** (`ja`), **한국어** (`ko`), **Italiano** (`it`), **Polski** (`pl`), **Українська** (`uk`), **Bahasa Indonesia** (`id`), **Nederlands** (`nl`), **Tiếng Việt** (`vi`), **Svenska** (`sv`), **Čeština** (`cs`), **Română** (`ro`), **Magyar** (`hu`), and **Suomi** (`fi`). Detects your OS locale automatically on first launch, and supports custom JSON language packs under `<config_dir>/lang`.
- **Customizable keybindings (`/shortcut-edit`):** Remap any non-system action to your preferred key combination and reset to defaults anytime with `/shortcut-reset`.

---

## The SiopeChat Ecosystem

SiopeChat is more than a standalone terminal app—it is a modular family sharing the same local database, browser sessions, and project structure:

![Live sync between SiopeChat and Claude Code via SiopeChat MCP](assets/mcp-side-by-side-sync.gif)

| Component | Role | Status / When to Use It |
| --- | --- | --- |
| **SiopeChat Desktop** | Native desktop application | *Future* — graphical desktop client powered by the shared backend |
| **SiopeChat Mobile** | Mobile application (iOS / Android) | *Future* — on-device client with optional remote server sync |
| **[SiopeChat][repository]** *(this repo)* | Split-pane Textual terminal workspace | Daily multi-model chatting, side-by-side comparisons, project work, and research |
| **[SiopeChat MCP][siopechat-mcp]** | Standard, token-efficient Model Context Protocol (MCP) server | Connecting coding agents like Antigravity, Claude Code, Cursor, or Codex directly to your local SiopeChat accounts, chat histories, projects, and Deep Research workflows |
| **SiopeChat Bridge** | External messaging integrations (Telegram, Discord, `ntfy`) | *Future* — optional bridge for remote chat and scheduled notifications |
| **SiopeChat Server** | Self-hosted multi-device wrapper (Docker / HTTP + WebSocket) | *Future* — secure remote access and multi-device synchronization |
| **[SiopeChat Backend][siopechat-backend]** | Shared backend engine & SDKs | Building your own interface, automation scripts, or bots on top of SiopeChat |

All three share the same `siopechat.sqlite3` store and session configuration—an account you connect in the terminal is immediately available to the MCP server as well.

---

## Installation

Any modern terminal with Unicode support works. **Python 3.10+** is required for all install methods except the Windows `.msi` installer, which bundles Python.

### PyPI (`uv`, `pipx`, or `pip`) — Linux / macOS / Windows

```sh
# with uv (recommended):
uv tool install siopechat

# or with pipx:
pipx install siopechat

# or directly with pip:
python -m pip install -U siopechat
```

### Homebrew (macOS and Linux)

```sh
brew install TahsinCr/tap/siopechat
```

### Windows (`winget` or `.msi` — No Python Required)

```powershell
winget install TahsinCr.SiopeChat
```

Alternatively, download and run `siopechat-<version>-win-x64.msi` from [Latest release][releases], then launch `siopechat` in Windows Terminal.

<details>
<summary><strong>Install from source or Arch Linux (PKGBUILD)</strong></summary>

**From source (with `uv`):**

```sh
git clone https://github.com/TahsinCr/siopechat.git
cd siopechat
uv sync
uv run siopechat
```

The repository launchers (`siopechat.sh` / `siopechat.ps1`) default to portable mode (`SIOPECHAT_PORTABLE=1`, storing data in `.siopechat/`). Arch Linux users can build directly from the [`PKGBUILD`](PKGBUILD) in the repository root.

</details>

Once installed, start SiopeChat:

```sh
siopechat
```

---

## Updates

SiopeChat checks PyPI in the background on startup. When a newer release is available:

- A **`!new vX.Y.Z`** badge appears next to the version on the welcome screen.
- A localized toast notification alerts you in your active language.

Run `/update` anytime to check for updates and automatically upgrade (`uv tool`, `pipx`, or POSIX `pip`) or display your upgrade command for external package managers *(and `/news` to read the changelog)*:

- **`uv tool` / `pipx` / `pip` (Linux and macOS):** Run `/update` inside the app *(or `uv tool upgrade siopechat` / `pipx upgrade siopechat` / `python -m pip install -U siopechat`)*.
- **Homebrew (macOS and Linux):** `brew upgrade siopechat`
- **Windows (`winget` / `.msi`):** `winget upgrade TahsinCr.SiopeChat` or install the latest `.msi` from [Latest release][releases].

---

## Quick Start: Connecting Accounts

Connect as many accounts as you want—across different providers or multiple accounts on the same provider:

1. **Sign in through your browser:** Log in to your ChatGPT, Gemini, Claude, or Grok accounts in your default browser (or across separate browser profiles).
2. **Import sessions into SiopeChat:** Inside the app, use one of the following:
   - `/auth` — Automatically detects and imports sessions from your default browser. Target a specific provider, browser, or profile with `/auth [provider] [browser] [profile]` *(for example, importing a second ChatGPT account from another Chrome profile)*.
   - `/auth login <provider>` — Opens a temporary browser window for a clean login (especially useful on Windows with `v20` / App-Bound cookie encryption or when adding extra accounts).
   - `/account-add <name> <provider> <cookies_path>` — Manually imports an account from an exported JSON cookie file under a custom label.
3. **Verify and manage sessions:** Run `/account-verify <account>` anytime to check session freshness or trigger an automatic refresh, and `/account-update <account> <new_name>` to rename an account label.

As soon as an account connects, its model catalog and chat list sync automatically in the background—no restart needed.

---

## Provider Capabilities

| In SiopeChat | ChatGPT | Gemini | Claude | Grok |
| --- | --- | --- | --- | --- |
| Live streaming, chat history, and model picker | Yes | Yes | Yes | Yes |
| Thinking effort selection | Supported models | Supported models | Supported models | — |
| Message editing and response regeneration | Yes | Yes | Yes | Yes |
| Conversation branching (`/branch`, `/branch-split`) | Yes | Yes | — | — |
| Temporary or private chat (`/chat-temp`) | Yes | Yes | Outside projects | Outside workspaces |
| Projects | Projects | Gemini notebooks | Projects | Workspaces |
| Project instructions, text, and file sources | Yes | Yes | Yes | Yes |
| Move existing chat into a project (`/chat-move`) | Yes | — | Yes | Yes |
| File attachments in chat (`/attach`) | Yes | Yes | Yes | Yes |

> This table summarizes what each provider supports inside SiopeChat. Available models, editable messages, and accepted file types depend on the provider, account tier, and conversation. A dash (`—`) indicates the option is not exposed in SiopeChat.

---

## Common Shortcuts

| Shortcut | Action |
| --- | --- |
| **Enter** / **Shift+Enter** | Send message / Insert newline *(fallback: **Ctrl+J**)* |
| **Ctrl+N** / **Ctrl+E** | Pick model or thinking effort |
| **Ctrl+O** / **Ctrl+T** / **Ctrl+X t** / **Ctrl+W** | Open chat, start new/temporary chat, or close chat |
| **Ctrl+P** / **Ctrl+X o** | Start new project chat / Open existing project chat |
| **Ctrl+X h** / **Ctrl+X v** / **Ctrl+X w** | Split horizontally/vertically or close focused pane |
| **Ctrl+X 0..9** / **Alt+Arrow** / **Ctrl+X s** | Focus pane by index or direction / Swap panes |
| **Ctrl+B** | Toggle right detail sidebar |
| **Ctrl+R** / **Ctrl+X r** | Collapse/expand user prompts / Thinking blocks |
| **Ctrl+S** / **Ctrl+F** | Select turn (`/copy`, `/edit`, `/retry`, `/branch`) / Search archive |
| **Ctrl+H** | Start or finish voice dictation (`/voice` · `Enter` inserts at cursor, `Esc` cancels) |
| **F1** / **F2** / **F3** | Open `/help`, `/shortcut`, or `/account-list` |

On macOS, if your terminal forwards **Command** to the app, you can use **Command** in place of **Ctrl**. Press `F2` (`/shortcut`) to view all bindings or `/shortcut-edit` to customize them.

---

## Architecture and Performance

### Local-First Data Flow and Memory Discipline

When you open a saved conversation, [SiopeChat Backend][siopechat-backend] loads history immediately from the local SQLite `WAL` archive (`siopechat.sqlite3`) and runs incremental **diff-sync** in the background only for changed chats and catalogs.

- **Bounded memory footprint:** Active chats stay in a bounded LRU cache; switching or closing a chat (`/chat-close`) promptly drops stale conversation data and render caches.
- **Lazy, off-thread rendering:** In the Textual UI, only visible turns render immediately while remaining turns precompute off the UI thread.
- **Smooth stream pacing:** Large response chunks from providers are paced onto the screen in ~45 ms steps without skewing real `tok/s` measurements, and clipboard writes run off the UI loop so copying long outputs never stalls input.

### Local Data and Environment Variables

SiopeChat stores history, settings, and metadata in `siopechat.sqlite3` inside your OS standard `config`/`data`/`cache` directories, and saves downloads and artifacts to `<OS Downloads>/SiopeChat`. Supported temporary chats are never written to the local archive.

Every path can be customized via environment variables:

- `SIOPECHAT_HOME` — Single portable root directory for all SiopeChat data
- `SIOPECHAT_PORTABLE=1` — Used by repository launchers to store data under `.siopechat/`
- `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR` — Override individual OS/XDG directories
- `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR`, `SIOPECHAT_SESSIONS_DIR` — Redirect downloads, artifacts, and session files separately

---

## Dependencies

SiopeChat is built as a clean layered stack:

- **[SiopeChat Backend][siopechat-backend]** — Async application services, SQLite `WAL` archive, OS directory layout, and install-aware update checks
  - **[WebAI Provider][webai-provider]** — Independent Python clients for ChatGPT, Gemini, Claude, and Grok web sessions, browser cookie extraction, and CDP login flow
  - **Flow Family** — [FlowCoord][flowcoord] *(concurrency, resilience, scheduling, and resource ownership)*, [FlowEvent][flowevent] *(in-process event delivery)*, and [FlowPipeline][flowpipeline] *(synchronous and asynchronous data/stream pipelines)*
- **[Textual][textual]** — Split-pane terminal UI, extended keyboard protocol, mouse selection, and Markdown rendering
- **[FlowCoord][flowcoord]** — Background task scopes and lifecycle coordination in the TUI layer
- **[sounddevice][sounddevice]** — Low-latency cross-platform microphone capture (with native CLI recorder fallback)
- **[orjson][orjson]** — Fast JSON serialization for settings, theme/language packs, and exports

[ci-shield]: https://img.shields.io/github/actions/workflow/status/TahsinCr/siopechat/ci.yml?branch=main&style=for-the-badge&label=CI
[ci-url]: https://github.com/TahsinCr/siopechat/actions/workflows/ci.yml?query=branch%3Amain
[pypi-shield]: https://img.shields.io/pypi/v/siopechat?style=for-the-badge&logo=pypi&logoColor=white
[pypi-url]: https://pypi.org/project/siopechat/
[python-shield]: https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/downloads/
[license-shield]: https://img.shields.io/badge/license-GPL--3.0--only-blue.svg?style=for-the-badge
[sponsor-shield]: https://img.shields.io/badge/Sponsor-EA4AAA?style=for-the-badge&logo=githubsponsors&logoColor=white
[sponsor-url]: https://github.com/sponsors/TahsinCr
[readme-tr]: README-TR.md
[readme-ru]: README-RU.md
[repository]: https://github.com/TahsinCr/siopechat
[changelog]: CHANGELOG.md
[releases]: https://github.com/TahsinCr/siopechat/releases/latest
[license]: LICENSE
[siopechat-backend]: https://github.com/TahsinCr/siopechat-backend
[siopechat-mcp]: https://github.com/TahsinCr/siopechat-mcp
[webai-provider]: https://github.com/TahsinCr/webai-provider
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[flowevent]: https://github.com/TahsinCr/python-flowevent
[flowpipeline]: https://github.com/TahsinCr/python-flowpipeline
[orjson]: https://github.com/ijl/orjson
[sounddevice]: https://python-sounddevice.readthedocs.io/
[features]: #highlights
[ecosystem]: #the-siopechat-ecosystem
[install]: #installation
[account]: #quick-start-connecting-accounts
[providers]: #provider-capabilities
[shortcuts]: #common-shortcuts
[updates]: #updates
[performance]: #architecture-and-performance
[dependencies]: #dependencies
