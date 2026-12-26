"""Prompt submission, active stream orchestration, cancellation, and title sync controller."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from siopechat_backend import (
    MessageRecord,
    PartRecord,
    StreamUpdate,
    UserAttachmentRecord,
)

from ..commands.handlers import apply_turn_action, execute_command
from ..commands.tags import expand_tags_for_send
from ..markdown import format_tool_trace_line
from ..state import PaneState

if TYPE_CHECKING:
    from ..app import SiopeApp


def _format_error_code(
    app: SiopeApp,
    err_code: str,
    err_name: str,
    retry_after: Any,
    message: Any,
) -> str:
    """Resolve a structured stream error into a localized notification string."""
    code = err_code.lower()
    if err_name == "ChatRateLimit" or code == "chat_rate_limit":
        return app.lang.t("toast_chat_rate_limit")
    if err_name in {"RateLimited", "RateLimit", "RateLimitedError"} or code == "rate_limited":
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return app.lang.t("toast_rate_limited_retry", seconds=max(1, int(round(retry_after))))
        return app.lang.t("toast_rate_limited")
    if err_name == "PromptTooLong" or code == "prompt_too_long":
        return app.lang.t("toast_prompt_too_long")
    if err_name == "AccountPaused" or code == "account_paused":
        return app.lang.t("toast_account_paused")
    if err_name == "AccountAuthError" or code == "auth_error":
        return app.lang.t("toast_auth_expired")
    return app.lang.t("toast_stream_error", error=message)


def format_stream_error(app: SiopeApp, exc: Exception) -> str:
    """Format stream failures into localized notifications."""
    return _format_error_code(
        app,
        str(getattr(exc, "code", "") or ""),
        type(exc).__name__,
        getattr(exc, "retry_after", None),
        exc,
    )


def format_stream_error_update(app: SiopeApp, upd: StreamUpdate) -> str:
    """Format a backend `StreamUpdate` error/limit event into a localized notification."""
    meta = upd.metadata or {}
    err_code = str(meta.get("error_code") or "")
    if not err_code:
        if upd.kind == "rate_limited":
            err_code = "rate_limited"
        elif upd.kind == "account_paused":
            err_code = "account_paused"
    message = upd.error or upd.text or err_code or "unknown"
    return _format_error_code(app, err_code, "", meta.get("retry_after"), message)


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
        app.composer.reset_input()
        app.composer_sigil.refresh()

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
        if pane.editing_turn_index is not None:
            idx = pane.editing_turn_index
            ai_id = pane.editing_ai_msg_id
            pane.cancel_edit()
            turns = pane.turns()
            if ai_id is not None:
                idx = next(
                    (
                        i
                        for i, (_, replies) in enumerate(turns)
                        if any(m.id == ai_id for m in replies)
                    ),
                    -1,
                )
            if app.workspace.focused is not pane or not 0 <= idx < len(turns):
                app.notify_toast("The selected turn is no longer available.")
                return
            pane.selected_turn_index = idx
            await apply_turn_action(app, "edit", expanded)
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
        generation = pane.conversation_generation
        previous = pane.messages[-1] if pane.messages else None
        queued = app.streams.is_pane_streaming(pane)
        att_records = tuple(
            UserAttachmentRecord(id=f"pending_att_{idx}", name=p.name, local_path=str(p))
            for idx, p in enumerate(attachments)
        )
        user_msg = MessageRecord(
            id=f"pending_u_{uuid4().hex}",
            chat_id=pane.chat_id or "",
            ordinal=previous.ordinal + 1 if previous is not None else 0,
            role="user",
            text=prompt,
            parts=(PartRecord(id="text_0", kind="text", text=prompt),),
            attachments=att_records,
            model=pane.model,
            effort=pane.effort,
        )
        if not queued:
            pane.messages.append(user_msg)

        target_chat_id = pane.chat_id
        was_draft = target_chat_id is None
        account_key = pane.account_key or ""
        project_id = pane.project_id
        project_name = pane.project_name
        temporary = pane.temporary
        model = pane.model
        effort = pane.effort
        active_tool = pane.active_tool
        initial_title = pane.chat_title
        pending_create = pane.pending_create_task

        async def _stream_send() -> Any:
            nonlocal target_chat_id
            if queued:
                target = app._pane_for_chat(target_chat_id) if target_chat_id else None
                if (
                    target_chat_id is None
                    and app.workspace.panes.get(pane.pane_id) is pane
                    and pane.conversation_generation == generation
                ):
                    target = pane
                    target_chat_id = target.chat_id
                if target is not None:
                    if not target.streaming:
                        self._start_view(target)
                    ordinal = target.messages[-1].ordinal + 1 if target.messages else 0
                    target.messages.append(
                        replace(user_msg, chat_id=target_chat_id or "", ordinal=ordinal)
                    )
                    app.sync_ui(pane_id=target.pane_id)
            if target_chat_id is None:
                if pending_create is not None and not pending_create.done():
                    with contextlib.suppress(Exception):
                        await pending_create
                if pane.chat_id is not None and any(m.id == user_msg.id for m in pane.messages):
                    target_chat_id = pane.chat_id
                elif (bound_id := app.streams.resolve_bound_chat(pane.pane_id)) is not None:
                    target_chat_id = bound_id
                else:
                    title = initial_title.strip() or prompt.strip()[:40] or "New Chat"
                    summary = await app.backend.chats.create(
                        account_key,
                        title=title,
                        project_id=project_id,
                        temporary=temporary,
                    )
                    target_chat_id = summary.id
                    if (
                        pane.pane_id in app.workspace.panes
                        and pane.chat_id is None
                        and any(m.id == user_msg.id for m in pane.messages)
                    ):
                        pane.apply_summary(summary, project_name=project_name)
                        app.sync_ui(pane_id=pane.pane_id)
            if was_draft:
                app.streams.bind_chat(pane.pane_id, target_chat_id)
            async for upd in app.backend.messages.send(
                target_chat_id,
                prompt,
                model=model,
                effort=effort,
                attachments=[str(p) for p in attachments] if attachments else None,
                tool=active_tool,
            ):
                yield upd

        app.start_turn_stream(pane, _stream_send)

    @staticmethod
    def _start_view(target: PaneState) -> None:
        target.streaming = True
        target.clear_live_stream()
        target.live_tok_s = 0.0
        target.live_duration = 0.0
        target.live_spark.clear()

    def start_turn_stream(self, pane: PaneState, coro_factory: Any) -> None:
        app = self.app
        stream_key = pane.chat_id or pane.pane_id
        queued = app.streams.is_streaming(stream_key)

        if not queued:
            self._start_view(pane)
            app.sync_ui(pane_id=pane.pane_id)

        generation = pane.conversation_generation
        bound_chat_id: list[str | None] = [pane.chat_id]
        seen_tool_lines: dict[str, str] = {}
        last_ui_sync = 0.0
        stream_errored = False

        def _resolve_target(cid: str, upd: StreamUpdate | None = None) -> PaneState | None:
            upd_cid = upd.chat_id if upd is not None and upd.chat_id else None
            if upd_cid and bound_chat_id[0] is None:
                bound_chat_id[0] = upd_cid
            effective_cid = bound_chat_id[0]
            if effective_cid is not None:
                return app._pane_for_chat(effective_cid)
            live_pane = app.workspace.panes.get(pane.pane_id)
            if (
                live_pane is pane
                and pane.conversation_generation == generation
                and pane.chat_id is None
            ):
                return live_pane
            return app._pane_for_chat(cid)

        def _on_start() -> None:
            if (target := _resolve_target(stream_key)) is not None:
                self._start_view(target)

        async def _on_update(cid: str, upd: StreamUpdate) -> None:
            nonlocal last_ui_sync, stream_errored
            target = _resolve_target(cid, upd)
            if target is None or app.streams.is_closed:
                return
            immediate = False
            if upd.kind == "thinking_delta":
                target.pending_live_thinking += upd.delta
            elif upd.kind == "thinking_replace":
                immediate = not target.live_thinking or not upd.text
                target.pending_live_thinking = ""
                target.live_thinking = upd.text
            elif upd.kind == "thinking_end":
                target.live_thinking = upd.text or (
                    target.live_thinking + target.pending_live_thinking
                )
                target.pending_live_thinking = ""
                immediate = True
            elif upd.kind == "text_delta":
                if upd.delta and not target.live_text and not target.pending_live_text:
                    target.live_text = upd.delta
                    immediate = True
                else:
                    target.pending_live_text += upd.delta
            elif upd.kind == "text_replace":
                immediate = not target.live_text or not upd.text
                target.pending_live_text = ""
                if upd.text is not None:
                    target.live_text = upd.text
            elif upd.kind == "text_end":
                target.live_text = upd.text or (target.live_text + target.pending_live_text)
                target.pending_live_text = ""
                immediate = True
            elif upd.kind == "tool":
                pid = upd.part_id or f"t_{len(seen_tool_lines)}"
                meta = upd.metadata if isinstance(upd.metadata, dict) else None
                tool_name = str((meta or {}).get("tool") or upd.part_id or "tool")
                line = format_tool_trace_line(tool_name, upd.text or upd.delta, meta)
                if line and seen_tool_lines.get(pid) != line:
                    seen_tool_lines[pid] = line
                    prefix = "\n" if target.pending_live_thinking or target.live_thinking else ""
                    target.pending_live_thinking += f"{prefix}{line}\n"
                    immediate = True
            elif upd.kind == "research_progress":
                prog = (upd.progress_message or upd.text or upd.delta or "").strip()
                if prog and seen_tool_lines.get("__research_progress__") != prog:
                    seen_tool_lines["__research_progress__"] = prog
                    prefix = "\n" if target.pending_live_thinking or target.live_thinking else ""
                    target.pending_live_thinking += f"{prefix}⚙ research: {prog}\n"
                    immediate = True
            elif upd.kind == "verification_begin":
                app.notify_toast(upd.progress_message or app.lang.t("toast_auth_expired"))
            elif upd.kind in {"rate_limited", "account_paused", "error"}:
                stream_errored = True
                target.streaming = False
                target.clear_live_stream()
                if (
                    target.chat_id is None
                    and target.messages
                    and target.messages[-1].id.startswith("pending_u_")
                ):
                    target.messages.pop()
                app.notify_toast(format_stream_error_update(app, upd))
                immediate = True
            elif upd.kind == "research_plan" and upd.research:
                app.notify_toast(
                    f"Research plan ready: {upd.research.plan_title or ''} (run /research start)"
                )

            if upd.tokens_per_second is not None:
                target.live_tok_s = upd.tokens_per_second
            if upd.duration_seconds is not None:
                target.live_duration = upd.duration_seconds
            if "spark" in upd.metadata and isinstance(upd.metadata["spark"], list):
                target.live_spark = list(upd.metadata["spark"])
            if upd.kind == "completed" and upd.message is not None:
                target.flush_pending_stream()
                user_id = upd.metadata.get("user_message_id")
                if isinstance(user_id, str) and user_id:
                    for index in range(len(target.messages) - 1, -1, -1):
                        candidate = target.messages[index]
                        if candidate.role == "user":
                            if (
                                candidate.id.startswith("pending_u_")
                                and candidate.ordinal + 1 == upd.message.ordinal
                            ):
                                target.messages[index] = replace(
                                    candidate, id=user_id, chat_id=upd.chat_id
                                )
                            break
                self.merge_completed_message(target, upd.message)
                immediate = True
            if upd.kind == "generation_end" and upd.message is not None:
                return  # The generation-end callback applies and draws the provisional message.
            now_t = time.monotonic()
            if immediate or (now_t - last_ui_sync) >= 0.045:
                last_ui_sync = now_t
                app.sync_ui(pane_id=target.pane_id)

        async def _on_done(
            cid: str,
            upd: StreamUpdate | None,
            *,
            provisional: bool,
        ) -> None:
            if app.streams.is_closed:
                return
            target = _resolve_target(cid, upd)
            effective_cid = bound_chat_id[0] or cid
            if provisional and upd is not None and upd.message is not None and target is not None:
                target.flush_pending_stream()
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
                    if (
                        not stream_errored
                        and not target.temporary
                        and (target.chat_id or effective_cid)
                    ):
                        sync_cid = target.chat_id or effective_cid
                        if not sync_cid.startswith("pane_"):
                            app._spawn_bg(self.safe_sync_chat(sync_cid))
                            if len(target.messages) <= 2:
                                app._spawn_bg(self.delayed_title_sync(sync_cid))
                elif effective_cid and not effective_cid.startswith("pane_"):
                    await app.safe_evict_chat(effective_cid)

        async def _on_error(cid: str, exc: Exception) -> None:
            nonlocal stream_errored
            stream_errored = True
            target = _resolve_target(cid)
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
            app.notify_toast(format_stream_error(app, exc))

        app.streams.start_stream(
            stream_key,
            coro_factory,
            on_update=_on_update,
            on_done=_on_done,
            on_error=_on_error,
            on_start=_on_start if queued else None,
        )

    async def cancel_active_stream(self, pane: PaneState) -> None:
        """Cancel and await any active stream on `pane` before send/edit/retry."""
        if not pane.streaming and not self.app.streams.is_pane_streaming(pane):
            return
        cid = pane.chat_id
        pane.streaming = False
        pane.clear_live_stream()
        streams = self.app.streams

        async def cancel_remote() -> None:
            if cid:
                with contextlib.suppress(Exception):
                    await self.app.backend.messages.cancel(cid)

        await streams.cancel_stream(cid or pane.pane_id, cancel_remote=cancel_remote)
        if not streams.is_closed:
            self.app.sync_ui(pane_id=pane.pane_id)

    @staticmethod
    def merge_completed_message(pane: PaneState, msg: MessageRecord) -> None:
        for i in range(len(pane.messages) - 1, -1, -1):
            existing = pane.messages[i]
            if existing.id == msg.id:
                pane.messages[i] = msg
                return
            if existing.ordinal == msg.ordinal and existing.role == msg.role:
                pane.messages[i] = msg
                return
            if not pane.temporary and existing.ordinal <= msg.ordinal:
                pane.messages.insert(i + 1, msg)
                return
        if pane.temporary:
            pane.messages.append(msg)
        else:
            pane.messages.insert(0, msg)
