"""Offline in-memory v2 `FakeSiopeBackend` matching the `siopechat_backend` facade."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from siopechat_backend import (
    AccountInfo,
    AgentRunRecord,
    AppPaths,
    AppSettings,
    ArtifactRecord,
    AudioFormat,
    AudioInfo,
    AudioLimits,
    AudioStreamEvent,
    BroadcastEvent,
    BrowserAuthError,
    BrowserAuthReport,
    BrowserProfileInfo,
    ChatPage,
    ChatSummary,
    ChatWindow,
    DeepResearchTool,
    DownloadRecord,
    EffortOption,
    EventNames,
    FilePreview,
    MessageMetrics,
    MessageRecord,
    ModelInfo,
    NotFoundError,
    PartRecord,
    ProjectAttachmentRecord,
    ProjectRecord,
    QuotaRecord,
    RawCookie,
    ResearchRecord,
    ScheduleRecord,
    SearchResult,
    SourceRecord,
    StreamUpdate,
    SyncAccountResult,
    TagRecord,
    TranscriptionResult,
    UpdateInfo,
    UserAttachmentRecord,
    VerifyAccountResult,
)

_DEFAULT_CAPS = ("chat", "models", "projects", "transcribe", "stream", "research")
_SELF_UPGRADEABLE = frozenset({"pip", "pipx", "uv_tool"})


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", text.strip()).strip("_").lower()
    return cleaned or "default"


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "export"


def _default_models(provider: str) -> list[ModelInfo]:
    return [
        ModelInfo(
            id="gpt-5",
            title="GPT-5",
            provider=provider,
            efforts=(
                EffortOption(id="medium", name="Medium", rank=1),
                EffortOption(id="high", name="High", rank=2),
            ),
            default_effort="medium",
            rank=1,
        ),
        ModelInfo(
            id="gpt-5-mini",
            title="GPT-5 Mini",
            provider=provider,
            rank=2,
        ),
    ]


@dataclass
class _FakeRemoteChat:
    remote_id: str
    title: str
    project_remote_id: str | None = None
    messages: list[tuple[str, str, str | None, str | None]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)


@dataclass
class _FakeRemoteProject:
    remote_id: str
    name: str
    instructions: str = ""
    attachments: list[tuple[str, str, str, int]] = field(default_factory=list)
    updated_at: float = field(default_factory=time.time)


class FakeEventSubscription:
    def __init__(self, owner: _FakeEventsClient, callback: Callable[[BroadcastEvent], Any]) -> None:
        self._owner = owner
        self._callback = callback
        self._closed = False

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._owner._callbacks.discard(self._callback)


class _FakeEventsClient:
    def __init__(self, backend: FakeSiopeBackend) -> None:
        self._backend = backend
        self._callbacks: set[Callable[[BroadcastEvent], Any]] = set()
        self._subs: list[FakeEventSubscription] = []
        self._queue: asyncio.Queue[BroadcastEvent] = asyncio.Queue()

    async def subscribe(self, callback: Callable[[BroadcastEvent], Any]) -> FakeEventSubscription:
        self._callbacks.add(callback)
        sub = FakeEventSubscription(self, callback)
        self._subs.append(sub)
        return sub

    async def emit(self, event: BroadcastEvent) -> None:
        await self._queue.put(event)
        for cb in tuple(self._callbacks):
            res = cb(event)
            if asyncio.iscoroutine(res):
                await res

    async def close_all(self) -> None:
        subs, self._subs = self._subs, []
        for sub in subs:
            await sub.close()
        self._callbacks.clear()


class _FakeAccountsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._items: dict[str, AccountInfo] = {}
        self._profiles: tuple[BrowserProfileInfo, ...] = (
            BrowserProfileInfo(
                family="chromium",
                cookie_backend="chrome",
                browser="chrome",
                profile_id="Default",
                profile_name="Default",
                is_default=True,
            ),
        )

    def _next_key(self, provider: str, label: str | None) -> tuple[str, str]:
        lbl = (label or provider).strip() or provider
        base = f"{provider}:{_slug(lbl)}"
        key = base
        idx = 2
        while key in self._items:
            key = f"{base}_{idx}"
            idx += 1
        return key, lbl

    def _register(
        self,
        provider: str,
        *,
        label: str | None = None,
        auth_method: str = "cookies",
        auth_browser: str | None = None,
        auth_profile: str | None = None,
    ) -> AccountInfo:
        prov = str(provider).strip().lower()
        key, lbl = self._next_key(prov, label)
        info = AccountInfo(
            key=key,
            provider=prov,
            label=lbl,
            enabled=True,
            authenticated=True,
            session_state="authenticated",
            capabilities=_DEFAULT_CAPS,
            auth_method=auth_method,
            auth_browser=auth_browser,
            auth_profile=auth_profile,
            updated_at=time.time(),
        )
        self._items[key] = info
        self._b._models_by_account.setdefault(key, _default_models(prov))
        self._b._remote_models_by_account.setdefault(key, list(self._b._models_by_account[key]))
        return info

    async def list(self) -> tuple[AccountInfo, ...]:
        return tuple(self._items.values())

    async def get(self, account_key: str) -> AccountInfo:
        if account_key not in self._items:
            raise NotFoundError(f"Account not found: {account_key}")
        return self._items[account_key]

    async def resolve(
        self, account: str | None = None, *, provider: str | None = None
    ) -> AccountInfo:
        if account and account in self._items:
            return self._items[account]
        q = (account or provider or "").strip().lower()
        for info in self._items.values():
            if info.key.lower() == q or info.label.lower() == q or info.provider.lower() == q:
                return info
        if not account and not provider and self._items:
            return next(iter(self._items.values()))
        raise NotFoundError(f"Account not found: {account or provider}")

    async def import_cookies(
        self,
        provider: str,
        cookies: list[RawCookie] | list[dict[str, Any]],
        *,
        label: str | None = None,
        client_req_id: str | None = None,
    ) -> AccountInfo:
        del cookies, client_req_id
        info = self._register(provider, label=label, auth_method="cookies")
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_ADDED, account_key=info.key)
        )
        return info

    async def import_cookie_file(
        self, provider: str, file_path: str | os.PathLike[str], *, label: str | None = None
    ) -> AccountInfo:
        del file_path
        return await self.import_cookies(provider, [], label=label)

    async def list_browser_profiles(
        self, browser: str | None = None
    ) -> tuple[BrowserProfileInfo, ...]:
        if not browser:
            return self._profiles
        b_low = browser.strip().lower()
        return tuple(p for p in self._profiles if p.browser.lower() == b_low)

    async def add_from_browser(
        self,
        provider: str,
        *,
        label: str | None = None,
        browser: str | None = None,
        profile_id: str | None = None,
    ) -> AccountInfo:
        info = self._register(
            provider,
            label=label,
            auth_method="browser",
            auth_browser=browser or "chrome",
            auth_profile=profile_id or "Default",
        )
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_ADDED, account_key=info.key)
        )
        return info

    async def auth_from_browser(
        self,
        provider: str = "all",
        *,
        browser: str | None = None,
        profile_id: str | None = None,
    ) -> BrowserAuthReport:
        del provider, browser, profile_id
        return BrowserAuthReport(added=(), updated=(), errors=())

    async def auth_login(
        self,
        provider: str,
        *,
        label: str | None = None,
        browser: str | None = None,
        timeout_ms: int = 120_000,
    ) -> AccountInfo:
        del timeout_ms
        info = self._register(
            provider,
            label=label,
            auth_method="login",
            auth_browser=browser or "chrome",
        )
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_ADDED, account_key=info.key)
        )
        return info

    async def rename(self, account_key: str, new_label: str) -> AccountInfo:
        info = await self.get(account_key)
        updated = replace(info, label=new_label, updated_at=time.time())
        self._items[account_key] = updated
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_UPDATED, account_key=account_key)
        )
        return updated

    async def set_enabled(self, account_key: str, enabled: bool) -> AccountInfo:
        info = await self.get(account_key)
        updated = replace(info, enabled=bool(enabled), updated_at=time.time())
        self._items[account_key] = updated
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_UPDATED, account_key=account_key)
        )
        return updated

    async def set_preferences(
        self,
        account_key: str,
        *,
        default_model: str | None = None,
        default_effort: str | None = None,
    ) -> AccountInfo:
        info = await self.get(account_key)
        updated = replace(
            info,
            default_model=default_model if default_model is not None else info.default_model,
            default_effort=default_effort if default_effort is not None else info.default_effort,
            updated_at=time.time(),
        )
        self._items[account_key] = updated
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_UPDATED, account_key=account_key)
        )
        return updated

    async def verify(self, account_key: str) -> VerifyAccountResult:
        info = await self.get(account_key)
        return VerifyAccountResult(account=info, refreshed=False, method=info.auth_method)

    async def update_credentials(
        self, account_key: str, cookies: list[RawCookie] | list[dict[str, Any]]
    ) -> AccountInfo:
        del cookies
        info = await self.get(account_key)
        updated = replace(
            info, authenticated=True, session_state="authenticated", updated_at=time.time()
        )
        self._items[account_key] = updated
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_UPDATED, account_key=account_key)
        )
        return updated

    async def remove(self, account_key: str) -> None:
        self._items.pop(account_key, None)
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.ACCOUNT_REMOVED, account_key=account_key)
        )


class _FakeModelsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b

    async def list(
        self,
        account_key: str,
        *,
        force_refresh: bool = False,
        temporary: bool = False,
        project_only: bool = False,
    ) -> tuple[ModelInfo, ...]:
        del force_refresh
        models = tuple(self._b._models_by_account.get(account_key, ()))
        return self.filter_for_context(models, temporary=temporary, project_only=project_only)

    async def sync_account(self, account_key: str) -> tuple[ModelInfo, ...]:
        remote = list(self._b._remote_models_by_account.get(account_key, ()))
        existing = list(self._b._models_by_account.get(account_key, ()))
        if remote and remote != existing:
            self._b._models_by_account[account_key] = remote
            await self._b.events.emit(
                BroadcastEvent(event_type=EventNames.MODELS_REFRESHED, account_key=account_key)
            )
        return tuple(self._b._models_by_account.get(account_key, ()))

    @staticmethod
    def filter_for_context(
        models: tuple[ModelInfo, ...],
        *,
        temporary: bool = False,
        project_only: bool = False,
    ) -> tuple[ModelInfo, ...]:
        if not temporary and not project_only:
            return models
        return tuple(
            m
            for m in models
            if (not temporary or m.supports_temporary)
            and (not project_only or m.supports_project_only)
        )


class _FakeProjectsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._items: dict[str, ProjectRecord] = {}
        self._attachments: dict[str, dict[str, ProjectAttachmentRecord]] = {}
        self._counter = 0

    async def list(self, account_key: str, *, sync: bool = False) -> tuple[ProjectRecord, ...]:
        if sync:
            await self.sync_account(account_key)
        return tuple(p for p in self._items.values() if p.account_key == account_key)

    async def get(self, project_id: str) -> ProjectRecord:
        if project_id not in self._items:
            raise NotFoundError(f"Project not found: {project_id}")
        return self._items[project_id]

    async def create(
        self,
        account_key: str,
        name: str,
        *,
        instructions: str = "",
        memory_share: bool = True,
    ) -> ProjectRecord:
        self._counter += 1
        pid = f"{account_key}::proj_{self._counter}"
        rec = ProjectRecord(
            id=pid,
            account_key=account_key,
            remote_id=f"rproj_{self._counter}",
            name=name,
            instructions=instructions,
            updated_at=time.time(),
            memory_scope=None if memory_share else "project_only",
        )
        self._items[pid] = rec
        self._attachments.setdefault(pid, {})
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.PROJECT_UPDATED,
                account_key=account_key,
                project_id=pid,
                data={"action": "created"},
            )
        )
        return rec

    async def list_attachments(self, project_id: str) -> tuple[ProjectAttachmentRecord, ...]:
        return tuple(self._attachments.get(project_id, {}).values())

    async def sync_account(self, account_key: str) -> tuple[ProjectRecord, ...]:
        remote_list = self._b._remote_projects_by_account.get(account_key, [])
        changed = False
        existing_by_remote = {
            p.remote_id: p for p in self._items.values() if p.account_key == account_key
        }
        for rp in remote_list:
            existing = existing_by_remote.get(rp.remote_id)
            if existing is None:
                pid = f"{account_key}::{rp.remote_id}"
                rec = ProjectRecord(
                    id=pid,
                    account_key=account_key,
                    remote_id=rp.remote_id,
                    name=rp.name,
                    instructions=rp.instructions,
                    updated_at=rp.updated_at,
                )
                self._items[pid] = rec
                self._attachments[pid] = {
                    att_id: ProjectAttachmentRecord(
                        id=att_id,
                        project_id=pid,
                        name=att_name,
                        mime_type=att_mime,
                        size_bytes=att_size,
                    )
                    for att_id, att_name, att_mime, att_size in rp.attachments
                }
                changed = True
            else:
                updated = replace(
                    existing,
                    name=rp.name,
                    instructions=rp.instructions,
                    updated_at=rp.updated_at,
                )
                if updated != existing:
                    self._items[existing.id] = updated
                    changed = True
                att_map = {
                    att_id: ProjectAttachmentRecord(
                        id=att_id,
                        project_id=existing.id,
                        name=att_name,
                        mime_type=att_mime,
                        size_bytes=att_size,
                    )
                    for att_id, att_name, att_mime, att_size in rp.attachments
                }
                if att_map != self._attachments.get(existing.id, {}):
                    self._attachments[existing.id] = att_map
                    changed = True
        if changed:
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.PROJECT_UPDATED,
                    account_key=account_key,
                    data={"action": "synced"},
                )
            )
        return tuple(p for p in self._items.values() if p.account_key == account_key)

    async def rename(self, project_id: str, name: str) -> ProjectRecord:
        rec = await self.get(project_id)
        updated = replace(rec, name=name, updated_at=time.time())
        self._items[project_id] = updated
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.PROJECT_UPDATED,
                account_key=rec.account_key,
                project_id=project_id,
                data={"action": "renamed"},
            )
        )
        return updated

    async def set_instructions(self, project_id: str, instructions: str) -> ProjectRecord:
        rec = await self.get(project_id)
        updated = replace(rec, instructions=instructions, updated_at=time.time())
        self._items[project_id] = updated
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.PROJECT_UPDATED,
                account_key=rec.account_key,
                project_id=project_id,
                data={"action": "updated"},
            )
        )
        return updated

    async def delete(self, project_id: str) -> None:
        rec = self._items.pop(project_id, None)
        self._attachments.pop(project_id, None)
        if rec is not None:
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.PROJECT_UPDATED,
                    account_key=rec.account_key,
                    project_id=project_id,
                    data={"action": "deleted"},
                )
            )

    async def add_attachment(
        self, project_id: str, file_path: str | os.PathLike[str], *, name: str | None = None
    ) -> ProjectAttachmentRecord:
        await self.get(project_id)
        p = Path(file_path)
        size = p.stat().st_size if p.is_file() else 0
        self._counter += 1
        rec = ProjectAttachmentRecord(
            id=f"patt_{self._counter}",
            project_id=project_id,
            name=name or p.name,
            mime_type="text/plain",
            size_bytes=size,
        )
        self._attachments.setdefault(project_id, {})[rec.id] = rec
        return rec

    async def delete_attachment(self, project_id: str, attachment_id: str) -> None:
        self._attachments.get(project_id, {}).pop(attachment_id, None)


class _FakeChatsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._items: dict[str, ChatSummary] = {}
        self._messages: dict[str, list[MessageRecord]] = {}
        self._counter = 0

    async def list(
        self,
        account_key: str | None = None,
        *,
        project_id: str | None = None,
        offset: int = 0,
        limit: int | None = 50,
    ) -> ChatPage:
        if self._b.list_delay > 0:
            await asyncio.sleep(self._b.list_delay)
        rows = [
            c
            for c in self._items.values()
            if (account_key is None or c.account_key == account_key)
            and (project_id is None or c.project_id == project_id)
        ]
        rows.sort(key=lambda c: c.updated_at, reverse=True)
        eff_limit = len(rows) if limit is None else max(0, limit)
        sliced = rows[offset : offset + eff_limit]
        return ChatPage(
            items=tuple(sliced),
            offset=offset,
            limit=eff_limit,
            has_more=(offset + len(sliced)) < len(rows),
            from_cache=True,
        )

    async def get_summary(self, chat_id: str) -> ChatSummary:
        if chat_id not in self._items:
            raise NotFoundError(f"Chat not found: {chat_id}")
        return self._items[chat_id]

    async def create(
        self,
        account_key: str,
        *,
        title: str | None = None,
        project_id: str | None = None,
        temporary: bool = False,
    ) -> ChatSummary:
        self._counter += 1
        cid = f"{account_key}::chat_{self._counter}"
        summary = ChatSummary(
            id=cid,
            account_key=account_key,
            remote_id=None if temporary else f"rchat_{self._counter}",
            title=title or "New Chat",
            project_id=project_id,
            temporary=temporary,
            updated_at=time.time(),
            synced_at=time.time(),
        )
        self._items[cid] = summary
        self._messages[cid] = []
        if not temporary:
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.CHAT_CREATED,
                    account_key=account_key,
                    chat_id=cid,
                    project_id=project_id,
                )
            )
        return summary

    async def get_messages(
        self,
        chat_id: str,
        *,
        limit: int | None = None,
        before_ordinal: int | None = None,
        tail: int | None = None,
        head: int | None = None,
        from_ordinal: int | None = None,
        to_ordinal: int | None = None,
        roles: list[str] | tuple[str, ...] | None = None,
    ) -> ChatWindow:
        summary = await self.get_summary(chat_id)
        msgs = list(self._messages.get(chat_id, ()))
        if roles is not None:
            role_set = set(roles)
            msgs = [m for m in msgs if m.role in role_set]
        if from_ordinal is not None:
            msgs = [m for m in msgs if m.ordinal >= from_ordinal]
        if to_ordinal is not None:
            msgs = [m for m in msgs if m.ordinal <= to_ordinal]
        if before_ordinal is not None:
            msgs = [m for m in msgs if m.ordinal < before_ordinal]

        has_older = False
        if head is not None:
            msgs = msgs[:head]
        elif tail is not None:
            has_older = len(msgs) > tail
            msgs = msgs[-tail:] if tail > 0 else []
        elif limit is not None and limit >= 0:
            has_older = len(msgs) > limit
            msgs = msgs[-limit:] if limit > 0 else []

        oldest = msgs[0].ordinal if msgs else None
        newest = msgs[-1].ordinal if msgs else None
        return ChatWindow(
            chat=summary,
            messages=tuple(msgs),
            has_older=has_older,
            oldest_ordinal=oldest,
            newest_ordinal=newest,
            from_cache=True,
        )

    async def open(
        self,
        chat_id: str,
        *,
        limit: int | None = None,
        before_ordinal: int | None = None,
    ) -> ChatWindow:
        return await self.get_messages(chat_id, limit=limit, before_ordinal=before_ordinal)

    async def get_all_messages(self, chat_id: str) -> tuple[MessageRecord, ...]:
        await self.get_summary(chat_id)
        return tuple(self._messages.get(chat_id, ()))

    async def rename(self, chat_id: str, title: str) -> ChatSummary:
        summary = await self.get_summary(chat_id)
        updated = replace(summary, title=title, updated_at=time.time())
        self._items[chat_id] = updated
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.CHAT_UPDATED,
                account_key=summary.account_key,
                chat_id=chat_id,
                data={"title_changed": True},
            )
        )
        return updated

    async def delete(self, chat_id: str) -> None:
        summary = self._items.pop(chat_id, None)
        self._messages.pop(chat_id, None)
        if summary is not None:
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.CHAT_DELETED,
                    account_key=summary.account_key,
                    chat_id=chat_id,
                )
            )

    async def branch(
        self, chat_id: str, message_id: str, *, title: str | None = None
    ) -> ChatSummary:
        src = await self.get_summary(chat_id)
        new_chat = await self.create(
            src.account_key,
            title=title or f"{src.title} (branch)",
            project_id=src.project_id,
        )
        copied: list[MessageRecord] = []
        for m in self._messages.get(chat_id, ()):
            copied.append(replace(m, chat_id=new_chat.id))
            if m.id == message_id:
                break
        self._messages[new_chat.id] = copied
        return new_chat

    async def move_to_project(self, chat_id: str, project_id: str | None) -> ChatSummary:
        summary = await self.get_summary(chat_id)
        updated = replace(summary, project_id=project_id, updated_at=time.time())
        self._items[chat_id] = updated
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.CHAT_UPDATED,
                account_key=summary.account_key,
                chat_id=chat_id,
                project_id=project_id,
            )
        )
        return updated

    async def sync_account(self, account_key: str) -> bool:
        remotes = self._b._remote_chats_by_account.get(account_key, [])
        changed = False
        existing_by_remote = {
            c.remote_id: c for c in self._items.values() if c.account_key == account_key
        }
        proj_by_remote = {
            p.remote_id: p.id
            for p in self._b.projects._items.values()
            if p.account_key == account_key and p.remote_id
        }
        for rc in remotes:
            proj_id = proj_by_remote.get(rc.project_remote_id) if rc.project_remote_id else None
            existing = existing_by_remote.get(rc.remote_id)
            if existing is None:
                cid = f"{account_key}::{rc.remote_id}"
                summary = ChatSummary(
                    id=cid,
                    account_key=account_key,
                    remote_id=rc.remote_id,
                    title=rc.title,
                    project_id=proj_id,
                    updated_at=rc.updated_at,
                    synced_at=time.time(),
                )
                self._items[cid] = summary
                self._messages[cid] = self._materialize_remote_messages(cid, rc.messages)
                changed = True
            else:
                if existing.title != rc.title or existing.project_id != proj_id:
                    self._items[existing.id] = replace(
                        existing, title=rc.title, project_id=proj_id, updated_at=rc.updated_at
                    )
                    changed = True
                if len(rc.messages) != len(self._messages.get(existing.id, ())):
                    self._messages[existing.id] = self._materialize_remote_messages(
                        existing.id, rc.messages
                    )
                    changed = True
        if changed:
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.CHAT_SYNCED,
                    account_key=account_key,
                    data={"changed": True},
                )
            )
        return changed

    async def sync_chat(self, chat_id: str) -> bool:
        summary = await self.get_summary(chat_id)
        if not summary.remote_id:
            return False
        remotes = self._b._remote_chats_by_account.get(summary.account_key, [])
        rc = next((r for r in remotes if r.remote_id == summary.remote_id), None)
        if rc is None:
            return False
        title_changed = summary.title != rc.title
        msgs_changed = len(rc.messages) != len(self._messages.get(chat_id, ()))
        if title_changed or msgs_changed:
            self._items[chat_id] = replace(summary, title=rc.title, synced_at=time.time())
            if msgs_changed:
                self._messages[chat_id] = self._materialize_remote_messages(chat_id, rc.messages)
            await self._b.events.emit(
                BroadcastEvent(
                    event_type=EventNames.CHAT_SYNCED,
                    account_key=summary.account_key,
                    chat_id=chat_id,
                    data={
                        "title_changed": title_changed,
                        "messages_changed": msgs_changed,
                    },
                )
            )
            return True
        return False

    async def evict(self, chat_id: str) -> None:
        del chat_id

    @staticmethod
    def _materialize_remote_messages(
        chat_id: str, rows: list[tuple[str, str, str | None, str | None]]
    ) -> list[MessageRecord]:
        out: list[MessageRecord] = []
        for idx, (role, text, model, effort) in enumerate(rows):
            out.append(
                MessageRecord(
                    id=f"{chat_id}_rm_{idx}",
                    chat_id=chat_id,
                    ordinal=idx,
                    role=role,
                    text=text,
                    parts=(PartRecord(id=f"p_{idx}", kind="text", text=text),),
                    model=model,
                    effort=effort,
                    created_at=time.time(),
                )
            )
        return out


class _FakeMessagesClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._counter = 0
        self._cancelled: set[str] = set()
        self.research_actions: list[tuple[str, str, str]] = []

    async def _stream_reply(
        self,
        chat_id: str,
        prompt: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        tool: str | Any | None = None,
    ) -> AsyncIterator[StreamUpdate]:
        summary = await self._b.chats.get_summary(chat_id)
        msgs = self._b.chats._messages.setdefault(chat_id, [])
        self._counter += 1
        seq = self._counter
        user_ord = (msgs[-1].ordinal + 1) if msgs else 0
        user_msg = MessageRecord(
            id=f"{chat_id}_u_{seq}",
            chat_id=chat_id,
            ordinal=user_ord,
            role="user",
            text=prompt,
            parts=(PartRecord(id=f"up_{seq}", kind="text", text=prompt),),
            model=model,
            effort=effort,
            created_at=time.time(),
        )
        msgs.append(user_msg)

        reply_text = f"Echo({prompt})"
        src = SourceRecord(id=f"src_{seq}", url="https://example.com", title="Example", cited=True)
        inline_art = ArtifactRecord(
            id=f"art_{seq}",
            kind="code",
            name="snippet.py",
            mime_type="text/x-python",
            has_inline_content=True,
        )
        remote_art = ArtifactRecord(
            id=f"rem_{seq}",
            kind="file",
            name="report.md",
            mime_type="text/markdown",
            download_url="https://example.com/report.md",
        )
        self._b._artifact_payloads[inline_art.id] = (
            "snippet.py",
            "text/x-python",
            b"print('hello')\n",
        )
        self._b._artifact_payloads[remote_art.id] = (
            "report.md",
            "text/markdown",
            b"# Remote Report\nGenerated by fake backend.\n",
        )

        tool_kind = getattr(tool, "kind", tool)
        research_rec: ResearchRecord | None = None
        if isinstance(tool, DeepResearchTool) or tool_kind == "research":
            research_rec = ResearchRecord(
                status="waiting_for_approval",
                session_id="res_1",
                plan_id="plan_1",
                plan_title="Deep Plan",
                plan_steps=("Search", "Synthesize"),
                countdown_seconds=10,
                conversation_id=chat_id,
                message_id=f"{chat_id}_a_{seq}",
            )

        asst_msg = MessageRecord(
            id=f"{chat_id}_a_{seq}",
            chat_id=chat_id,
            ordinal=user_ord + 1,
            role="assistant",
            text=reply_text,
            parts=(
                PartRecord(id=f"th_{seq}", kind="thinking", text="Thinking..."),
                PartRecord(id=f"out_{seq}", kind="text", text=reply_text),
            ),
            sources=(src,),
            artifacts=(inline_art, remote_art),
            research=research_rec,
            metrics=MessageMetrics(
                duration_seconds=0.1,
                thinking_seconds=0.05,
                token_count=max(1, len(reply_text.split())),
                tokens_per_second=20.0,
            ),
            model=model,
            effort=effort,
            created_at=time.time(),
        )

        updates: list[StreamUpdate] = [
            StreamUpdate(
                kind="thinking_delta", chat_id=chat_id, part_id=f"th_{seq}", delta="Thinking..."
            ),
            StreamUpdate(
                kind="thinking_end", chat_id=chat_id, part_id=f"th_{seq}", text="Thinking..."
            ),
            StreamUpdate(
                kind="text_delta", chat_id=chat_id, part_id=f"out_{seq}", delta=reply_text
            ),
            StreamUpdate(kind="text_end", chat_id=chat_id, part_id=f"out_{seq}", text=reply_text),
        ]
        if research_rec is not None:
            updates.append(
                StreamUpdate(kind="research_plan", chat_id=chat_id, research=research_rec)
            )

        self._cancelled.discard(chat_id)
        for upd in updates:
            if chat_id in self._cancelled:
                return
            if self._b.stream_delay > 0:
                await asyncio.sleep(self._b.stream_delay)
            yield upd

        if chat_id in self._cancelled:
            return
        if self._b.wait_delay > 0:
            await asyncio.sleep(self._b.wait_delay)
        msgs.append(asst_msg)
        self._b.chats._items[chat_id] = replace(summary, updated_at=time.time())
        yield StreamUpdate(kind="generation_end", chat_id=chat_id, message=asst_msg)
        yield StreamUpdate(kind="completed", chat_id=chat_id, message=asst_msg)
        await self._b.events.emit(
            BroadcastEvent(
                event_type=EventNames.MESSAGE_SAVED,
                account_key=summary.account_key,
                chat_id=chat_id,
                data={"message_id": asst_msg.id},
            )
        )

    async def send(
        self,
        chat_id: str,
        prompt: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        tool: str | Any | None = None,
        attachments: list[str] | None = None,
        tool_timeout: float | None = None,
    ) -> AsyncIterator[StreamUpdate]:
        del attachments, tool_timeout
        async for upd in self._stream_reply(chat_id, prompt, model=model, effort=effort, tool=tool):
            yield upd

    async def edit(
        self,
        chat_id: str,
        message_id: str,
        prompt: str,
        *,
        model: str | None = None,
        effort: str | None = None,
    ) -> AsyncIterator[StreamUpdate]:
        del message_id
        async for upd in self._stream_reply(
            chat_id, f"edited:{prompt}", model=model, effort=effort
        ):
            yield upd

    async def retry(
        self,
        chat_id: str,
        message_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
    ) -> AsyncIterator[StreamUpdate]:
        async for upd in self._stream_reply(
            chat_id, f"retried:{message_id}", model=model, effort=effort
        ):
            yield upd

    async def cancel(self, chat_id: str | None = None, *, stream_id: int | None = None) -> bool:
        del stream_id
        if chat_id:
            self._cancelled.add(chat_id)
            return True
        return False

    async def research_action(
        self,
        chat_id: str,
        message_id: str,
        action: str,
        *,
        timeout_seconds: float | None = None,
    ) -> ResearchRecord:
        del timeout_seconds
        self.research_actions.append((chat_id, message_id, action))
        status_map = {
            "start": "running",
            "pause": "paused",
            "cancel": "cancelled",
            "wait": "completed",
        }
        return ResearchRecord(
            status=status_map.get(action, action),
            session_id="res_1",
            plan_id="plan_1",
            plan_title="Deep Plan",
            plan_steps=("Step 1", "Step 2"),
            conversation_id=chat_id,
            message_id=message_id,
        )

    async def start_research(self, chat_id: str, message_id: str) -> ResearchRecord:
        return await self.research_action(chat_id, message_id, "start")

    async def pause_research(self, chat_id: str, message_id: str) -> ResearchRecord:
        return await self.research_action(chat_id, message_id, "pause")

    async def cancel_research(self, chat_id: str, message_id: str) -> ResearchRecord:
        return await self.research_action(chat_id, message_id, "cancel")

    async def wait_research(
        self, chat_id: str, message_id: str, *, timeout: float | None = None
    ) -> ResearchRecord:
        return await self.research_action(chat_id, message_id, "wait", timeout_seconds=timeout)


class FakeAudioSession:
    """In-memory audio session matching `siopechat_backend.ManagedAudioSession`."""

    def __init__(
        self,
        provider: str,
        *,
        result_text: str = "transcribed text",
        partial_text: str = "transcribed",
        language: str | None = None,
    ) -> None:
        self.provider = provider
        self.result_text = result_text
        self.partial_text = partial_text
        self.language = language
        self.sent_chunks: list[bytes] = []
        self.entered = False
        self.finished = False
        self.cancelled = False
        self.exited = False
        self._queue: asyncio.Queue[AudioStreamEvent | None] = asyncio.Queue()

    async def __aenter__(self) -> FakeAudioSession:
        self.entered = True
        if self.partial_text:
            await self._queue.put(AudioStreamEvent(kind="partial", text=self.partial_text))
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.exited = True
        await self._queue.put(None)

    async def send(self, pcm: bytes) -> None:
        self.sent_chunks.append(pcm)

    async def finish(self) -> Any:
        self.finished = True
        await self._queue.put(AudioStreamEvent(kind="final", text=self.result_text, is_final=True))
        await self._queue.put(None)
        return TranscriptionResult(
            text=self.result_text,
            provider=self.provider,
            language=self.language or "en",
            duration_seconds=0.8,
        )

    async def cancel(self) -> None:
        self.cancelled = True
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[AudioStreamEvent]:
        while True:
            ev = await self._queue.get()
            if ev is None:
                break
            yield ev


class _FakeAudioClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sessions: list[FakeAudioSession] = []
        self.result_text_by_account: dict[str, str] = {}
        self.partial_text_by_account: dict[str, str] = {}
        self.default_result_text = "transcribed text"
        self.default_partial_text = "transcribed"

    def set_result(self, account_key: str, *, text: str, partial: str | None = None) -> None:
        self.result_text_by_account[account_key] = text
        if partial is not None:
            self.partial_text_by_account[account_key] = partial

    async def get_limits(self, account_key: str) -> AudioLimits:
        provider = account_key.split(":", 1)[0]
        return AudioLimits(
            sample_rate_hz=16000,
            channels=1,
            max_duration_seconds=300.0,
            max_bytes=25 * 1024 * 1024,
            supported_formats=(AudioFormat.PCM16, AudioFormat.WAV, AudioFormat.OPUS),
            supports_live_stream=True,
            supports_language_hint=(provider != "grok"),
        )

    async def supports_transcription(self, account_key: str) -> bool:
        del account_key
        return True

    async def inspect(
        self,
        file_path: str | os.PathLike[str] | None = None,
        *,
        audio_bytes_b64: str | None = None,
        filename: str | None = None,
        format: str | None = None,
        sample_rate_hz: int = 16000,
        channels: int = 1,
    ) -> AudioInfo:
        del audio_bytes_b64, filename
        size = Path(file_path).stat().st_size if file_path and Path(file_path).is_file() else 3200
        return AudioInfo(
            format=format or AudioFormat.WAV,
            size_bytes=size,
            sample_rate_hz=sample_rate_hz,
            channels=channels,
            sample_width=2,
            duration_seconds=round(size / 32000, 3),
        )

    async def validate(
        self,
        account_key: str,
        file_path: str | os.PathLike[str] | None = None,
        *,
        audio_bytes_b64: str | None = None,
        filename: str | None = None,
        format: str | None = None,
        sample_rate_hz: int = 0,
        channels: int = 0,
    ) -> AudioInfo:
        del account_key
        return await self.inspect(
            file_path,
            audio_bytes_b64=audio_bytes_b64,
            filename=filename,
            format=format,
            sample_rate_hz=sample_rate_hz or 16000,
            channels=channels or 1,
        )

    async def transcribe(
        self,
        account_key: str,
        file_path: str | os.PathLike[str],
        *,
        language: str | None = None,
    ) -> TranscriptionResult:
        self.calls.append(
            (
                "transcribe",
                {"account_key": account_key, "file_path": str(file_path), "language": language},
            )
        )
        text = self.result_text_by_account.get(account_key, self.default_result_text)
        return TranscriptionResult(
            text=text,
            provider=account_key.split(":", 1)[0],
            language=language or "en",
            duration_seconds=1.0,
        )

    async def session(
        self,
        account_key: str,
        *,
        sample_rate_hz: int = 16000,
        channels: int = 1,
        language: str | None = None,
    ) -> FakeAudioSession:
        self.calls.append(
            (
                "session",
                {
                    "account_key": account_key,
                    "sample_rate_hz": sample_rate_hz,
                    "channels": channels,
                    "language": language,
                },
            )
        )
        sess = FakeAudioSession(
            account_key.split(":", 1)[0],
            result_text=self.result_text_by_account.get(account_key, self.default_result_text),
            partial_text=self.partial_text_by_account.get(account_key, self.default_partial_text),
            language=language,
        )
        self.sessions.append(sess)
        return sess


class _FakeDownloadsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._items: dict[str, DownloadRecord] = {}
        self._counter = 0

    @property
    def _downloads_dir(self) -> Path:
        d = self._b.paths.data_dir / "downloads"
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def list(
        self,
        *,
        account_key: str | None = None,
        chat_id: str | None = None,
        limit: int = 50,
    ) -> tuple[DownloadRecord, ...]:
        rows = [
            d
            for d in self._items.values()
            if (account_key is None or d.account_key == account_key)
            and (chat_id is None or d.chat_id == chat_id)
        ]
        return tuple(rows[:limit])

    async def download_artifact(
        self, chat_id: str, artifact_ref: str, *, filename: str | None = None
    ) -> DownloadRecord:
        summary = await self._b.chats.get_summary(chat_id)
        payload = self._b._artifact_payloads.get(artifact_ref)
        if payload is None:
            for m in self._b.chats._messages.get(chat_id, ()):
                for a in m.artifacts:
                    if a.id == artifact_ref or a.name == artifact_ref:
                        payload = self._b._artifact_payloads.get(a.id, (a.name, a.mime_type, b""))
                        break
        if payload is None:
            raise NotFoundError(f"Artifact not found: {artifact_ref}")
        default_name, mime, content = payload
        target_name = filename or default_name
        out_path = self._downloads_dir / _safe_filename(target_name)
        out_path.write_bytes(content)
        self._counter += 1
        rec = DownloadRecord(
            id=f"dl_{self._counter}",
            account_key=summary.account_key,
            chat_id=chat_id,
            title=summary.title,
            name=target_name,
            path=str(out_path),
            mime_type=mime,
            size_bytes=len(content),
            created_at=time.time(),
        )
        self._items[rec.id] = rec
        return rec

    async def list_chat_attachments(self, chat_id: str) -> tuple[UserAttachmentRecord, ...]:
        out: list[UserAttachmentRecord] = []
        for m in self._b.chats._messages.get(chat_id, ()):
            out.extend(m.attachments)
        return tuple(out)

    async def download_user_attachment(
        self, chat_id: str, attachment_ref: str, *, filename: str | None = None
    ) -> DownloadRecord:
        summary = await self._b.chats.get_summary(chat_id)
        target_name = filename or attachment_ref
        out_path = self._downloads_dir / _safe_filename(target_name)
        out_path.write_bytes(b"attachment")
        self._counter += 1
        rec = DownloadRecord(
            id=f"dl_{self._counter}",
            account_key=summary.account_key,
            chat_id=chat_id,
            title=summary.title,
            name=target_name,
            path=str(out_path),
            size_bytes=10,
            created_at=time.time(),
        )
        self._items[rec.id] = rec
        return rec

    async def remove(self, download_id: str, *, delete_file: bool = True) -> bool:
        rec = self._items.pop(download_id, None)
        if rec is None:
            return False
        if delete_file:
            with contextlib.suppress(OSError):
                Path(rec.path).unlink(missing_ok=True)
        return True

    async def read_preview(
        self,
        path: str | os.PathLike[str],
        *,
        max_bytes: int | None = None,
        max_chars: int = 16384,
    ) -> FilePreview:
        p = Path(path)
        data = p.read_bytes()
        limit = max_bytes if max_bytes is not None else max_chars
        truncated = len(data) > limit
        text = data[:limit].decode("utf-8", errors="replace")
        lang = "python" if p.suffix == ".py" else ("markdown" if p.suffix == ".md" else None)
        return FilePreview(
            name=p.name,
            path=str(p),
            mime_type="text/x-python" if lang == "python" else "text/plain",
            language=lang,
            text=text,
            truncated=truncated,
            is_binary=False,
            size_bytes=len(data),
        )

    async def export_chat(
        self, chat_id: str, *, format: str = "markdown", output_name: str | None = None
    ) -> str:
        summary = await self._b.chats.get_summary(chat_id)
        msgs = self._b.chats._messages.get(chat_id, ())
        ext = "md" if format == "markdown" else "json"
        fname = output_name or f"{_safe_filename(summary.title)}.{ext}"
        out_path = self._downloads_dir / fname
        if format == "markdown":
            lines = [f"# {summary.title}", ""]
            for m in msgs:
                lines.append(f"## {m.role}\n\n{m.text}\n")
            out_path.write_text("\n".join(lines), encoding="utf-8")
        else:
            payload = {
                "chat_id": summary.id,
                "title": summary.title,
                "messages": [
                    {"id": m.id, "ordinal": m.ordinal, "role": m.role, "text": m.text} for m in msgs
                ],
            }
            out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return str(out_path)


class _FakeSearchClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b

    async def query(
        self,
        text: str,
        *,
        scope: str = "all",
        account_key: str | None = None,
        chat_id: str | None = None,
        limit: int = 50,
    ) -> tuple[SearchResult, ...]:
        q = text.strip().lower()
        hits: list[SearchResult] = []
        for cid, summary in self._b.chats._items.items():
            if account_key and summary.account_key != account_key:
                continue
            if chat_id and cid != chat_id:
                continue
            if scope in {"all", "chats"} and q in summary.title.lower():
                hits.append(SearchResult(kind="chat", id=cid, title=summary.title, chat_id=cid))
            for m in self._b.chats._messages.get(cid, ()):
                if scope in {"all", "messages"} and q in m.text.lower():
                    hits.append(
                        SearchResult(
                            kind="message",
                            id=m.id,
                            title=summary.title,
                            snippet=m.text[:120],
                            chat_id=cid,
                            message_id=m.id,
                            ordinal=m.ordinal,
                        )
                    )
                if scope in {"all", "artifacts"}:
                    for a in m.artifacts:
                        if q in a.name.lower():
                            hits.append(
                                SearchResult(
                                    kind="artifact",
                                    id=a.id,
                                    title=a.name,
                                    chat_id=cid,
                                    message_id=m.id,
                                    local_path=a.local_path,
                                )
                            )
                if scope in {"all", "sources"}:
                    for s in m.sources:
                        if q in s.url.lower() or q in s.title.lower():
                            hits.append(
                                SearchResult(
                                    kind="source",
                                    id=s.id,
                                    title=s.title or s.url,
                                    snippet=s.snippet,
                                    chat_id=cid,
                                    message_id=m.id,
                                    url=s.url,
                                )
                            )
        return tuple(hits[:limit])


class _FakeTagsClient:
    def __init__(self) -> None:
        self._items: dict[str, TagRecord] = {}

    async def list(self) -> tuple[TagRecord, ...]:
        return tuple(self._items.values())

    async def get(self, name: str) -> TagRecord | None:
        return self._items.get(name.lstrip("@"))

    async def set(self, name: str, value: str) -> TagRecord:
        clean = name.lstrip("@")
        rec = TagRecord(name=clean, value=value, updated_at=time.time())
        self._items[clean] = rec
        return rec

    async def delete(self, name: str) -> bool:
        return self._items.pop(name.lstrip("@"), None) is not None


class _FakeSettingsClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._settings = AppSettings()

    async def get(self) -> AppSettings:
        return self._settings

    async def update(self, **patch: Any) -> AppSettings:
        self._settings = replace(self._settings, **patch)
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.SETTINGS_CHANGED, data=dict(patch))
        )
        return self._settings


class _FakeSchedulesClient:
    def __init__(self, b: FakeSiopeBackend) -> None:
        self._b = b
        self._items: dict[str, ScheduleRecord] = {}
        self._counter = 0

    async def list(self) -> tuple[ScheduleRecord, ...]:
        return tuple(self._items.values())

    async def create(
        self,
        name: str,
        expr: str,
        *,
        kind: str = "once",
        timezone: str | None = None,
        misfire_policy: str | None = None,
        account_key: str | None = None,
        chat_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        prompt: str = "",
        notify: bool = True,
    ) -> ScheduleRecord:
        self._counter += 1
        sid = f"sched_{self._counter}"
        rec = ScheduleRecord(
            id=sid,
            name=name,
            kind=kind,
            expr=expr,
            timezone=timezone or "UTC",
            next_run_at_utc=time.time() + 60.0,
            misfire_policy=misfire_policy or "skip",
            enabled=True,
            account_key=account_key,
            chat_id=chat_id,
            model=model,
            effort=effort,
            prompt=prompt,
            notify=notify,
            updated_at=time.time(),
        )
        self._items[sid] = rec
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.SCHEDULE_UPDATED, data={"id": sid})
        )
        return rec

    async def get(self, schedule_id: str) -> ScheduleRecord:
        if schedule_id not in self._items:
            raise NotFoundError(f"Schedule not found: {schedule_id}")
        return self._items[schedule_id]

    async def update(self, schedule_id: str, **fields: Any) -> ScheduleRecord:
        rec = await self.get(schedule_id)
        updated = replace(rec, **fields, updated_at=time.time())
        self._items[schedule_id] = updated
        await self._b.events.emit(
            BroadcastEvent(event_type=EventNames.SCHEDULE_UPDATED, data={"id": schedule_id})
        )
        return updated

    async def set_enabled(self, schedule_id: str, enabled: bool) -> ScheduleRecord:
        return await self.update(schedule_id, enabled=enabled)

    async def delete(self, schedule_id: str) -> bool:
        removed = self._items.pop(schedule_id, None) is not None
        if removed:
            await self._b.events.emit(
                BroadcastEvent(event_type=EventNames.SCHEDULE_UPDATED, data={"id": schedule_id})
            )
        return removed


class _FakeUpdaterClient:
    async def check_update(
        self,
        package_name: str | None = None,
        *,
        current_version: str | None = None,
        force: bool = False,
    ) -> UpdateInfo:
        del force
        cur = current_version or "2.0.0"
        return UpdateInfo(
            package_name=package_name or "siopechat",
            current_version=cur,
            latest_version=cur,
            update_available=False,
            install_method="pip",
        )

    @classmethod
    def can_self_upgrade(cls, install_method: str | None) -> bool:
        return bool(install_method and install_method.lower() in _SELF_UPGRADEABLE)


class FakeSiopeBackend:
    """In-memory v2 fake matching `siopechat_backend.SiopeBackend` without spawning a daemon."""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        *,
        stream_delay: float = 0.0,
        wait_delay: float = 0.0,
        list_delay: float = 0.0,
        server_hello: dict[str, Any] | None = None,
    ) -> None:
        self.paths = AppPaths.resolve(root)
        self.paths.config_dir.mkdir(parents=True, exist_ok=True)
        self.paths.data_dir.mkdir(parents=True, exist_ok=True)
        self.stream_delay = stream_delay
        self.wait_delay = wait_delay
        self.list_delay = list_delay
        self._server_hello: dict[str, Any] = dict(
            server_hello
            or {
                "state": "active",
                "daemon_version": "2.0.0",
                "protocol_version": 2,
                "update_notice": None,
            }
        )
        self.autostart_enabled = False
        self._models_by_account: dict[str, list[ModelInfo]] = {}
        self._remote_models_by_account: dict[str, list[ModelInfo]] = {}
        self._remote_projects_by_account: dict[str, list[_FakeRemoteProject]] = {}
        self._remote_chats_by_account: dict[str, list[_FakeRemoteChat]] = {}
        self._artifact_payloads: dict[str, tuple[str, str, bytes]] = {}
        self._remote_counter = 0

        self.events = _FakeEventsClient(self)
        self.accounts = _FakeAccountsClient(self)
        self.models = _FakeModelsClient(self)
        self.projects = _FakeProjectsClient(self)
        self.chats = _FakeChatsClient(self)
        self.messages = _FakeMessagesClient(self)
        self.audio = _FakeAudioClient(self)
        self.downloads = _FakeDownloadsClient(self)
        self.search = _FakeSearchClient(self)
        self.tags = _FakeTagsClient()
        self.settings = _FakeSettingsClient(self)
        self.schedules = _FakeSchedulesClient(self)
        self.updater = _FakeUpdaterClient()

    @property
    def server_hello(self) -> dict[str, Any]:
        return self._server_hello

    # ------------------------------------------------------------------
    # Test seeding helpers (never shadow real SDK method names)
    # ------------------------------------------------------------------

    def set_models(self, account_key: str, models: list[ModelInfo]) -> None:
        self._models_by_account[account_key] = list(models)
        self._remote_models_by_account[account_key] = list(models)

    def add_remote_model(self, account_key: str, model: ModelInfo) -> None:
        self._remote_models_by_account.setdefault(account_key, []).append(model)

    def add_remote_project(
        self,
        account_key: str,
        name: str,
        *,
        instructions: str = "",
        attachments: list[tuple[str, str, str, int]] | None = None,
    ) -> str:
        self._remote_counter += 1
        rid = f"rproj_{self._remote_counter}"
        self._remote_projects_by_account.setdefault(account_key, []).append(
            _FakeRemoteProject(
                remote_id=rid,
                name=name,
                instructions=instructions,
                attachments=list(attachments or ()),
            )
        )
        return rid

    def add_remote_chat(
        self,
        account_key: str,
        title: str,
        *,
        project_remote_id: str | None = None,
        messages: list[tuple[str, str, str | None, str | None]] | None = None,
    ) -> str:
        self._remote_counter += 1
        rid = f"rchat_{self._remote_counter}"
        self._remote_chats_by_account.setdefault(account_key, []).append(
            _FakeRemoteChat(
                remote_id=rid,
                title=title,
                project_remote_id=project_remote_id,
                messages=list(messages or ()),
            )
        )
        return rid

    def rename_remote_chat(self, account_key: str, remote_id: str, new_title: str) -> None:
        for rc in self._remote_chats_by_account.get(account_key, []):
            if rc.remote_id == remote_id:
                rc.title = new_title
                rc.updated_at = time.time()
                return

    def append_remote_message(
        self,
        account_key: str,
        remote_id: str,
        role: str,
        text: str,
        *,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        for rc in self._remote_chats_by_account.get(account_key, []):
            if rc.remote_id == remote_id:
                rc.messages.append((role, text, model, effort))
                rc.updated_at = time.time()
                return

    def seed_messages(
        self, chat_id: str, messages: list[MessageRecord] | tuple[MessageRecord, ...]
    ) -> None:
        self.chats._messages[chat_id] = list(messages)

    # ------------------------------------------------------------------
    # Top-level v2 facade methods
    # ------------------------------------------------------------------

    async def sync_account(self, account_key: str) -> SyncAccountResult:
        prev_models = list(self._models_by_account.get(account_key, ()))
        new_models = list(await self.models.sync_account(account_key))
        models_synced = len(new_models) if new_models != prev_models else 0
        prev_projs = {
            p.id: (p.name, p.instructions)
            for p in self.projects._items.values()
            if p.account_key == account_key
        }
        cur_projs = await self.projects.sync_account(account_key)
        projects_synced = sum(
            1 for p in cur_projs if prev_projs.get(p.id) != (p.name, p.instructions)
        )
        chats_changed = await self.chats.sync_account(account_key)
        return SyncAccountResult(
            chats_changed=chats_changed,
            projects_synced=projects_synced,
            models_synced=models_synced,
        )

    async def sync_all(self) -> dict[str, SyncAccountResult]:
        out: dict[str, SyncAccountResult] = {}
        for acc in await self.accounts.list():
            if acc.enabled:
                out[acc.key] = await self.sync_account(acc.key)
        return out

    async def status(self) -> dict[str, Any]:
        return {
            "state": self._server_hello.get("state", "active"),
            "autostart": self.autostart_enabled,
        }

    async def set_autostart(self, enabled: bool) -> dict[str, Any]:
        self.autostart_enabled = bool(enabled)
        return {"enabled": self.autostart_enabled}

    async def quotas(self, account_key: str | None = None) -> tuple[QuotaRecord, ...]:
        del account_key
        return ()

    async def agent_runs(
        self, account_key: str | None = None, *, limit: int = 50
    ) -> tuple[AgentRunRecord, ...]:
        del account_key, limit
        return ()

    async def subscribe_events(self) -> None:
        return None

    async def next_event(self) -> BroadcastEvent:
        return await self.events._queue.get()

    async def close(self) -> None:
        await self.events.close_all()


@contextlib.asynccontextmanager
async def open_fake_backend(
    root: str | os.PathLike[str] | None = None,
    *,
    stream_delay: float = 0.0,
    wait_delay: float = 0.0,
    list_delay: float = 0.0,
    server_hello: dict[str, Any] | None = None,
) -> AsyncIterator[FakeSiopeBackend]:
    backend = FakeSiopeBackend(
        root,
        stream_delay=stream_delay,
        wait_delay=wait_delay,
        list_delay=list_delay,
        server_hello=server_hello,
    )
    try:
        yield backend
    finally:
        await backend.close()


__all__ = [
    "BrowserAuthError",
    "FakeAudioSession",
    "FakeEventSubscription",
    "FakeSiopeBackend",
    "open_fake_backend",
]
