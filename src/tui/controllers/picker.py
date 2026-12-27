"""Inline autocomplete, settings, shortcut capture, model/effort, and search pickers."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from ..commands.completer import (
    active_effort_id,
    build_at_picker,
    build_slash_picker,
    eligible_models_for_pane,
    find_model_entry,
    format_model_title,
    resolve_model_effort,
    should_auto_execute_arg_payload,
    sort_models_latest_first,
)
from ..commands.handlers import confirm_and_open_url, execute_command
from ..commands.registry import COMMAND_BY_NAME
from ..lang import available_locales, locale_label
from ..markdown import format_preview_card_body
from ..shortcuts import (
    CHORD_KEYS,
    CHORD_PREFIX,
    EXTRA_BINDABLE_ACTIONS,
    LOCKED_KEY_DESCRIPTIONS,
    SYSTEM_LOCKED_KEYS,
    normalize_key,
)
from ..state import EphemeralCard
from ..theme import available_theme_names, theme_label
from ..widgets.composer import ComposerWidget
from ..widgets.picker import PickerModel, PickerOption

if TYPE_CHECKING:
    from ..app import SiopeApp


class PickerController:
    """Handles live slash/@tag pickers and modal-free inline selection pickers."""

    def __init__(self, app: SiopeApp) -> None:
        self.app = app

    def cancel_picker_task(self) -> None:
        app = self.app
        if app._picker_task is not None and not app._picker_task.done():
            app._picker_task.cancel()
        app._picker_task = None

    async def on_composer_input_changed(self, event: ComposerWidget.InputChanged) -> None:
        app = self.app
        app._input_seq += 1
        seq = app._input_seq
        self.cancel_picker_task()

        if not event.text.strip():
            app._dismissed_ac_text = None
            if app.picker.model is not None and app.picker.model.mode.startswith("ac_"):
                app.picker.show_model(None)
            return
        if app._dismissed_ac_text is not None:
            if event.text == app._dismissed_ac_text:
                return
            app._dismissed_ac_text = None

        app._picker_task = app._spawn_bg(
            self.refresh_picker_for_input(seq, event.text, event.cursor_index)
        )

    async def refresh_picker_for_input(self, seq: int, text: str, cursor_index: int) -> None:
        app = self.app
        try:
            if not text.startswith("/") and not text[:cursor_index].endswith((" ", ":", "@", "/")):
                await asyncio.sleep(0.045)
            if seq != app._input_seq or app.composer.text != text or not app.composer.text.strip():
                return
            slash_model = await build_slash_picker(app, text, cursor_index)
            if seq != app._input_seq or app.composer.text != text or not app.composer.text.strip():
                return
            if slash_model is not None:
                app.picker.show_model(slash_model)
                return
            at_model = await build_at_picker(app, text, cursor_index)
            if seq != app._input_seq or app.composer.text != text or not app.composer.text.strip():
                return
            if at_model is not None:
                app.picker.show_model(at_model)
                return
            if app.picker.model is not None and app.picker.model.mode.startswith("ac_"):
                app.picker.show_model(None)
        except asyncio.CancelledError:
            return

    async def refresh_open_ac_picker(self) -> None:
        app = self.app
        model = app.picker.model
        if model is None or model.mode != "ac_arg":
            return
        text = app.composer.text
        if not text.strip():
            return
        seq, cursor = app._input_seq, app.composer.cursor_index()
        slash_model = await build_slash_picker(app, text, cursor)
        if (
            slash_model is not None
            and app.picker.model is model
            and app._input_seq == seq
            and app.composer.text == text
            and app.composer.cursor_index() == cursor
        ):
            app.picker.show_model(slash_model)

    def clear_composer_after_command_accept(self) -> None:
        app = self.app
        app._input_seq += 1
        self.cancel_picker_task()
        app._dismissed_ac_text = None
        app.composer.reset_input()
        app.composer_sigil.refresh()
        app.picker.show_model(None)

    def handle_picker_key(self, key: str) -> bool:
        app = self.app
        model = app.picker.model
        if model is None:
            return False
        if key == "escape":
            app._input_seq += 1
            self.cancel_picker_task()
            if model.mode.startswith("ac_"):
                app._dismissed_ac_text = app.composer.text
            app.picker.show_model(None)
            return True
        if key == "up":
            app.picker.move(-1)
            return True
        if key == "down":
            app.picker.move(1)
            return True
        if key in {"tab", "enter"}:
            if key == "enter" and model.mode.startswith("ac_") and not model.user_navigated:
                app.picker.show_model(None)
                return False
            opt = app.picker.current()
            if opt is None:
                return False
            if opt.disabled:
                app.notify_toast(app.lang.t("shortcut_locked_toast"))
                return True
            if model.on_accept is not None:
                res = model.on_accept(opt)
                if asyncio.iscoroutine(res):
                    app._spawn_bg(res)
                return True
            if model.replace_span is not None and opt.payload is not None:
                start, end = model.replace_span
                raw_payload = str(opt.payload)

                if key == "enter" and model.mode == "ac_slash" and raw_payload.startswith("/"):
                    cmd_name = raw_payload[1:].split()[0].lower()
                    cmd_def = COMMAND_BY_NAME.get(cmd_name)
                    if cmd_def is not None and not cmd_def.requires_args:
                        app.composer.record_history(f"/{cmd_def.name}")
                        self.clear_composer_after_command_accept()
                        app._spawn_bg(execute_command(app, f"/{cmd_def.name}"))
                        return True
                    app.composer.accept_completion(start, end, f"{raw_payload} ", is_tag=False)
                    app.picker.show_model(None)
                    return True

                if (
                    key == "enter"
                    and model.mode == "ac_arg"
                    and should_auto_execute_arg_payload(raw_payload, opt_id=opt.id)
                ):
                    app.composer.record_history(raw_payload)
                    self.clear_composer_after_command_accept()
                    app._spawn_bg(execute_command(app, raw_payload))
                    return True

                insertion = raw_payload
                should_add_space = (
                    not insertion.endswith((":", "@", "/"))
                    and not model.is_tag
                    and not model.no_trailing_space
                    and opt.id != "__default_browser__"
                )
                if should_add_space:
                    insertion += " "
                app.composer.accept_completion(
                    start,
                    end,
                    insertion,
                    is_tag=model.is_tag,
                    tag_raw=raw_payload
                    if model.is_tag and not raw_payload.endswith((":", "@"))
                    else None,
                )
                return True
        return False

    async def open_account_picker(self) -> None:
        app = self.app
        accounts = await app.backend.accounts.list()
        if not accounts:
            app.notify_toast(app.lang.t("no_accounts_hint"))
            return
        pane = app.workspace.focused
        app.picker.show_model(
            PickerModel(
                mode="account",
                title="Select Account (/account-add or /account-list)",
                items=[
                    PickerOption(
                        id=a.key,
                        label=a.label or a.key,
                        detail=f"{a.key} · {'enabled' if a.enabled else 'disabled'} · {a.session_state}",
                        provider=a.provider,
                        active=(a.key == pane.account_key),
                        payload=a,
                    )
                    for a in accounts
                ],
                on_accept=self.apply_account_option,
            )
        )

    async def apply_account_option(self, opt: PickerOption) -> None:
        app = self.app
        pane = app.workspace.focused
        acc = opt.payload
        app.picker.show_model(None)
        if acc.key != pane.account_key:
            old_chat_id = pane.chat_id
            pane.reset_conversation(
                account_key=acc.key,
                provider=acc.provider,
                model=acc.default_model,
                effort=acc.default_effort,
            )
            if (
                old_chat_id
                and not old_chat_id.startswith("pane_")
                and not app.streams.is_streaming(old_chat_id)
            ):
                app._spawn_bg(app.safe_evict_chat(old_chat_id))
        else:
            pane.account_key = acc.key
            pane.provider = acc.provider
            pane.model = acc.default_model
            pane.effort = acc.default_effort
        if pane.model is None and acc.enabled:
            models = await app.completion_cache.get_models(app.backend, acc.key, prefer_cache=True)
            if models and pane.account_key == acc.key and pane.model is None:
                pane.model = models[0].id
                pane.effort = models[0].default_effort
        await app.backend.settings.update(default_account_key=acc.key)
        app.sync_ui()
        app.notify_toast(f"Account: {acc.key}")

    def open_theme_picker(self) -> None:
        app = self.app
        app.picker.show_model(
            PickerModel(
                mode="settings_theme",
                title="Theme",
                items=[
                    PickerOption(
                        id=name,
                        label=theme_label(name, extra_dirs=app._theme_dirs),
                        active=(name == app.app_theme.name),
                        payload=name,
                    )
                    for name in available_theme_names(extra_dirs=app._theme_dirs)
                ],
                on_accept=lambda opt: app.set_theme_name(str(opt.payload)),
            )
        )

    def open_language_picker(self) -> None:
        app = self.app
        active_pref = app.tui_config.language or "auto"
        detected = locale_label(app.lang.locale)
        items = [
            PickerOption(
                id="auto",
                label=f"auto ({detected})",
                active=(active_pref == "auto"),
                payload="auto",
            )
        ]
        items.extend(
            PickerOption(
                id=c,
                label=locale_label(c),
                active=(active_pref != "auto" and c == app.lang.locale),
                payload=c,
            )
            for c in available_locales(extra_dirs=app._lang_dirs)
        )
        app.picker.show_model(
            PickerModel(
                mode="settings_lang",
                title="Language",
                items=items,
                on_accept=lambda opt: app.set_language(str(opt.payload)),
            )
        )

    def open_date_time_picker(self) -> None:
        from ..datetime_fmt import DATE_TIME_FORMATS, format_timestamp

        app = self.app
        sample_ts = 1_797_782_400.0
        current = app.date_time_format or "auto"
        ordered = [current] + [f for f in DATE_TIME_FORMATS if f != current]
        app.picker.show_model(
            PickerModel(
                mode="settings_datetime",
                title="Date & Time Format",
                items=[
                    PickerOption(
                        id=fmt,
                        label=f"{fmt} ({format_timestamp(sample_ts, fmt)})",
                        active=(fmt == current),
                        payload=fmt,
                    )
                    for fmt in ordered
                ],
                on_accept=lambda opt: app.set_date_time_format(str(opt.payload)),
            )
        )

    def open_confirm_picker(
        self,
        *,
        question: str,
        on_yes: Any,
        on_no: Any,
        yes_label: str = "Yes",
        no_label: str = "No",
    ) -> None:
        app = self.app

        def _accept(opt: PickerOption) -> Any:
            app.picker.show_model(None)
            return on_yes() if opt.payload == "yes" else on_no()

        app.picker.show_model(
            PickerModel(
                mode="confirm",
                title=question,
                question=question,
                items=[
                    PickerOption(id="yes", label=yes_label, kind="yes", payload="yes"),
                    PickerOption(id="no", label=no_label, kind="no", payload="no"),
                ],
                on_accept=_accept,
            )
        )

    def open_shortcuts_picker(self) -> None:
        app = self.app
        all_bindable = sorted(
            (set(COMMAND_BY_NAME.keys()) - {"help", "shortcut"}) | set(EXTRA_BINDABLE_ACTIONS)
        )
        assigned = [a for a in all_bindable if app.shortcuts.key_for(a)]
        unassigned = [a for a in all_bindable if not app.shortcuts.key_for(a)]
        unassigned_lbl = app.lang.t("shortcut_unassigned")
        items = [
            PickerOption(
                id=act,
                label=act if (":" in act or act in EXTRA_BINDABLE_ACTIONS) else f"/{act}",
                detail=(
                    app.lang.cmd(act).desc
                    if act in COMMAND_BY_NAME
                    else app.lang.t(f"shortcut_act_{act}")
                ),
                right_hint=app.shortcuts.key_for(act) or unassigned_lbl,
                active=bool(app.shortcuts.key_for(act)),
                payload=act,
            )
            for act in [*assigned, *unassigned]
        ]
        for key_label, desc in LOCKED_KEY_DESCRIPTIONS.items():
            loc_key = f"shortcut_key_{key_label}"
            localized = app.lang.t(loc_key)
            items.append(
                PickerOption(
                    id=f"locked:{key_label}",
                    label=key_label,
                    detail=localized if localized != loc_key else desc,
                    right_hint=key_label,
                    disabled=True,
                )
            )
        app.picker.show_model(
            PickerModel(
                mode="settings_shortcuts",
                title=app.lang.t("shortcut_picker_title"),
                items=items,
                on_accept=self._on_shortcut_action_selected,
            )
        )

    def _on_shortcut_action_selected(self, opt: PickerOption) -> None:
        self.open_shortcut_capture(str(opt.payload))

    def open_shortcut_capture(self, action: str) -> None:
        app = self.app
        app._capture_chord_pending = False
        app._shortcut_capture = {"action": action, "candidate": None}
        self._refresh_shortcut_capture_picker()

    def _refresh_shortcut_capture_picker(self) -> None:
        app = self.app
        if app._shortcut_capture is None:
            return
        act = str(app._shortcut_capture["action"])
        cand = app._shortcut_capture.get("candidate")
        label = act if act in EXTRA_BINDABLE_ACTIONS else f"/{act}"
        cur = app.shortcuts.key_for(act) or app.lang.t("shortcut_unassigned")
        if cand:
            q = app.lang.t("shortcut_capture_prompt_cand", label=label, cand=cand)
            opts = [
                PickerOption(
                    id="confirm",
                    label=app.lang.t("shortcut_confirm", cand=cand),
                    kind="yes",
                    payload=cand,
                ),
                PickerOption(
                    id="retry",
                    label=app.lang.t("shortcut_retry"),
                    kind="no",
                    payload=None,
                ),
            ]
        else:
            q = app.lang.t("shortcut_capture_prompt_wait", label=label, cur=cur)
            opts = [
                PickerOption(
                    id="clear",
                    label=app.lang.t("shortcut_clear_existing"),
                    payload="clear",
                ),
            ]
        app.picker.show_model(
            PickerModel(
                mode="shortcut_capture",
                title=app.lang.t("shortcut_capture_title", label=label),
                question=q,
                items=opts,
                on_accept=lambda opt: self._finish_shortcut_capture(opt),
            )
        )

    async def _finish_shortcut_capture(self, opt: PickerOption) -> None:
        app = self.app
        if app._shortcut_capture is None:
            return
        act = str(app._shortcut_capture["action"])
        if opt.id == "clear":
            app._shortcut_capture = None
            app.picker.show_model(None)
            app.shortcuts.clear(act)
            await app.persist_shortcuts()
            app.notify_toast(app.lang.t("shortcut_cleared_toast", action=act))
            return
        if opt.id == "retry":
            app._shortcut_capture["candidate"] = None
            self._refresh_shortcut_capture_picker()
            return
        cand = app._shortcut_capture.get("candidate")
        if not cand:
            return
        ok, msg = app.shortcuts.assign(act, cand)
        app._shortcut_capture = None
        app.picker.show_model(None)
        if not ok:
            app.notify_toast(msg)
            return
        await app.persist_shortcuts()
        app.notify_toast(app.lang.t("shortcut_bound_toast", action=act, key=msg))

    def handle_shortcut_capture_key(self, raw_key: str) -> bool:
        app = self.app
        if (
            app._shortcut_capture is None
            or app.picker.model is None
            or app.picker.model.mode != "shortcut_capture"
        ):
            return False
        nk = normalize_key(raw_key)
        if not nk:
            return True
        if nk == "escape":
            app._capture_chord_pending = False
            if app._shortcut_capture.get("candidate"):
                app._shortcut_capture["candidate"] = None
                self._refresh_shortcut_capture_picker()
            else:
                app._shortcut_capture = None
                app.picker.show_model(None)
            return True
        if app._capture_chord_pending:
            app._capture_chord_pending = False
            combo = normalize_key(f"{CHORD_PREFIX} {nk}")
            if not combo:
                app.notify_toast(f"Invalid combo: {CHORD_PREFIX} {nk}")
                return True
            if combo in SYSTEM_LOCKED_KEYS:
                app.notify_toast(app.lang.t("shortcut_reserved_toast", key=combo))
                return True
            conflict = app.shortcuts.conflict_for(str(app._shortcut_capture["action"]), combo)
            if conflict is not None:
                app.notify_toast(
                    app.lang.t("shortcut_conflict_toast", key=combo, existing=conflict)
                )
                return True
            app._shortcut_capture["candidate"] = combo
            self._refresh_shortcut_capture_picker()
            return True
        if nk in CHORD_KEYS and not app._shortcut_capture.get("candidate"):
            app._capture_chord_pending = True
            app.notify_toast(f"{CHORD_PREFIX} → …")
            return True
        if nk == "enter":
            cand = app._shortcut_capture.get("candidate")
            if cand:
                app._spawn_bg(
                    self._finish_shortcut_capture(
                        PickerOption(id="confirm", label="Confirm", payload=cand)
                    )
                )
            return True
        if nk in {"backspace", "delete"} and not app._shortcut_capture.get("candidate"):
            app._spawn_bg(self._finish_shortcut_capture(PickerOption(id="clear", label="Clear")))
            return True
        if nk in {"up", "down", "tab"}:
            return True
        if nk in SYSTEM_LOCKED_KEYS:
            app.notify_toast(app.lang.t("shortcut_reserved_toast", key=nk))
            return True
        conflict = app.shortcuts.conflict_for(str(app._shortcut_capture["action"]), nk)
        if conflict is not None:
            app.notify_toast(app.lang.t("shortcut_conflict_toast", key=nk, existing=conflict))
            return True
        app._shortcut_capture["candidate"] = nk
        self._refresh_shortcut_capture_picker()
        return True

    def _build_model_picker_model(self, pane: Any, pairs: list[tuple[Any, Any]]) -> PickerModel:
        multi_acc = len({a.key for a, _ in pairs}) > 1
        wm_accounts = {a.key for a, m in pairs if getattr(m, "work_mode", False)}
        return PickerModel(
            mode="model",
            title="Select Model" if not pane.messages else f"Select Model ({pane.provider})",
            items=[
                PickerOption(
                    id=f"{acc.key}:{m.id}",
                    label=format_model_title(m, has_work_mode=acc.key in wm_accounts),
                    detail=f"{m.id} · {acc.label or acc.provider}" if multi_acc else m.id,
                    provider=m.provider,
                    active=(
                        acc.key == pane.account_key
                        and (m.id == pane.model or pane.model in getattr(m, "_member_ids", ()))
                    ),
                    payload=(acc, m),
                )
                for acc, m in pairs
            ],
            on_accept=self._apply_model_option,
        )

    async def open_model_picker(self) -> None:
        app = self.app
        pane = app.workspace.focused
        pairs = await eligible_models_for_pane(app, pane, prefer_cache=True)
        cached_accs = {a.key for a, _ in pairs}
        accounts = await app.completion_cache.get_accounts(app.backend, prefer_cache=True)
        target_keys = (
            {pane.account_key}
            if (pane.messages and pane.account_key)
            else {a.key for a in accounts if a.enabled}
        )
        if not pairs or (target_keys - cached_accs):
            fresh_pairs = await eligible_models_for_pane(app, pane, prefer_cache=False)
            if not fresh_pairs:
                app.notify_toast("Add or enable an account first (/auth or /account-add).")
                return
            app.picker.show_model(self._build_model_picker_model(pane, fresh_pairs))
            return
        model = self._build_model_picker_model(pane, pairs)
        shown_sig = tuple((o.id, o.label, o.detail, o.active) for o in model.items)
        app.picker.show_model(model)

        async def _refresh() -> None:
            with contextlib.suppress(Exception):
                fresh = await eligible_models_for_pane(app, pane, prefer_cache=False)
                if not fresh or app.picker.model is not model or app.workspace.focused is not pane:
                    return
                updated = self._build_model_picker_model(pane, fresh)
                fresh_sig = tuple((o.id, o.label, o.detail, o.active) for o in updated.items)
                if fresh_sig != shown_sig:
                    app.picker.show_model(updated)

        app._spawn_bg(_refresh())

    async def _apply_model_option(self, opt: PickerOption) -> None:
        app = self.app
        pane = app.workspace.focused
        acc, m = opt.payload
        if pane.account_key != acc.key:
            old_chat_id = pane.chat_id if not pane.messages else None
            pane.cancel_background_tasks()
            if old_chat_id:
                pane.chat_id = None
                pane.chat_title = ""
                if not old_chat_id.startswith("pane_") and not app.streams.is_streaming(
                    old_chat_id
                ):
                    app._spawn_bg(app.safe_evict_chat(old_chat_id))
            pane.project_id = None
            pane.project_name = None
            pane.account_key = acc.key
            pane.provider = acc.provider
        real_model, real_effort = resolve_model_effort(m, m.default_effort)
        pane.model = real_model
        pane.effort = real_effort
        app.picker.show_model(None)
        await app.backend.accounts.set_preferences(
            acc.key, default_model=real_model, default_effort=real_effort
        )
        app.sync_ui()

    async def open_effort_picker(self) -> None:
        app = self.app
        pane = app.workspace.focused
        if not pane.account_key:
            return
        models = sort_models_latest_first(
            await app.completion_cache.get_models(app.backend, pane.account_key, prefer_cache=True)
        )
        current = find_model_entry(models, pane.model) or (models[0] if models else None)
        if current is None or not current.efforts:
            app.notify_toast("Active model has no effort levels.")
            return
        cur_eff = active_effort_id(current, pane.model, pane.effort)
        app.picker.show_model(
            PickerModel(
                mode="effort",
                title=f"Effort ({current.id})",
                items=[
                    PickerOption(
                        id=e.id,
                        label=e.name,
                        detail=e.id,
                        active=(e.id == cur_eff),
                        payload=(current, e.id),
                    )
                    for e in current.efforts
                ],
                on_accept=self._apply_effort_option,
            )
        )

    async def _apply_effort_option(self, opt: PickerOption) -> None:
        app = self.app
        pane = app.workspace.focused
        if isinstance(opt.payload, tuple):
            model_entry, eff_id = opt.payload
            real_model, real_effort = resolve_model_effort(model_entry, eff_id)
            pane.model = real_model
            pane.effort = real_effort
            app.picker.show_model(None)
            if pane.account_key:
                await app.backend.accounts.set_preferences(
                    pane.account_key, default_model=real_model, default_effort=real_effort
                )
        else:
            pane.effort = str(opt.payload)
            app.picker.show_model(None)
            if pane.account_key:
                await app.backend.accounts.set_preferences(
                    pane.account_key, default_effort=pane.effort
                )
        app.sync_ui()

    def open_search_results_picker(self, query: str, hits: tuple[Any, ...]) -> None:
        app = self.app
        app.picker.show_model(
            PickerModel(
                mode="search_results",
                title=f"Search: {query}",
                items=[
                    PickerOption(
                        id=f"{h.kind}:{h.id}",
                        label=f"[{h.kind}] {h.title}",
                        detail=h.snippet,
                        payload=h,
                    )
                    for h in hits
                ],
                on_accept=lambda opt: self._activate_search_hit(opt.payload),
            )
        )

    async def _activate_search_hit(self, hit: Any) -> None:
        app = self.app
        app.picker.show_model(None)
        pane = app.workspace.focused
        if hit.kind == "source" and hit.url:
            await confirm_and_open_url(app, hit.url)
            return
        if hit.kind == "artifact":
            if hit.chat_id and hit.chat_id != pane.chat_id:
                await app.load_chat_into_pane(pane.pane_id, hit.chat_id)
            if hit.local_path:
                prev = await app.backend.downloads.read_preview(hit.local_path)
                card_title, card_body, lang_name = format_preview_card_body(prev)
                pane.ephemeral_card = EphemeralCard(
                    title=card_title, body=card_body, kind="preview", language=lang_name
                )
                app.sync_ui()
                return
            await execute_command(app, f"/artifact-open {hit.title}")
            return
        if hit.chat_id:
            await app.load_chat_into_pane(pane.pane_id, hit.chat_id)
            target_pane = app.workspace.focused
            if (
                hit.kind == "message"
                and hit.message_id
                and target_pane.chat_id == hit.chat_id
                and target_pane.loading_task is not None
                and not target_pane.loading_task.done()
            ):
                with contextlib.suppress(Exception):
                    await target_pane.loading_task
            if hit.kind == "message" and hit.message_id and target_pane.chat_id == hit.chat_id:
                for idx, (u, ais) in enumerate(target_pane.turns()):
                    if (u and u.id == hit.message_id) or any(a.id == hit.message_id for a in ais):
                        target_pane.selected_turn_index = idx
                        break
            app.sync_ui()
