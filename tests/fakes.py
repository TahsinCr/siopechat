"""Offline fake AsyncWebAIProvider test doubles for siopechat-backend."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from webaiprovider import (
    Artifact,
    ArtifactDiscovered,
    AudioFormat,
    AudioInfo,
    AudioLimits,
    Capability,
    DeepResearchTool,
    EffortRef,
    EffortSet,
    GenerationEnd,
    Message,
    ModelRef,
    ModelSelection,
    OutputBegin,
    OutputDelta,
    OutputEnd,
    ResearchPlan,
    ResearchPlanReady,
    ResearchProgressEvent,
    ResearchState,
    ResearchStatus,
    Response,
    Source,
    SourceDiscovered,
    ThinkingBegin,
    ThinkingDelta,
    ThinkingEnd,
    TranscriptionEvent,
    TranscriptionResult,
)
from webaiprovider.accounts import SessionState, SessionStatus


@dataclass
class FakeProjectInstruction:
    text: str = ""

    async def get(self) -> str:
        return self.text

    async def edit(self, text: str) -> str:
        self.text = text
        return self.text

    async def clear(self) -> None:
        self.text = ""


@dataclass
class FakeProjectAttachment:
    id: str
    name: str
    mime_type: str = "text/plain"
    size: int | None = None
    resource_type: str | None = None


class FakeProjectAttachments:
    def __init__(self) -> None:
        self.items: dict[str, FakeProjectAttachment] = {}
        self._counter = 0

    async def list(self) -> list[FakeProjectAttachment]:
        return list(self.items.values())

    async def create(
        self,
        file_or_data: Any,
        *,
        resource_type: str | None = None,
        name: str | None = None,
        mime_type: str | None = None,
    ) -> FakeProjectAttachment:
        self._counter += 1
        att_id = f"att_{self._counter}"
        size = len(file_or_data) if isinstance(file_or_data, (bytes, str)) else 12
        item = FakeProjectAttachment(
            id=att_id,
            name=name or f"attachment_{self._counter}.txt",
            mime_type=mime_type or "text/plain",
            size=size,
            resource_type=resource_type,
        )
        self.items[att_id] = item
        return item

    async def delete(self, attachment_id: str) -> None:
        self.items.pop(attachment_id, None)


class FakeProject:
    def __init__(self, project_id: str, title: str, instruction: str = "") -> None:
        self.id = project_id
        self.remote_id = project_id
        self.title = title
        self.instruction = FakeProjectInstruction(instruction)
        self.attachments = FakeProjectAttachments()
        self.deleted = False

    async def rename(self, title: str) -> None:
        self.title = title

    async def delete(self) -> None:
        self.deleted = True


class FakeProjectsCollection:
    def __init__(self) -> None:
        self.projects: dict[str, FakeProject] = {}
        self._counter = 0

    async def list(self, *, limit: int | None = None) -> list[FakeProject]:
        items = list(self.projects.values())
        return items if limit is None else items[:limit]

    async def get(self, project_id: str) -> FakeProject:
        return self.projects[project_id]

    async def create(self, title: str, *, instruction: str | None = None) -> FakeProject:
        self._counter += 1
        pid = f"proj_{self._counter}"
        proj = FakeProject(pid, title, instruction or "")
        self.projects[pid] = proj
        return proj


class FakeOperation:
    """Fake AsyncMessageOperation supporting streaming, wait, and cancellation."""

    def __init__(
        self,
        events: list[Any],
        response: Response,
        *,
        delay: float = 0.0,
        wait_delay: float = 0.0,
    ) -> None:
        self._events = events
        self._response = response
        self._delay = delay
        self._wait_delay = wait_delay
        self.cancelled = False

    async def stream(self) -> AsyncIterator[Any]:
        for item in self._events:
            if self.cancelled:
                break
            if self._delay > 0:
                await asyncio.sleep(self._delay)
            yield item

    async def wait(self) -> Response:
        if self._wait_delay > 0:
            await asyncio.sleep(self._wait_delay)
        return self._response

    async def cancel(self) -> None:
        self.cancelled = True


class FakeResponseHandle(Response):
    """Response subclass with programmable Deep Research & branch hooks."""

    def __init__(
        self, *args: Any, provider: FakeAsyncProvider | None = None, **kwargs: Any
    ) -> None:
        Response.__init__(self, *args, **kwargs)
        self._provider = provider
        self.research_actions: list[str] = []

    async def branch(self, *, title: str | None = None) -> FakeChat:
        assert self._provider is not None
        return await self._provider.chats.create(title=title or "Branched Chat")

    async def start_research(self, *, timeout: float | None = None) -> Response:
        del timeout
        self.research_actions.append("start")
        self.research = ResearchState(
            status=ResearchStatus.RUNNING,
            session_id="res_1",
            plan=ResearchPlan(plan_id="plan_1", title="Plan", steps=("Step 1", "Step 2")),
            conversation_id="conv_1",
            message_id=self.id,
        )
        return self

    async def pause_research(self) -> Response:
        self.research_actions.append("pause")
        self.research = ResearchState(
            status=ResearchStatus.PAUSED, session_id="res_1", message_id=self.id
        )
        return self

    async def cancel_research(self) -> Response:
        self.research_actions.append("cancel")
        self.research = ResearchState(
            status=ResearchStatus.CANCELLED, session_id="res_1", message_id=self.id
        )
        return self

    async def wait_research(self, *, timeout: float | None = None) -> Response:
        del timeout
        self.research_actions.append("wait")
        self.research = ResearchState(
            status=ResearchStatus.COMPLETED,
            session_id="res_1",
            plan=ResearchPlan(plan_id="plan_1", title="Plan", steps=("Step 1", "Step 2")),
            conversation_id="conv_1",
            message_id=self.id,
        )
        return self


class FakeResponsesCollection:
    def __init__(self, chat: FakeChat) -> None:
        self._chat = chat
        self._counter = 0

    async def list(self, *, limit: int | None = 50, fresh: bool = False) -> list[Response]:
        del fresh
        return list(self._chat.history[: limit or 50])

    async def create(
        self,
        prompt: Any,
        *,
        model: Any = None,
        attachments: Any = None,
        tool: Any = None,
        tool_timeout: float | None = None,
        **metadata: Any,
    ) -> FakeOperation:
        del attachments, tool_timeout, metadata
        self._counter += 1
        prov_type = getattr(getattr(self._chat, "provider", None), "provider_type", None)
        prov_tag = str(getattr(prov_type, "value", prov_type) or "fake")
        resp_id = f"{prov_tag}_{self._chat.id}_resp_{self._counter}"
        reply_text = f"Echo({prompt})"
        src = Source(
            id=f"src_{self._counter}", url="https://example.com", title="Example", cited=True
        )
        inline_art = Artifact(
            id=f"art_{self._counter}",
            kind="code",
            name="snippet.py",
            mime_type="text/x-python",
            content="print('hello')\n",
        )
        remote_art = Artifact(
            id=f"rem_{self._counter}",
            kind="file",
            name="report.md",
            mime_type="text/markdown",
            download_url="https://example.com/report.md",
        )

        events: list[Any] = [
            ThinkingBegin(part_id="th_1"),
            ThinkingDelta(part_id="th_1", delta="Thinking..."),
            ThinkingEnd(part_id="th_1", text="Thinking..."),
            OutputBegin(part_id="out_1"),
            OutputDelta(part_id="out_1", delta=reply_text),
            OutputEnd(part_id="out_1", text=reply_text),
            SourceDiscovered(source=src),
            ArtifactDiscovered(artifact=inline_art),
            ArtifactDiscovered(artifact=remote_art),
        ]

        research_state: ResearchState | None = None
        if isinstance(tool, DeepResearchTool):
            research_state = ResearchState(
                status=ResearchStatus.WAITING_FOR_APPROVAL,
                session_id="res_1",
                plan=ResearchPlan(
                    plan_id="plan_1",
                    title="Deep Plan",
                    steps=("Search", "Synthesize"),
                    countdown_seconds=10,
                ),
                conversation_id=self._chat.id,
                message_id=resp_id,
            )
            events.append(ResearchPlanReady(plan=research_state.plan, state=research_state))
            events.append(
                ResearchProgressEvent(
                    status=ResearchStatus.PLANNING, message="Prepared", state=research_state
                )
            )

        events.append(GenerationEnd())
        resp = FakeResponseHandle(
            reply_text,
            id=resp_id,
            message=Message(str(prompt), role="user", id=f"u_{self._counter}", model=model),
            model=model,
            sources=[src],
            artifacts=[inline_art, remote_art],
            research=research_state,
            provider=self._chat.provider,
        )
        self._chat.by_id[resp_id] = resp
        self._chat.history.append(resp)
        return FakeOperation(
            events,
            resp,
            delay=self._chat.provider.stream_delay,
            wait_delay=self._chat.provider.wait_delay,
        )

    async def edit(self, target: str, new_content: str, *, model: Any = None) -> FakeOperation:
        del target
        return await self.create(f"edited:{new_content}", model=model)

    async def retry(self, target: str, *, model: Any = None) -> FakeOperation:
        return await self.create(f"retried:{target}", model=model)


class FakeChat:
    def __init__(
        self,
        chat_id: str,
        title: str,
        *,
        provider: FakeAsyncProvider,
        project: Any = None,
        temporary: bool = False,
    ) -> None:
        self.id = chat_id
        self.remote_id = chat_id
        self.title = title
        self.provider = provider
        self.project = project
        self.temporary = temporary
        self.history: list[Response] = []
        self.by_id: dict[str, Response] = {}
        self.responses = FakeResponsesCollection(self)
        self.download_calls: list[Any] = []
        self.prepare_calls: int = 0
        self.deleted = False

    async def prepare(self) -> None:
        if self.provider.prepare_delay > 0:
            await asyncio.sleep(self.provider.prepare_delay)
        self.prepare_calls += 1

    async def rename(self, title: str) -> FakeChat:
        self.title = title
        return self

    async def delete(self) -> None:
        self.deleted = True

    async def move_to(self, project: Any) -> FakeChat:
        self.project = project
        return self

    async def get(self, item_id: str) -> Response:
        return self.by_id[item_id]

    async def download(self, target: Any) -> bytes:
        self.download_calls.append(target)
        return b"# Remote Report\nGenerated by fake provider.\n"


class FakeChatsCollection:
    def __init__(self, provider: FakeAsyncProvider) -> None:
        self._provider = provider
        self.items: dict[str, FakeChat] = {}
        self._counter = 0

    async def list(self, *, limit: int | None = 50, **options: Any) -> list[FakeChat]:
        del options
        if self._provider.list_delay > 0:
            await asyncio.sleep(self._provider.list_delay)
        return list(self.items.values())[: limit or 50]

    async def create(
        self,
        title: str = "New Chat",
        *,
        project: Any = None,
        temporary: bool = False,
    ) -> FakeChat:
        self._counter += 1
        cid = f"remote_chat_{self._counter}"
        chat = FakeChat(cid, title, provider=self._provider, project=project, temporary=temporary)
        if not temporary:
            self.items[cid] = chat
        return chat

    async def get(
        self,
        item_id: str,
        *,
        include_projects: bool = False,
        metadata_only: bool = False,
    ) -> FakeChat:
        del include_projects, metadata_only
        return self.items[item_id]

    async def get_with_responses(
        self,
        item_id: str,
        *,
        limit: int | None = 50,
        include_projects: bool = False,
    ) -> tuple[FakeChat, list[Response]]:
        del include_projects
        chat = self.items[item_id]
        return chat, list(chat.history if limit is None else chat.history[-limit:] if limit else ())


class FakeModelsCollection:
    def __init__(self, provider_name: str) -> None:
        self._provider_name = provider_name
        self.list_calls = 0
        self.refresh_calls = 0
        self._models = [
            ModelRef(
                provider=provider_name,
                id="gpt-5",
                name="GPT-5",
                efforts=EffortSet.from_refs(
                    (
                        EffortRef(
                            provider=provider_name,
                            model_id="gpt-5",
                            id="medium",
                            name="Medium",
                            rank=1,
                        ),
                        EffortRef(
                            provider=provider_name, model_id="gpt-5", id="high", name="High", rank=2
                        ),
                    )
                ),
            ),
            ModelRef(provider=provider_name, id="gpt-5-mini", name="GPT-5 Mini"),
        ]

    async def list(self) -> list[ModelRef]:
        self.list_calls += 1
        return list(self._models)

    async def refresh(self) -> list[ModelRef]:
        self.refresh_calls += 1
        return list(self._models)

    async def resolve(self, target: Any) -> ModelSelection:
        if isinstance(target, EffortRef):
            base = next(m for m in self._models if m.id == target.model_id)
            return ModelSelection(model=base, effort=target)
        return ModelSelection(model=str(getattr(target, "id", target)), effort=None)


class FakeTranscriptionSession:
    """Offline fake AsyncTranscriptionSession tracking chunks, events, finish, and cancel."""

    def __init__(
        self,
        provider_name: str,
        *,
        result_text: str = "transcribed text",
        partial_text: str = "transcribed",
        options: dict[str, Any] | None = None,
    ) -> None:
        self._provider_name = provider_name
        self._result_text = result_text
        self._partial_text = partial_text
        self.options: dict[str, Any] = dict(options or {})
        self.sent_chunks: list[bytes] = []
        self.entered = False
        self.finished = False
        self.cancelled = False
        self.exited = False
        self._queue: asyncio.Queue[TranscriptionEvent | None] = asyncio.Queue()

    async def __aenter__(self) -> FakeTranscriptionSession:
        self.entered = True
        await self._queue.put(TranscriptionEvent(type="session_started", text=""))
        if self._partial_text:
            await self._queue.put(
                TranscriptionEvent(
                    type="partial", text=self._partial_text, delta=self._partial_text
                )
            )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        del exc_type, exc, tb
        self.exited = True
        await self._queue.put(None)

    async def send(self, chunk: bytes) -> None:
        self.sent_chunks.append(chunk)

    async def finish(self) -> TranscriptionResult:
        self.finished = True
        await self._queue.put(
            TranscriptionEvent(type="final", text=self._result_text, is_final=True)
        )
        await self._queue.put(None)
        return TranscriptionResult(
            text=self._result_text,
            provider=self._provider_name,
            language=self.options.get("language") or "en",
            duration_seconds=0.8,
            events=(TranscriptionEvent(type="final", text=self._result_text, is_final=True),),
            metadata={"chunk_count": len(self.sent_chunks)},
        )

    async def cancel(self) -> None:
        self.cancelled = True
        await self._queue.put(None)

    async def events(self) -> AsyncIterator[TranscriptionEvent]:
        while True:
            ev = await self._queue.get()
            if ev is None:
                break
            yield ev

    def __aiter__(self) -> AsyncIterator[TranscriptionEvent]:
        return self.events()


class FakeAudioCollection:
    """Offline fake AsyncAudioCollection attached to FakeAsyncProvider."""

    def __init__(self, provider: FakeAsyncProvider) -> None:
        self._provider = provider
        self._limits = AudioLimits(
            provider=str(provider.provider_type),
            supported_formats=frozenset(
                {AudioFormat.PCM16, AudioFormat.WAV, AudioFormat.OGG_VORBIS, AudioFormat.WEBM_OPUS}
            ),
            default_sample_rate=16000,
            default_channels=1,
            max_duration_seconds=300.0,
            max_bytes=25 * 1024 * 1024,
            supports_language_hint=(str(provider.provider_type) != "grok"),
            supports_live_stream=True,
            supports_conversation_context=(str(provider.provider_type) in {"chatgpt", "claude"}),
        )
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sessions: list[FakeTranscriptionSession] = []
        self.result_text = "transcribed text"
        self.partial_text = "transcribed"

    @property
    def limits(self) -> AudioLimits:
        return self._limits

    def inspect(
        self,
        audio: Any,
        *,
        format: AudioFormat | str | None = None,
        sample_rate: int | None = None,
        channels: int | None = None,
    ) -> AudioInfo:
        size = len(audio) if isinstance(audio, (bytes, bytearray)) else 3200
        return AudioInfo(
            format=format if isinstance(format, AudioFormat) else AudioFormat.PCM16,
            size_bytes=size,
            sample_rate=sample_rate or 16000,
            channels=channels or 1,
            sample_width=2,
            duration_seconds=round(size / 32000, 3),
        )

    def validate(
        self,
        audio: Any,
        *,
        format: AudioFormat | str | None = None,
        sample_rate: int | None = None,
        channels: int | None = None,
    ) -> AudioInfo:
        return self.inspect(audio, format=format, sample_rate=sample_rate, channels=channels)

    async def transcribe(
        self,
        audio: Any,
        *,
        language: str | None = None,
        format: AudioFormat | str | None = None,
        sample_rate: int | None = None,
        channels: int | None = None,
        timeout: float | None = None,
        **options: Any,
    ) -> TranscriptionResult:
        del audio
        self.calls.append(
            (
                "transcribe",
                {
                    "language": language,
                    "format": format,
                    "sample_rate": sample_rate,
                    "channels": channels,
                    "timeout": timeout,
                    **options,
                },
            )
        )
        return TranscriptionResult(
            text=self.result_text,
            provider=str(self._provider.provider_type),
            language=language or "en",
            duration_seconds=1.0,
            events=(TranscriptionEvent(type="final", text=self.result_text, is_final=True),),
            metadata={},
        )

    def session(
        self,
        *,
        language: str | None = None,
        format: AudioFormat | str = AudioFormat.PCM16,
        sample_rate: int | None = None,
        channels: int = 1,
        timeout: float | None = None,
        **options: Any,
    ) -> FakeTranscriptionSession:
        merged = {
            "language": language,
            "format": format,
            "sample_rate": sample_rate,
            "channels": channels,
            "timeout": timeout,
            **options,
        }
        self.calls.append(("session", merged))
        sess = FakeTranscriptionSession(
            str(self._provider.provider_type),
            result_text=self.result_text,
            partial_text=self.partial_text,
            options=merged,
        )
        self.sessions.append(sess)
        return sess


class FakeAsyncProvider:
    """Drop-in async fake compatible with SiopeBackend's provider_factory hook."""

    def __init__(
        self,
        account: Any,
        *,
        capabilities: tuple[Capability, ...] | None = None,
        stream_delay: float = 0.0,
        wait_delay: float = 0.0,
        prepare_delay: float = 0.0,
        list_delay: float = 0.0,
    ) -> None:
        self.account = account
        self.provider_type = account.provider
        self.capabilities = capabilities or tuple(Capability)
        self.stream_delay = stream_delay
        self.wait_delay = wait_delay
        self.prepare_delay = prepare_delay
        self.list_delay = list_delay
        self.opened = False
        self.closed = False
        self.models = FakeModelsCollection(str(account.provider))
        self.chats = FakeChatsCollection(self)
        self.projects = FakeProjectsCollection()
        self.audio = FakeAudioCollection(self)
        self.session_state = SessionState.AUTHENTICATED

    async def open(self) -> FakeAsyncProvider:
        self.opened = True
        return self

    async def close(self) -> None:
        self.closed = True

    async def session_status(self) -> SessionStatus:
        return SessionStatus(state=self.session_state, saved_snapshot=True)

    async def authenticate(self) -> SessionStatus:
        self.session_state = SessionState.AUTHENTICATED
        return SessionStatus(state=self.session_state, saved_snapshot=True)

    async def forget_session(self) -> SessionStatus:
        self.session_state = SessionState.LOGIN_REQUIRED
        return SessionStatus(state=self.session_state, saved_snapshot=False, reason="forgotten")


@dataclass
class FakeProviderRegistry:
    """Factory tracking created fake provider instances for inspection in tests."""

    created: dict[str, FakeAsyncProvider] = field(default_factory=dict)
    capabilities: tuple[Capability, ...] | None = None
    stream_delay: float = 0.0
    wait_delay: float = 0.0
    prepare_delay: float = 0.0
    list_delay: float = 0.0

    def __call__(self, account: Any) -> Any:
        prov = FakeAsyncProvider(
            account,
            capabilities=self.capabilities,
            stream_delay=self.stream_delay,
            wait_delay=self.wait_delay,
            prepare_delay=self.prepare_delay,
            list_delay=self.list_delay,
        )
        self.created[str(account.id)] = prov
        return prov
