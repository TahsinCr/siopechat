"""Persistence and operations for saved workspace layouts."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from pathlib import Path

from utils.async_work import blocking

from .models import Tab, TabGroup, Workspace
from .repository import WorkspaceStore

__all__ = [
    "Tab",
    "TabGroup",
    "Workspace",
    "WorkspaceStore",
    "Workspaces",
]


class Workspaces:
    """Manage saved workspace layouts for the terminal UI and CLI."""

    def __init__(self, path: Path):
        self.path = Path(path)

    async def execute(self, command: str, name=None, workspace_id=None, path=None, workspace=None):
        return await blocking(self._execute, command, name, workspace_id, path, workspace)

    def _execute(self, command, name, workspace_id, path, workspace):
        store = WorkspaceStore.open_sync(Path(path) if path else self.path)
        if command == "create":
            value = (
                Workspace.from_dict(workspace)
                if workspace is not None
                else Workspace(uuid.uuid4().hex, name)
            )
            store.save_sync(value)
            return json.loads(json.dumps(asdict(value)))
        if command == "show":
            return json.loads(json.dumps(asdict(store.load_sync(workspace_id))))
        if command == "delete":
            return {"deleted": store.delete_sync(workspace_id)}
        return [{"id": key, "name": title} for key, title in store.list_sync()]
