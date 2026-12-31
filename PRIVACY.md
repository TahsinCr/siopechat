# Privacy Policy — SiopeChat

Last updated: 2027-01-01

SiopeChat is a local-first terminal client for web AI services. There is no SiopeChat cloud server, no user account with the author, and no built-in analytics, crash reporting, or telemetry.

## What SiopeChat stores locally

When you use SiopeChat, the shared local backend (`siopechat-daemon`) stores data under `~/.siopechat` (or your custom `SIOPECHAT_*` directory overrides / portable folder):

- **Account credentials and session state:** Cookies and session tokens for the providers you sign in to, encrypted at rest in `data/siopechat.sqlite3` with ChaCha20-Poly1305 using a locally generated key in `data/master.key`.
- **Conversation and project data:** Chat titles, messages, reasoning traces (when returned), sources, project metadata, project instructions, tags, and scheduled prompt definitions in `data/siopechat.sqlite3`.
- **Files and artifacts:** Uploaded attachment metadata, cached artifacts under `data/artifacts/`, and files you explicitly download under `~/Downloads/SiopeChat` (or `SIOPECHAT_DOWNLOADS_DIR`).
- **Configuration:** Theme, language, shortcuts, defaults, and optional update-check cache under `config/` and the OS cache directory (`~/.cache/siopechat` on Linux, or `SIOPECHAT_CACHE_DIR`).

## Network transmissions and third-party providers

SiopeChat only makes network requests needed for features you use:

- **AI providers you connect:** Prompts, follow-up edits, attachments, audio for voice dictation, and sync requests go directly over HTTPS from your machine to the provider accounts you configure:
  - OpenAI (ChatGPT — `chatgpt.com`)
  - Google (Gemini — `gemini.google.com`)
  - Anthropic (Claude — `claude.ai`)
  - xAI (Grok — `grok.com`)
- **Update checks:** Optional version checks query PyPI (`pypi.org`) and link to GitHub Releases (`github.com/TahsinCr/siopechat/releases`).
- **MCP clients (if installed):** If you also run `siopechat-mcp`, it reads from the same local `siopechat-daemon` over a local Unix socket or Windows Named Pipe and passes only the tool results requested by the MCP client you connect (such as Claude Code, Cursor, Codex, Gemini CLI, or Antigravity). Those clients have their own privacy policies.

Data sent to an AI provider or MCP client is governed by that service's privacy policy and terms, not this document.

## How credentials are collected and protected

- You can sign in either by importing a cookie file, reading an existing browser profile cookie database, or completing login in a temporary browser window opened on your machine (`/auth login`).
- Stored cookies and tokens are encrypted with ChaCha20-Poly1305 AEAD using `data/master.key` and written atomically.
- On POSIX systems, application directories are created with owner-only permissions (`0o700`) and sensitive files use private file permissions. On Windows, storage lives in your user profile directory and relies on Windows account ACLs.
- Local daemon IPC uses a user-scoped Unix domain socket or Windows Named Pipe derived from the data directory path.

## Retention and deletion

All local data stays on your machine until you delete it:

- Removing an account (`/account-delete`) deletes the account record, its encrypted credentials, and cascades removal to its cached projects, chats, and messages in SQLite.
- Deleting individual chats, projects, schedules, tags, or downloaded files removes them from local storage (and from the remote provider when supported by the corresponding command).
- Uninstalling the app does not automatically wipe `~/.siopechat` so your local archive is preserved across upgrades. To erase everything locally, stop `siopechat-daemon` and delete `~/.siopechat` (plus `~/Downloads/SiopeChat` and your OS cache folder if you used them).
- Deleting data locally does not remove copies already stored by external AI providers or MCP clients.

## User controls

- Choose which accounts to add, disable, verify, or remove.
- Redirect storage directories using `SIOPECHAT_CONFIG_DIR`, `SIOPECHAT_DATA_DIR`, `SIOPECHAT_CACHE_DIR`, `SIOPECHAT_DOWNLOADS_DIR`, `SIOPECHAT_ARTIFACTS_DIR`, or portable mode.
- Control scheduled prompt execution, missed-run behavior, and daemon boot autostart.
- If you attach `siopechat-mcp`, restrict which accounts, projects, chats, and write actions MCP clients may access via `mcp-policy.json` or `.siopechat/policy.json` (invalid policies fail closed to `deny`).
- The full source code is public under GPL-3.0 at https://github.com/TahsinCr/siopechat.

## Changes and contact

Changes to this policy are committed directly to this file in the repository. For privacy questions or security reports, open an issue at https://github.com/TahsinCr/siopechat/issues.
