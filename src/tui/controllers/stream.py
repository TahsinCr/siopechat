"""Prompt submission, active stream orchestration, cancellation, and title sync controller."""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any

from siopechat_backend import (
    MessageRecord,
    PartRecord,
    StreamUpdate,
    UserAttachmentRecord,
)

from ..commands.handlers import apply_turn_action, execute_command, trim_pane_messages_for_turn
from ..commands.tags import expand_tags_for_send
from ..markdown import format_tool_trace_line
from ..state import PaneState

if TYPE_CHECKING:
    from ..app import SiopeApp


class StreamController:
    """Owns composer prompt submission, edit-resubmit, stream updates, and title sync."""

    def __init__(self, app: SiopeApp) -> None:
        self.app = app

    async def safe_sync_chat(self, chat_id: str) -> None:
        with contextlib.suppress(Exception):
            await self.app.backend.chats.sync_chat(chat_id)

    async def delayed_title_sync(self, chat_id: str, delay: float = 2.5) -> None:
        await asyncio.sleep(delay)
        if not self.app.streams.is_closed:
            await self.safe_sync_chat(chat_id)

    async def submit_composer(self, raw_text: str) -> None:
        app = self.app
        if app.streams.is_closed:
            return
        app.picker.show_model(None)
        pane = app.workspace.focused
        pane.ephemeral_card = None

        atoms = app.composer.current_atoms()
        app.composer.load_text("")
        app.composer.accepted_tag_raws.clear()
        app.composer.styles.height = 1

        stripped = raw_text.strip()
        if stripped:
            app.composer.record_history(stripped)
        if stripped.startswith("/"):
            await execute_command(app, stripped)
            return

        if not stripped and not pane.pending_attachments:
            if pane.selected_turn_index is not None and pane.pending_action is not None:
                act = pane.pending_action
                arg = pane.pending_action_arg
                pane.pending_action = None
                pane.pending_action_arg = ""
                await apply_turn_action(app, act, arg)
                return
            if pane.cancel_edit():
                app.notify_toast(app.lang.t("toast_edit_cancelled"))
            app.sync_ui()
            return

        expanded = await expand_tags_for_send(
            stripped,
            atoms,
            backend=app.backend,
            account_key=pane.account_key,
            active_chat_id=pane.chat_id,
        )
        if pane.editing_turn_index is not None or pane.editing_ai_msg_id is not None:
            if pane.streaming:
                await self.cancel_active_stream(pane)
            edit_ai_id = pane.editing_ai_msg_id
            edit_idx = pane.editing_turn_index
            pane.cancel_edit()
            if edit_idx is not None:
                next_ord = trim_pane_messages_for_turn(pane, edit_idx, keep_user_msg=False)
            else:
                next_ord = (pane.messages[-1].ordinal + 1) if pane.messages else 0
            if edit_ai_id is None:
                await app._send_prompt(pane, expanded)
                return
            pane.messages.append(
                MessageRecord(
                    id=f"pending_u_{int(time.time() * 1000)}",
                    chat_id=pane.chat_id or "",
                    ordinal=next_ord,
                    role="user",
                    text=expanded,
                    parts=(PartRecord(id="text_0", kind="text", text=expanded),),
                    model=pane.model,
                    effort=pane.effort,
                )
            )
            app.start_turn_stream(
                pane,
                lambda: app.backend.messages.edit(
                    pane.chat_id or "",
                    edit_ai_id,
                    expanded,
                    model=pane.model,
                    effort=pane.effort,
                ),
            )
            return
        await app._send_prompt(pane, expanded)

    def schedule_precreate_chat(self, pane: PaneState) -> None:
        """Prepare a temporary chat handle in background without persisting empty chats."""
        app = self.app
        if pane.pending_create_task is not None and not pane.pending_create_task.done():
            pane.pending_create_task.cancel()
        pane.pending_create_task = None
        if (
            not pane.temporary
            or not pane.account_key
            or pane.chat_id is not None
            or app.streams.is_closed
        ):
            return
        acc_key = pane.account_key
        is_temp = pane.temporary
        proj_id = pane.project_id
        proj_name = pane.project_name
        title = pane.chat_title or "Temp Chat"

        async def _precreate() -> None:
            try:
                summary = await app.backend.chats.create(
                    acc_key,
                    title=title,
                    project_id=proj_id,
                    temporary=is_temp,
                )
            except Exception:
                return
            if (
                pane.chat_id is None
                and pane.account_key == acc_key
                and pane.temporary == is_temp
                and pane.project_id == proj_id
            ):
                pane.apply_summary(summary, project_name=proj_name)
                app.sync_ui()

        pane.pending_create_task = app._spawn_bg(_precreate())

    async def send_prompt(self, pane: PaneState, prompt: str) -> None:
        app = self.app
        if not pane.account_key:
            app.notify_toast(app.lang.t("no_accounts_hint"))
            app.sync_ui()
            return

        attachments = list(pane.pending_attachments)
        pane.pending_attachments.clear()
        ordinal = (pane.messages[-1].ordinal + 1) if pane.messages else 0
        att_records = tuple(
            UserAttachmentRecord(id=f"pending_att_{idx}", name=p.name, local_path=str(p))
            for idx, p in enumerate(attachments)
        )
        user_msg = MessageRecord(
            id=f"pending_u_{int(time.time() * 1000)}",
            chat_id=pane.chat_id or "",
            ordinal=ordinal,
            role="user",
            text=prompt,
            parts=(PartRecord(id="text_0", kind="text", text=prompt),),
            attachments=att_records,
            model=pane.model,
            effort=pane.effort,
        )
        pane.messages.append(user_msg)

        async def _stream_send() -> Any:
            if pane.chat_id is None:
                pending = pane.pending_create_task
                if pending is not None and not pending.done():
                    with contextlib.suppress(Exception):
                        await pending
                if pane.chat_id is None:
                    title = pane.chat_title.strip() or prompt.strip()[:40] or "New Chat"
                    summary = await app.backend.chats.create(
                        pane.account_key or "",
                        title=title,
                        project_id=pane.project_id,
                        temporary=pane.temporary,
                    )
                    pane.apply_summary(summary, project_name=pane.project_name)
                    app.sync_ui(pane_id=pane.pane_id)
            async for upd in app.backend.messages.send(
                pane.chat_id or "",
                prompt,
                model=pane.model,
                effort=pane.effort,
                attachments=attachments or None,
                tool=pane.active_tool,
            ):
                yield upd

        app.start_turn_stream(pane, _stream_send)

    def start_turn_stream(self, pane: PaneState, coro_factory: Any) -> None:
        app = self.app
        stream_key = pane.chat_id or pane.pane_id
        pane.streaming = True
        pane.clear_live_stream()
        pane.live_tok_s = 0.0
        pane.live_duration = 0.0
        pane.live_spark = []
        app.sync_ui()

        seen_tool_lines: dict[str, str] = {}
        last_ui_sync = 0.0

        async def _on_update(cid: str, upd: StreamUpdate) -> None:
            nonlocal last_ui_sync
            target = app._pane_for_chat(cid)
            if target is None or app.streams.is_closed:
                return
            immediate = False
            if upd.kind == "thinking_delta":
                target.pending_live_thinking += upd.delta
            elif upd.kind == "thinking_replace":
                target.pending_live_thinking = ""
                target.live_thinking = upd.text
                immediate = True
            elif upd.kind == "thinking_end":
                target.pending_live_thinking = ""
                if upd.text:
                    target.live_thinking = upd.text
                immediate = True
            elif upd.kind == "text_delta":
                target.pending_live_text += upd.delta
            elif upd.kind in {"text_replace", "text_end"}:
                target.pending_live_text = ""
                if upd.text:
                    target.live_text = upd.text
                immediate = True
            elif upd.kind == "tool":
                pid = upd.part_id or f"t_{len(seen_tool_lines)}"
                line = format_tool_trace_line(upd.metadata, upd.text or upd.delta)
                if line and seen_tool_lines.get(pid) != line:
                    seen_tool_lines[pid] = line
                    prefix = "\n" if target.pending_live_thinking or target.live_thinking else ""
                    target.pending_live_thinking += f"{prefix}{line}\n"
                    immediate = True
            elif upd.kind == "rate_limited":
                app.notify_toast("Rate limited — retrying / backing off…")
            elif upd.kind == "account_paused":
                app.notify_toast("Account paused / quota exceeded.")
            elif upd.kind == "research_plan" and upd.research:
                app.notify_toast(
                    f"Research plan ready: {upd.research.plan_title or ''} (run /research-start)"
                )

            if upd.tokens_per_second is not None:
                target.live_tok_s = upd.tokens_per_second
            if upd.duration_seconds is not None:
                target.live_duration = upd.duration_seconds
            if "spark" in upd.metadata and isinstance(upd.metadata["spark"], list):
                target.live_spark = list(upd.metadata["spark"])
            if upd.kind == "completed" and upd.message is not None:
                target.flush_pending_stream()
                self.merge_completed_message(target, upd.message)
                immediate = True
            now_t = time.monotonic()
            if immediate or (now_t - last_ui_sync) >= 0.045:
                last_ui_sync = now_t
                app.sync_ui(pane_id=target.pane_id)

        async def _on_done(
            cid: str,
            upd: StreamUpdate | None,
            *,
            provisional: bool,
            has_queued: bool = False,
        ) -> None:
            target = app._pane_for_chat(cid)
            if provisional and upd is not None and upd.message is not None and target is not None:
                target.flush_pending_stream()
                if has_queued:
                    target.clear_live_stream()
                else:
                    target.streaming = False
                self.merge_completed_message(target, upd.message)
                app.sync_ui(pane_id=target.pane_id)
                return
            if not provisional:
                if app.streams.is_streaming(cid):
                    return
                if target is not None:
                    target.streaming = False
                    target.clear_live_stream()
                    app.sync_ui(pane_id=target.pane_id)
                    if not target.temporary and (target.chat_id or cid):
                        sync_cid = target.chat_id or cid
                        app._spawn_bg(self.safe_sync_chat(sync_cid))
                        if len(target.messages) <= 2:
                            app._spawn_bg(self.delayed_title_sync(sync_cid))
                elif cid and not cid.startswith("pane_"):
                    await app.backend.chats.evict(cid)

        async def _on_error(cid: str, exc: Exception) -> None:
            target = app._pane_for_chat(cid)
            if target is not None:
                target.streaming = False
                target.clear_live_stream()
                if (
                    target.chat_id is None
                    and target.messages
                    and target.messages[-1].id.startswith("pending_u_")
                ):
                    target.messages.pop()
                app.sync_ui(pane_id=target.pane_id)
            app.notify_toast(f"Stream error: {exc}")

        app.streams.start_stream(
            stream_key,
            coro_factory,
            on_update=_on_update,
            on_done=_on_done,
            on_error=_on_error,
        )

    async def cancel_active_stream(self, pane: PaneState) -> None:
        """Cancel and await any active stream on `pane` before send/edit/retry."""
        if not pane.streaming:
            return
        cid = pane.chat_id
        pane.streaming = False
        pane.clear_live_stream()
        if cid:
            with contextlib.suppress(Exception):
                await self.app.backend.messages.cancel(cid)
            await self.app.streams.cancel_stream(cid)
        await self.app.streams.cancel_stream(pane.pane_id)

    @staticmethod
    def merge_completed_message(pane: PaneState, msg: MessageRecord) -> None:
        for i, existing in enumerate(pane.messages):
            if existing.ordinal == msg.ordinal or existing.id == msg.id:
                pane.messages[i] = msg
                return
        pane.messages.append(msg)
