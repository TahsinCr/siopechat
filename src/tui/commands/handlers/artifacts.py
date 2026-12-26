"""Attachment, artifact preview, and downloads command handlers."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ...markdown import format_preview_card_body
from ...state import EphemeralCard, PaneState
from ._shared import find_artifact

if TYPE_CHECKING:
    from ...app import SiopeApp


async def _h_attach(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /attach <path>")
        return
    p = Path(" ".join(args)).expanduser()
    if not p.exists() or not p.is_file():
        app.notify_toast(f"File not found: {p}")
        return
    pane.pending_attachments.append(p.resolve())
    app.notify_toast(f"Attached {p.name}.")
    app.sync_ui()


async def _h_attach_remove(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /attach-remove <name>")
        return
    target = " ".join(args)
    before_len = len(pane.pending_attachments)
    pane.pending_attachments = [p for p in pane.pending_attachments if p.name != target]
    app.notify_toast(
        f"Removed {target}."
        if len(pane.pending_attachments) < before_len
        else f"Not pending: {target}"
    )
    app.sync_ui()


async def _h_attach_clear(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.pending_attachments.clear()
    app.notify_toast("Cleared pending attachments.")
    app.sync_ui()


async def _h_attach_download(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args or not pane.chat_id:
        app.notify_toast("Usage: /attach-download <name> inside an open chat.")
        return
    dl = await app.backend.downloads.download_user_attachment(pane.chat_id, " ".join(args))
    app.completion_cache.invalidate("downloads")
    app.notify_toast(app.lang.t("toast_saved", what=dl.name))


async def _h_artifact_list(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    seen: list[str] = []
    seen_names: set[str] = set()
    for msg in reversed(pane.messages):
        for art in msg.artifacts:
            if art.name not in seen_names:
                seen_names.add(art.name)
                seen.append(f"- `{art.name}` ({art.mime_type})")
    body = "\n".join(seen) or "(no artifacts in current chat)"
    pane.ephemeral_card = EphemeralCard(title="Artifacts", body=body, kind="help")
    app.sync_ui()


async def _h_artifact_open_or_dl(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    if not args or not pane.chat_id:
        app.notify_toast(f"Usage: /{cmd} <filename>")
        return
    art_name = " ".join(args)
    art = find_artifact(pane.messages, art_name)
    if art is None:
        app.notify_toast(f"Artifact not found: {art_name}")
        return
    if cmd == "artifact-download":
        dl = await app.backend.downloads.download_artifact(pane.chat_id, art.id)
        app.completion_cache.invalidate("downloads")
        app.notify_toast(app.lang.t("toast_saved", what=dl.name))
        return
    if not art.local_path:
        dl = await app.backend.downloads.download_artifact(pane.chat_id, art.id)
        app.completion_cache.invalidate("downloads")
        preview = await app.backend.downloads.read_preview(dl.path)
    else:
        preview = await app.backend.downloads.read_preview(art.local_path)
    title, body, lang_name = format_preview_card_body(preview)
    pane.ephemeral_card = EphemeralCard(title=title, body=body, kind="preview", language=lang_name)
    app.sync_ui()


async def _h_artifact_close(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    pane.ephemeral_card = None
    app.sync_ui()
    app.schedule_precreate_chat(pane)


async def _h_downloads(app: SiopeApp, pane: PaneState, _cmd: str, _args: list[str]) -> None:
    dls = await app.completion_cache.get_downloads(app.backend)
    if not dls:
        pane.ephemeral_card = EphemeralCard(
            title="Downloads", body="(no downloads yet)", kind="list"
        )
    else:
        lines = [f"- `{d.name}` (`{d.id}` · {d.size_bytes} B) — `{d.path}`" for d in dls]
        pane.ephemeral_card = EphemeralCard(title="Downloads", body="\n".join(lines), kind="help")
    app.sync_ui()


async def _h_download_remove(app: SiopeApp, _pane: PaneState, _cmd: str, args: list[str]) -> None:
    if not args:
        app.notify_toast("Usage: /download-remove <id>")
        return
    deleted = await app.backend.downloads.remove(args[0], delete_file=True)
    app.completion_cache.invalidate("downloads")
    if deleted:
        app.notify_toast(f"Removed download {args[0]}.")
    else:
        app.notify_toast(f"Download not found: {args[0]}.")


ARTIFACT_HANDLERS = {
    "attach": _h_attach,
    "attach-remove": _h_attach_remove,
    "attach-clear": _h_attach_clear,
    "attach-download": _h_attach_download,
    "artifact": _h_artifact_list,
    "artifact-open": _h_artifact_open_or_dl,
    "artifact-download": _h_artifact_open_or_dl,
    "artifact-close": _h_artifact_close,
    "download-list": _h_downloads,
    "download-remove": _h_download_remove,
}
