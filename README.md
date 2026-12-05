[![CI][ci-shield]][ci-url]
[![PyPI][pypi-shield]][pypi-url]
[![Python 3.10+][python-shield]][python-url]
[![GPL-3.0-only][license-shield]][license]

**English** | [Türkçe][readme-tr] | [Русский][readme-ru]

# SiopeChat

[Repository][repository] · [Changelog][changelog] · [Latest release][releases] · [GPL-3.0 License][license]

**ChatGPT, Gemini, Claude and Grok web chats in one terminal.**

Keep your chats and projects in one place, or put two replies side by side when you want to compare them.

> SiopeChat is an independent client for web chats. It uses your existing browser session and requires no API key. It doesn’t connect to official developer APIs or run coding agents such as Codex, Claude Code or Google Antigravity CLI. Your account’s model access and usage limits still apply.

[Install][install] · [Updates][updates] · [Connect an account][account] · [Compare providers][providers] · [Performance][performance] · [Dependencies][dependencies]

## Install

You’ll need Python 3.10 or later (except for the Windows `.msi` installer, which bundles Python) and a terminal with Unicode support.

**Recommended (Linux / macOS / Windows via PyPI)**

```sh
uv tool install siopechat
# or with pipx:
pipx install siopechat
# or with pip:
python -m pip install -U siopechat
```

Then run:

```sh
siopechat
```

**macOS (Homebrew)**

```sh
brew install TahsinCr/tap/siopechat
```

**Windows (`winget` or `.msi` — no Python required)**

```powershell
winget install TahsinCr.SiopeChat
```

Or download `siopechat-<version>-win-x64.msi` from [Latest release][releases], install it, and run `siopechat` in Windows Terminal.

**From source**

```sh
git clone https://github.com/TahsinCr/siopechat.git
cd siopechat
uv sync
uv run siopechat
```

To check for updates inside the app, run `/update` (or `/update apply` for `uv tool`, `pipx`, and Linux/macOS `pip`).

## Connect an account

1. Sign in to the provider in the profile you last used in your default browser.
2. In SiopeChat, run `/auth` to auto-import your default browser session, `/auth login <provider>` to sign in via a temporary browser window, or `/account-add <name> <provider> <cookies_path>` to import JSON cookies.
3. Run `/account-verify <account>` whenever a session needs freshness verification or automatic refresh.

## Features

- **Split-pane workspace.** Open up to nine horizontal or vertical panes side by side, inspect details in the collapsible right sidebar (`Ctrl+B`), and restore your layout on restart.
- **Accounts and models.** Switch between accounts (`F3`) and models (`Ctrl+N`) per pane, and set reasoning effort (`Ctrl+E`) on supported models.
- **Streaming, branching & actions.** Stream replies smoothly, jump to any turn (`Ctrl+S`), edit prompts, retry replies, or branch into a side-by-side pane (`/branch-split`) while another stream is running.
- **Projects and notebooks.** Work with ChatGPT and Claude projects, Gemini notebooks, or Grok workspaces—manage instructions, attach/detach files, and move chats.
- **Search, history & downloads.** Search across chats, messages, sources, and artifacts (`Ctrl+F`), export conversations as Markdown/JSON, and download generated files or images.

## Provider capabilities

| In SiopeChat | ChatGPT | Gemini | Claude | Grok |
| --- | --- | --- | --- | --- |
| Streaming, chat history and model selection | Yes | Yes | Yes | Yes |
| Reasoning effort selection | Supported models | Supported models | Supported models | — |
| Edit messages and retry replies | Yes | Yes | Yes | Yes |
| Branch a chat | Yes | Yes | — | — |
| Temporary or incognito chats | Yes | Yes | Yes, outside projects | Yes, outside workspaces |
| Projects | Projects | Gemini notebooks | Projects | Workspaces |
| Project instructions and text or file sources | Yes | Yes | Yes | Yes |
| Move an existing chat into a project | Yes | — | Yes | Yes |
| Chat attachments | Yes | Yes | Yes | Yes |

The table describes SiopeChat’s integration. Model access, editable messages and attachment types depend on the provider, account and conversation. A dash marks an option SiopeChat does not offer for that provider.

## Performance

When you open a saved chat, [SiopeChat Backend][siopechat-backend] loads the local SQLite WAL history (`siopechat.sqlite3`) immediately while running background diff-sync only for changed chats and catalogs. It keeps in-memory chat state bounded with an LRU cache and evicts inactive chats as soon as you switch or close a pane.

In the Textual interface, only the visible viewport turns are rendered eagerly while off-screen turns precompute in background batches, turn caches are cleared immediately on chat switch or `/chat-close`, and bursty provider responses are smoothly paced over ~45 ms ticks while preserving real-time `tok/s` metrics.

## Updates

SiopeChat checks for new PyPI releases in the background on startup and notifies you when a newer version is available. Run `/update` inside the app to view your current version, latest release, detected install method (`SIOPECHAT_INSTALL_METHOD` or automatic detection), and exact upgrade instructions:

- **`uv tool` / `pipx` / `pip` (Linux & macOS):** Run `/update apply` inside SiopeChat (or `uv tool upgrade siopechat` / `pipx upgrade siopechat` / `python -m pip install -U siopechat`).
- **macOS (Homebrew):** `brew upgrade siopechat`
- **Windows (`winget` / `.msi`):** `winget upgrade TahsinCr.SiopeChat`, or download the latest `.msi` from [Latest release][releases].

## Everyday controls

| Shortcut | Action |
| --- | --- |
| **Enter / Shift+Enter** | Send / Insert a new line |
| **Ctrl+N / Ctrl+E** | Select model or reasoning effort |
| **Ctrl+O / Ctrl+T / Ctrl+X t / Ctrl+W** | Open, new, temporary, or close chat |
| **Ctrl+P** | Start a new chat inside a project |
| **Ctrl+X h / Ctrl+X v / Ctrl+X w** | Split horizontally, vertically, or close pane |
| **Ctrl+X 1..9 / Alt+Arrow** | Focus pane by number or direction |
| **Ctrl+B** | Toggle right inspector sidebar |
| **Ctrl+S / Ctrl+F** | Select turn / Search chats, messages, and sources |
| **F1 / F2 / F3** | Open `/help`, `/shortcut`, or `/account-list` |

Use **Ctrl+J** for a new line if your terminal sends **Shift+Enter** as plain **Enter**. On macOS, **Command** can replace **Ctrl** when the terminal forwards it to the app.

Switch language with `/lang` (`en`, `tr`, `ru`) and customize bindings with `/shortcut-edit`.

## Local data

SiopeChat stores history and metadata in `siopechat.sqlite3` under your operating system’s standard config/data/cache directories, and saves downloads to `<OS Downloads>/SiopeChat`. All paths can be overridden with `SIOPECHAT_HOME` (portable root) or `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR`, `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR`, and `SIOPECHAT_SESSIONS_DIR`. Repository launchers (`siopechat.sh` / `siopechat.ps1`) default to `SIOPECHAT_PORTABLE=1`. Temporary chats are excluded from the local archive where supported.

## Dependencies

- [SiopeChat Backend][siopechat-backend] · Async application services, SQLite WAL archive, OS paths, and update checks
- [Textual][textual] · Split-pane terminal interface, keyboard shortcuts, mouse selection, and Markdown rendering
- [FlowCoord][flowcoord] · Background task scopes and lifecycle coordination
- [orjson][orjson] · Fast JSON serialization for configuration, localization, and exports

[ci-shield]: https://img.shields.io/github/actions/workflow/status/TahsinCr/siopechat/ci.yml?branch=main&style=for-the-badge&label=CI
[ci-url]: https://github.com/TahsinCr/siopechat/actions/workflows/ci.yml?query=branch%3Amain
[pypi-shield]: https://img.shields.io/pypi/v/siopechat?style=for-the-badge&logo=pypi&logoColor=white
[pypi-url]: https://pypi.org/project/siopechat/
[python-shield]: https://img.shields.io/badge/Python-3.10%2B-3776AB.svg?style=for-the-badge&logo=python&logoColor=white
[python-url]: https://www.python.org/downloads/
[license-shield]: https://img.shields.io/badge/license-GPL--3.0--only-blue.svg?style=for-the-badge
[readme-tr]: README-TR.md
[readme-ru]: README-RU.md
[repository]: https://github.com/TahsinCr/siopechat
[changelog]: CHANGELOG.md
[releases]: https://github.com/TahsinCr/siopechat/releases/latest
[license]: LICENSE
[siopechat-backend]: https://github.com/TahsinCr/siopechat-backend
[textual]: https://github.com/Textualize/textual
[flowcoord]: https://github.com/TahsinCr/python-flowcoord
[orjson]: https://github.com/ijl/orjson
[install]: #install
[account]: #connect-an-account
[providers]: #provider-capabilities
[performance]: #performance
[updates]: #updates
[dependencies]: #dependencies
