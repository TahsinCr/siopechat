"""Compose the terminal UI with application services."""

from __future__ import annotations

import sys

from webaiprovider.providers.chatgpt.constants import DEFAULT_CDP_URL


def register_workspace_actions(api, workspaces) -> None:
    from actions import Action

    for command in ("list", "create", "show", "delete"):
        action_id = f"layout.{command}"
        if any(item.id == action_id for item in api.actions.catalog()):
            continue
        parameters: tuple[dict, ...] = ()
        if command == "create":
            parameters = ({"key": "name", "label": "Çalışma alanı adı", "required": True},)
        elif command in ("show", "delete"):
            parameters = (
                {"key": "workspace_id", "label": "Çalışma alanı kimliği", "required": True},
            )
        api.actions.register(
            "tui",
            Action(
                action_id,
                f"Workspace: {command}",
                lambda cmd=command, **kwargs: workspaces.execute(cmd, **kwargs),
                parameters=parameters,
            ),
        )


async def run_fullscreen(
    api,
    *,
    conversation_id: str | None = None,
    cdp_url: str = DEFAULT_CDP_URL,
) -> int:
    from accounts import identity, origin
    from utils.async_work import blocking
    from workspaces import Workspaces

    from .actions import action_title
    from .chat import ChatView
    from .chat.sending import send_timing_report, timing_enabled
    from .lang import load_catalog
    from .settings import SettingsPanel
    from .tab_session import TabSessionStore
    from .workspaces import SplitLayout

    accounts = api.get("accounts")
    accounts.cdp_url = cdp_url
    key = accounts.active()
    session_store = TabSessionStore(api.get("state_root") / "session.json")
    initial_session = await blocking(session_store.load) if conversation_id is None else None
    if conversation_id is None and initial_session is None:
        conversation_id = await blocking(accounts.active_conversation, key)

    languages = load_catalog()
    workspaces = Workspaces(api.get("data_root") / "workspaces.sqlite3")
    register_workspace_actions(api, workspaces)

    def preferences():
        config = api.settings.snapshot()
        return {
            "settings": config,
            "translations": languages.merged(config["application"]["language"]),
        }

    async def change_setting(section, name, value):
        await api.actions.invoke("settings.change", section=section, key=name, value=value)
        return preferences()

    def layout_factory(view):
        return SplitLayout(view)

    def action_host(view):
        from actions import Action

        api.actions.unregister("terminal")
        existing = {action.id for action in api.actions.catalog()}
        locale = api.settings.snapshot()["application"]["language"]
        messages = languages.merged(locale)
        for action_id in view.action_handlers:
            if action_id not in existing:
                api.actions.register(
                    "terminal",
                    Action(
                        action_id,
                        action_title(action_id, messages),
                        lambda action_id=action_id: view._dispatch_ui(
                            lambda: view.dispatch_action(action_id)
                        ),
                        view.keybindings.get(action_id),
                    ),
                )
        return lambda: api.actions.unregister("terminal")

    callbacks = accounts.callbacks(key)
    settings_panel = SettingsPanel(api, languages=languages)

    async def list_conversations():
        return (await accounts.list_chats())["items"]

    view = ChatView(
        list_conversations,
        callbacks["load_conversation"],
        callbacks["send_prompt"],
        conversation_id=identity(*origin(conversation_id, key)),
        upload_image=callbacks.get("upload_image"),
        rename_conversation=callbacks.get("rename_conversation"),
        load_catalog=callbacks.get("load_catalog"),
        list_projects=callbacks.get("list_projects_callback"),
        get_project=callbacks.get("get_project_callback"),
        list_project_chats=callbacks.get("list_project_chats_callback"),
        account_service=accounts,
        action_host=action_host,
        layout_factory=layout_factory,
        keybindings=api.settings.snapshot()["keybindings"],
        settings_rows=settings_panel.rows,
        change_setting=change_setting,
        load_preferences=preferences,
        list_workspaces=lambda: workspaces.execute("list"),
        list_actions=lambda: [
            {
                "id": action.id,
                "title": action.title,
                "detail": action.keybinding or "",
                "keybinding": action.keybinding or "",
                "parameters": action.parameters,
            }
            for action in api.actions.search()
        ],
        list_shortcut_actions=lambda: [
            {
                "id": action.id,
                "keybinding": action.keybinding or "",
                "available": lambda action_id=action.id: api.actions.is_available(action_id),
            }
            for action in api.actions.catalog()
        ],
        invoke_action=lambda action_id, arguments=None: api.actions.invoke(
            action_id, **(arguments or {})
        ),
        move_conversation=callbacks.get("move_conversation"),
        session_action=callbacks.get("session_action"),
        forget_temporary=callbacks.get("forget_temporary"),
    )
    view.session_store = session_store
    if initial_session is not None:
        view.restore_session(initial_session)
    await view.run()
    if timing_enabled() and (report := send_timing_report()):
        print(report, file=sys.stderr)
    return 0
