"""Turn selection, prompt editing, retrying, copying, and conversation branching handlers."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import TYPE_CHECKING

from siopechat_backend import MessageRecord, PartRecord, StreamUpdate

from ...state import PaneState
from ._shared import refresh_account_chats_cache

if TYPE_CHECKING:
    from ...app import SiopeApp


async def _h_select(app: SiopeApp, pane: PaneState, _cmd: str, args: list[str]) -> None:
    turns = pane.turns()
    if not turns:
        app.notify_toast("No turns to select.")
        return
    if args:
        try:
            idx = int(args[0])
        except ValueError:
            app.notify_toast("Usage: /select <index>")
            return
        if not (0 <= idx < len(turns)):
            app.notify_toast(f"Turn index out of range (0..{len(turns) - 1}).")
            return
        pane.selected_turn_index = idx
    else:
        pane.selected_turn_index = None if pane.selected_turn_index is not None else len(turns) - 1
    app.sync_ui()


async def _h_turn_action(app: SiopeApp, pane: PaneState, cmd: str, args: list[str]) -> None:
    turns = pane.turns()
    if not turns:
        app.notify_toast("No turns available.")
        return
    arg_text = " ".join(args)
    if pane.selected_turn_index is None:
        pane.selected_turn_index = len(turns) - 1
        pane.pending_action = cmd
        pane.pending_action_arg = arg_text
        app.sync_ui()
        return
    await apply_turn_action(app, cmd, arg_text)


def trim_pane_messages_for_turn(
    pane: PaneState,
    turn_idx: int,
    *,
    keep_user_msg: bool,
    keep_ai_msgs: bool = False,
) -> int:
    """Drop turns after `turn_idx` (and optionally its user/AI messages) before edit/retry/branch."""
    turns = pane.turns()
    kept: list[MessageRecord] = []
    for t_i, (u_m, a_ms) in enumerate(turns):
        if t_i < turn_idx:
            if u_m is not None:
                kept.append(u_m)
            kept.extend(a_ms)
        elif t_i == turn_idx:
            if keep_user_msg and u_m is not None:
                kept.append(u_m)
            if keep_ai_msgs:
                kept.extend(a_ms)
    pane.messages = kept
    return (kept[-1].ordinal + 1) if kept else 0


async def apply_turn_action(app: SiopeApp, cmd: str, arg_text: str = "") -> None:
    """Execute a turn-targeted command (`/copy`, `/edit`, `/retry`, `/branch`) on selected turn."""
    pane = app.workspace.focused
    turns = pane.turns()
    idx = pane.selected_turn_index
    if idx is None or not (0 <= idx < len(turns)):
        return
    user_msg, ai_msgs = turns[idx]
    ai_msg = ai_msgs[-1] if ai_msgs else None

    if cmd == "copy":
        target = arg_text.strip().lower() or "response"
        if target not in {"response", "prompt", "think"}:
            pane.selected_turn_index = None
            app.sync_ui()
            app.notify_toast("Usage: /copy [response|prompt|think]")
            return
        pane.selected_turn_index = None
        if target == "response":
            if ai_msg and ai_msg.text:
                app.copy_to_clipboard(ai_msg.text)
                app.sync_ui()
                app.notify_toast(app.lang.t("toast_copied", what="response"))
            else:
                app.sync_ui()
                app.notify_toast("No AI response on selected turn.")
            return
        if target == "prompt":
            if user_msg and user_msg.text:
                app.copy_to_clipboard(user_msg.text)
                app.sync_ui()
                app.notify_toast(app.lang.t("toast_copied", what="prompt"))
            else:
                app.sync_ui()
                app.notify_toast("No user prompt on selected turn.")
            return
        if ai_msg:
            think = "\n".join(p.text for p in ai_msg.parts if p.kind == "thinking" and p.text)
            if think:
                app.copy_to_clipboard(think)
                app.sync_ui()
                app.notify_toast(app.lang.t("toast_copied", what="thinking"))
                return
        app.sync_ui()
        app.notify_toast("No thinking trace on selected turn.")
        return
    if not pane.chat_id:
        return
    if cmd in {"branch", "branch-split"}:
        if ai_msg is None:
            app.notify_toast("Selected turn has no completed response yet.")
            return
        old_chat_id = pane.chat_id
        old_messages = pane.messages
        old_selected = pane.selected_turn_index
        trim_pane_messages_for_turn(pane, idx, keep_user_msg=True, keep_ai_msgs=True)
        kept_messages = pane.messages
        if cmd == "branch-split":
            pane.messages = old_messages
            pane.selected_turn_index = None
            pane.cancel_edit()
            await app.split_focused("h")
            target_pane = app.workspace.focused
            if target_pane is pane:
                return
            restore_msgs: list[MessageRecord] = []
        else:
            pane.messages = []
            target_pane = pane
            restore_msgs = old_messages
        target_pane.reset_conversation(
            project_id=pane.project_id,
            project_name=pane.project_name,
        )
        target_pane.loading_source = "branch"
        app.sync_ui()

        async def _branch_pipeline() -> None:
            try:
                await asyncio.sleep(0)
                if (
                    target_pane.pane_id not in app.workspace.panes
                    or target_pane.loading_source != "branch"
                ):
                    return
                new_summary = await app.backend.chats.branch(
                    old_chat_id, ai_msg.id, title=arg_text or None
                )
            except asyncio.CancelledError:
                return
            except Exception as exc:
                if (
                    target_pane.pane_id in app.workspace.panes
                    and target_pane.loading_source == "branch"
                ):
                    target_pane.messages = restore_msgs
                    target_pane.selected_turn_index = old_selected if target_pane is pane else None
                    target_pane.loading_source = None
                    app.sync_ui()
                    app.notify_toast(f"Error: {exc}")
                return
            if (
                target_pane.pane_id not in app.workspace.panes
                or target_pane.loading_source != "branch"
            ):
                return
            target_pane.apply_summary(new_summary, project_name=target_pane.project_name)
            target_pane.loading_source = None
            target_pane.messages = [replace(m, chat_id=new_summary.id) for m in kept_messages]
            await refresh_account_chats_cache(app, target_pane.account_key)
            app.sync_ui()
            app.notify_toast(app.lang.t("toast_branched", title=new_summary.title))

        target_pane.loading_task = app._spawn_bg(_branch_pipeline())
        return
    if cmd not in {"retry", "edit"}:
        return
    if cmd == "edit" and user_msg is None:
        app.notify_toast("Load the original prompt before editing this turn.")
        return
    if cmd == "edit" and not arg_text.strip():
        pane.begin_edit(idx, ai_msg.id if ai_msg is not None else None)
        pane.selected_turn_index = None
        pane.pending_action = None
        pane.pending_action_arg = ""
        prompt_txt = user_msg.text if user_msg else ""
        app.composer.load_text(prompt_txt)
        app.composer.set_cursor_from_offset(len(prompt_txt))
        app.composer.focus()
        app.sync_ui()
        app.notify_toast(app.lang.t("toast_edit_mode", index=idx))
        return

    chat_id = pane.chat_id
    generation = pane.conversation_generation
    pane.selected_turn_index = None
    if pane.streaming or app.streams.is_pane_streaming(pane):
        await app.cancel_active_stream(pane)
        if pane.chat_id != chat_id or pane.conversation_generation != generation:
            return
    prompt = arg_text.strip() if cmd == "edit" else (user_msg.text if user_msg else "")
    retry = cmd == "retry" and ai_msg is not None
    if (
        not retry
        and user_msg is not None
        and user_msg.id.startswith("pending_u_")
        and not pane.temporary
    ):
        # A disconnect (or an older daemon) may have left a saved prompt without its ID.
        try:
            window = await app.backend.chats.get_messages(
                chat_id, limit=1, before_ordinal=user_msg.ordinal + 1
            )
        except Exception as exc:
            app.notify_toast(f"Cannot load the original prompt: {exc}")
            return
        if pane.chat_id != chat_id or pane.conversation_generation != generation:
            return
        if window.messages and window.messages[-1].ordinal == user_msg.ordinal:
            stored = window.messages[-1]
            if stored.role != "user" or stored.text != user_msg.text:
                app.notify_toast("This turn has changed. Reload the chat before editing.")
                return
            user_msg = stored

    original = pane.messages
    model, effort = pane.model, pane.effort
    anchor = turns[idx][0] or ai_msg
    position = next((i for i in range(len(original) - 1, -1, -1) if original[i] is anchor), None)
    if position is None:
        app.notify_toast("The selected turn is no longer available.")
        return
    pane.messages = original[: position + int(retry and user_msg is not None)]
    if not retry and user_msg is not None:
        if user_msg.id.startswith("pending_u_"):
            await app._send_prompt(pane, prompt)
            return
        pane.messages.append(
            replace(
                user_msg,
                text=prompt,
                parts=(PartRecord(id="text_0", kind="text", text=prompt),),
                attachments=(),
                model=model,
                effort=effort,
            )
        )

    async def run_turn() -> AsyncIterator[StreamUpdate]:
        # The daemon commits a replacement only after successful generation.
        completed = False
        try:
            if retry and ai_msg is not None:
                updates = app.backend.messages.retry(chat_id, ai_msg.id, model=model, effort=effort)
            elif user_msg is not None:
                updates = app.backend.messages.edit(
                    chat_id, user_msg.id, prompt, model=model, effort=effort
                )
            else:
                return
            async for update in updates:
                completed = completed or update.kind == "completed"
                yield update
        finally:
            if (
                pane.chat_id == chat_id
                and pane.conversation_generation == generation
                and not completed
            ):
                pane.messages = original

    app.start_turn_stream(pane, run_turn)


TURN_HANDLERS = {
    "select": _h_select,
    "copy": _h_turn_action,
    "edit": _h_turn_action,
    "retry": _h_turn_action,
    "branch": _h_turn_action,
    "branch-split": _h_turn_action,
}
