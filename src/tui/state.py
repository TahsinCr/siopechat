"""Split-pane tree (max 10), pane state, background StreamManager, and session layout store."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal

import orjson
from flowcoord import AsyncTaskScope
from siopechat_backend import ChatSummary, MessageRecord, StreamUpdate

MAX_PANES = 10
MIN_PANE_WIDTH = 34
MIN_PANE_HEIGHT = 10
SIDEBAR_TARGET_WIDTH = 38
_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class EphemeralCard:
    """Temporary chat-inline info or artifact preview card dismissed on Esc/prompt send."""

    title: str
    body: str
    kind: Literal["help", "list", "preview", "info", "schedule"] = "info"
    language: str | None = None


@dataclass(slots=True)
class PaneState:
    """UI state bound to a single chat pane (max 1 open pane per chat_id)."""

    pane_id: str
    created_seq: int
    account_key: str | None = None
    provider: str = ""
    model: str | None = None
    effort: str | None = None
    active_tool: str | None = None
    project_id: str | None = None
    project_name: str | None = None
    chat_id: str | None = None
    chat_title: str = ""
    temporary: bool = False
    messages: list[MessageRecord] = field(default_factory=list)
    has_older: bool = False
    oldest_ordinal: int | None = None
    pending_attachments: list[Path] = field(default_factory=list)
    selected_turn_index: int | None = None
    pending_action: str | None = None
    pending_action_arg: str = ""
    conversation_generation: int = 0
    editing_ai_msg_id: str | None = None
    editing_turn_index: int | None = None
    collapse_prompts: bool = False
    ephemeral_card: EphemeralCard | None = None
    loading_source: Literal["db", "remote", "branch"] | None = None
    loading_task: asyncio.Task[None] | None = None
    streaming: bool = False
    live_text: str = ""
    live_thinking: str = ""
    pending_live_text: str = ""
    pending_live_thinking: str = ""
    live_tok_s: float = 0.0
    live_duration: float = 0.0
    live_spark: list[float] = field(default_factory=list)
    pending_create_task: asyncio.Task[Any] | None = field(default=None, repr=False)

    @staticmethod
    def _take_stream_slice(buf: str) -> tuple[str, str]:
        """Take an adaptive visual slice from a buffered provider chunk."""
        if not buf:
            return "", ""
        step = max(6, (len(buf) + 4) // 5)
        if step >= len(buf):
            return buf, ""
        # Snap forward slightly to whitespace so words stay intact when streaming prose.
        limit = min(len(buf), step + 4)
        for idx in range(step, limit):
            if buf[idx].isspace():
                step = idx + 1
                break
        return buf[:step], buf[step:]

    def drain_pending_stream(self) -> bool:
        """Advance buffered thinking/answer chunks by one smooth visual step."""
        changed = False
        if self.pending_live_thinking:
            if self.pending_live_text:
                self.live_thinking += self.pending_live_thinking
                self.pending_live_thinking = ""
            else:
                chunk, rest = self._take_stream_slice(self.pending_live_thinking)
                self.live_thinking += chunk
                self.pending_live_thinking = rest
            changed = True
        if self.pending_live_text:
            chunk, rest = self._take_stream_slice(self.pending_live_text)
            self.live_text += chunk
            self.pending_live_text = rest
            changed = True
        return changed

    def flush_pending_stream(self) -> None:
        """Flush all buffered stream chunks into live fields immediately."""
        if self.pending_live_thinking:
            self.live_thinking += self.pending_live_thinking
            self.pending_live_thinking = ""
        if self.pending_live_text:
            self.live_text += self.pending_live_text
            self.pending_live_text = ""

    def clear_live_stream(self) -> None:
        """Reset all live and buffered stream text for this pane."""
        self.live_text = ""
        self.live_thinking = ""
        self.pending_live_text = ""
        self.pending_live_thinking = ""

    def turns(
        self, messages: list[MessageRecord] | None = None
    ) -> list[tuple[MessageRecord | None, list[MessageRecord]]]:
        """Group chronological messages into selectable (User, [Assistant...]) turn pairs."""
        pairs: list[tuple[MessageRecord | None, list[MessageRecord]]] = []
        current_user: MessageRecord | None = None
        current_ai: list[MessageRecord] = []
        for msg in self.messages if messages is None else messages:
            if msg.role == "user":
                if current_user is not None or current_ai:
                    pairs.append((current_user, current_ai))
                current_user = msg
                current_ai = []
            else:
                current_ai.append(msg)
        if current_user is not None or current_ai:
            pairs.append((current_user, current_ai))
        return pairs

    def apply_summary(self, summary: ChatSummary, *, project_name: str | None = None) -> None:
        """Bind pane header/metadata cleanly from backend ChatSummary."""
        self.chat_id = summary.id
        self.chat_title = summary.title
        self.account_key = summary.account_key
        self.provider = summary.account_key.split(":", 1)[0]
        self.project_id = summary.project_id
        self.project_name = project_name
        self.temporary = summary.temporary

    def begin_edit(self, turn_index: int, ai_msg_id: str | None = None) -> None:
        """Enter prompt-edit mode for a specific turn index (and optional assistant message)."""
        self.editing_turn_index = turn_index
        self.editing_ai_msg_id = ai_msg_id

    def cancel_edit(self) -> bool:
        """Exit prompt-edit mode if active; returns True if an active edit was cleared."""
        if self.editing_turn_index is None and self.editing_ai_msg_id is None:
            return False
        self.editing_turn_index = None
        self.editing_ai_msg_id = None
        return True

    def cancel_background_tasks(self) -> None:
        """Cancel any pending background create or load tasks owned by this pane."""
        if self.pending_create_task is not None and not self.pending_create_task.done():
            self.pending_create_task.cancel()
        self.pending_create_task = None
        if self.loading_task is not None and not self.loading_task.done():
            self.loading_task.cancel()
        self.loading_task = None
        self.loading_source = None

    def reset_conversation(
        self,
        *,
        account_key: str | None = None,
        provider: str | None = None,
        model: Any = _UNSET,
        effort: Any = _UNSET,
        project_id: str | None = None,
        project_name: str | None = None,
        temporary: bool = False,
        chat_title: str = "",
    ) -> None:
        """Reset all conversation/turn/edit/stream transient state in one deterministic transition."""
        self.cancel_background_tasks()
        self.conversation_generation += 1
        if account_key is not None:
            self.account_key = account_key
        if provider is not None:
            self.provider = provider
        if model is not _UNSET:
            self.model = model
        if effort is not _UNSET:
            self.effort = effort
        self.chat_id = None
        self.chat_title = chat_title
        self.temporary = temporary
        self.project_id = project_id
        self.project_name = project_name
        self.messages.clear()
        self.clear_live_stream()
        self.streaming = False
        self.live_tok_s = 0.0
        self.live_duration = 0.0
        self.live_spark.clear()
        self.has_older = False
        self.oldest_ordinal = None
        self.selected_turn_index = None
        self.pending_action = None
        self.pending_action_arg = ""
        self.editing_ai_msg_id = None
        self.editing_turn_index = None
        self.ephemeral_card = None


@dataclass(slots=True)
class SplitNode:
    """Recursive N-ary split layout node for arbitrary H/V multi-pane grids."""

    kind: Literal["leaf", "horizontal", "vertical"]
    pane_id: str | None = None
    children: list[SplitNode] = field(default_factory=list)

    def clone(self) -> SplitNode:
        return SplitNode(
            kind=self.kind,
            pane_id=self.pane_id,
            children=[c.clone() for c in self.children],
        )

    def leaves(self) -> list[str]:
        if self.kind == "leaf":
            return [self.pane_id] if self.pane_id else []
        out: list[str] = []
        for child in self.children:
            out.extend(child.leaves())
        return out

    def split_leaf(
        self, target_pane_id: str, direction: Literal["h", "v"], new_pane_id: str
    ) -> bool:
        split_kind: Literal["horizontal", "vertical"] = (
            "horizontal" if direction == "h" else "vertical"
        )
        if self.kind == "leaf":
            if self.pane_id != target_pane_id:
                return False
            self.children = [
                SplitNode(kind="leaf", pane_id=target_pane_id),
                SplitNode(kind="leaf", pane_id=new_pane_id),
            ]
            self.kind = split_kind
            self.pane_id = None
            return True
        for idx, child in enumerate(self.children):
            if child.kind == "leaf" and child.pane_id == target_pane_id:
                if self.kind == split_kind:
                    self.children.insert(idx + 1, SplitNode(kind="leaf", pane_id=new_pane_id))
                else:
                    self.children[idx] = SplitNode(
                        kind=split_kind,
                        children=[child, SplitNode(kind="leaf", pane_id=new_pane_id)],
                    )
                return True
        return any(
            child.split_leaf(target_pane_id, direction, new_pane_id) for child in self.children
        )

    def swap_leaves(self, pane_a: str, pane_b: str) -> None:
        if self.kind == "leaf":
            if self.pane_id == pane_a:
                self.pane_id = pane_b
            elif self.pane_id == pane_b:
                self.pane_id = pane_a
            return
        for child in self.children:
            child.swap_leaves(pane_a, pane_b)

    def remove_leaf(self, target_pane_id: str) -> SplitNode | None:
        if self.kind == "leaf":
            return None if self.pane_id == target_pane_id else self
        kept: list[SplitNode] = []
        for child in self.children:
            rem = child.remove_leaf(target_pane_id)
            if rem is not None:
                if rem.kind == self.kind:
                    kept.extend(rem.children)
                else:
                    kept.append(rem)
        if not kept:
            return None
        if len(kept) == 1:
            return kept[0]
        self.children = kept
        return self

    def compute_rects(
        self,
        x: int,
        y: int,
        w: int,
        h: int,
    ) -> dict[str, tuple[int, int, int, int]]:
        """Calculate `(x, y, width, height)` rectangles for all leaves inside `(w, h)`."""
        if self.kind == "leaf" and self.pane_id:
            return {self.pane_id: (x, y, w, h)}
        n = len(self.children)
        if n == 0:
            return {}
        res: dict[str, tuple[int, int, int, int]] = {}
        if self.kind == "horizontal":
            avail = max(0, w - (n - 1))
            base_w, rem_w = divmod(avail, n)
            cur_x = x
            for idx, child in enumerate(self.children):
                cw = base_w + (1 if idx < rem_w else 0)
                res.update(child.compute_rects(cur_x, y, cw, h))
                cur_x += cw + 1
            return res
        base_h, rem_h = divmod(max(0, h), n)
        cur_y = y
        for idx, child in enumerate(self.children):
            ch = base_h + (1 if idx < rem_h else 0)
            res.update(child.compute_rects(x, cur_y, w, ch))
            cur_y += ch
        return res

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "leaf":
            return {"kind": "leaf", "pane_id": self.pane_id}
        return {
            "kind": self.kind,
            "children": [c.to_dict() for c in self.children],
        }

    @classmethod
    def from_dict(cls, raw: object) -> SplitNode:
        if not isinstance(raw, dict):
            raise ValueError("Invalid layout node")
        kind = raw.get("kind")
        if kind == "leaf":
            pane_id = raw.get("pane_id")
            if not isinstance(pane_id, str) or not pane_id.startswith("pane_"):
                raise ValueError("Invalid pane ID")
            suffix = pane_id.removeprefix("pane_")
            if not suffix.isascii() or not suffix.isdecimal():
                raise ValueError("Invalid pane ID")
            return cls(kind="leaf", pane_id=pane_id)
        children = raw.get("children")
        if kind not in ("horizontal", "vertical") or not isinstance(children, list):
            raise ValueError("Invalid split node")
        if not 2 <= len(children) <= MAX_PANES:
            raise ValueError("Invalid split size")
        return cls(kind=kind, children=[cls.from_dict(child) for child in children])


class WorkspaceManager:
    """Manages split-pane tree, focus navigation, min-size eviction, and single-chat rule."""

    def __init__(self) -> None:
        self._seq = 1
        first_pane = PaneState(pane_id="pane_1", created_seq=1)
        self.panes: dict[str, PaneState] = {"pane_1": first_pane}
        self.root: SplitNode = SplitNode(kind="leaf", pane_id="pane_1")
        self.focused_id: str = "pane_1"

    @property
    def focused(self) -> PaneState:
        if self.focused_id in self.panes:
            return self.panes[self.focused_id]
        first_id = self.root.leaves()[0]
        self.focused_id = first_id
        return self.panes[first_id]

    def pane_ids(self) -> list[str]:
        return self.root.leaves()

    def find_pane_for_chat(self, chat_id: str) -> str | None:
        """Enforce single open pane per chat_id."""
        for pid, state in self.panes.items():
            if state.chat_id == chat_id:
                return pid
        return None

    def can_split(
        self,
        direction: Literal["h", "v"],
        workspace_w: int,
        workspace_h: int,
    ) -> tuple[bool, str]:
        """Validate MAX_PANES and minimum width/height constraints before splitting."""
        if len(self.panes) >= MAX_PANES:
            return False, f"Maximum pane limit ({MAX_PANES}) reached."
        trial = self.root.clone()
        if not trial.split_leaf(self.focused_id, direction, "__trial__"):
            return False, "No focused pane."
        rects = trial.compute_rects(0, 0, workspace_w, workspace_h)
        for _, _, rw, rh in rects.values():
            if direction == "h" and rw < MIN_PANE_WIDTH:
                return False, f"Pane width would drop below minimum ({MIN_PANE_WIDTH})."
            if direction == "v" and rh < MIN_PANE_HEIGHT:
                return False, f"Pane height would drop below minimum ({MIN_PANE_HEIGHT})."
        return True, ""

    def split(
        self,
        direction: Literal["h", "v"],
        workspace_w: int,
        workspace_h: int,
    ) -> tuple[PaneState | None, str]:
        """Split focused pane horizontally or vertically, copying focused account/model hints."""
        ok, err = self.can_split(direction, workspace_w, workspace_h)
        if not ok:
            return None, err
        cur = self.focused
        self._seq += 1
        new_id = f"pane_{self._seq}"
        new_state = PaneState(
            pane_id=new_id,
            created_seq=self._seq,
            account_key=cur.account_key,
            provider=cur.provider,
            model=cur.model,
            effort=cur.effort,
        )
        if not self.root.split_leaf(cur.pane_id, direction, new_id):
            return None, "Failed to split pane."
        self.panes[new_id] = new_state
        self.focused_id = new_id
        return new_state, ""

    def close_pane(self, pane_id: str) -> PaneState | None:
        """Close a pane (preserving at least 1 root pane) and return closed state for eviction."""
        if len(self.panes) <= 1 or pane_id not in self.panes:
            return None
        removed = self.panes.pop(pane_id)
        new_root = self.root.remove_leaf(pane_id)
        if new_root is not None:
            self.root = new_root
        leaves = self.root.leaves()
        if self.focused_id not in self.panes and leaves:
            self.focused_id = leaves[-1]
        return removed

    def enforce_bounds(self, workspace_w: int, workspace_h: int) -> list[PaneState]:
        """Close newest-opened panes down to 1 if resize or sidebar drops any pane below min."""
        closed: list[PaneState] = []
        while len(self.panes) > 1:
            rects = self.root.compute_rects(0, 0, workspace_w, workspace_h)
            cramped = any(
                w < MIN_PANE_WIDTH or h < MIN_PANE_HEIGHT for (_, _, w, h) in rects.values()
            )
            if not cramped:
                break
            newest = max(self.panes.values(), key=lambda p: p.created_seq)
            removed = self.close_pane(newest.pane_id)
            if removed is None:
                break
            closed.append(removed)
        return closed

    def focus_index(self, zero_based: int) -> bool:
        leaves = self.root.leaves()
        if 0 <= zero_based < len(leaves):
            self.focused_id = leaves[zero_based]
            return True
        return False

    def swap_pane_ids(self, pane_a: str, pane_b: str) -> bool:
        if pane_a == pane_b or pane_a not in self.panes or pane_b not in self.panes:
            return False
        self.root.swap_leaves(pane_a, pane_b)
        return True

    def focus_cycle(self, delta: int) -> bool:
        leaves = self.root.leaves()
        if len(leaves) <= 1:
            return False
        cur_idx = leaves.index(self.focused_id) if self.focused_id in leaves else 0
        self.focused_id = leaves[(cur_idx + delta) % len(leaves)]
        return True

    def pane_id_in_direction(
        self,
        source_pane_id: str,
        direction: Literal["left", "right", "up", "down"],
        workspace_w: int,
        workspace_h: int,
    ) -> str | None:
        """Find the nearest neighbor pane geometrically using pane center coordinates."""
        rects = self.root.compute_rects(0, 0, workspace_w, workspace_h)
        cur = rects.get(source_pane_id)
        if cur is None or len(rects) <= 1:
            return None
        cx = cur[0] + cur[2] / 2.0
        cy = cur[1] + cur[3] / 2.0
        best_id: str | None = None
        best_score = float("inf")
        for pid, (x, y, w, h) in rects.items():
            if pid == source_pane_id:
                continue
            tx = x + w / 2.0
            ty = y + h / 2.0
            dx = tx - cx
            dy = ty - cy
            if direction == "left" and dx >= -0.5:
                continue
            if direction == "right" and dx <= 0.5:
                continue
            if direction == "up" and dy >= -0.5:
                continue
            if direction == "down" and dy <= 0.5:
                continue
            primary = abs(dx) if direction in {"left", "right"} else abs(dy)
            secondary = abs(dy) if direction in {"left", "right"} else abs(dx)
            score = primary + secondary * 2.5
            if score < best_score:
                best_score = score
                best_id = pid
        return best_id

    def focus_direction(
        self,
        direction: Literal["left", "right", "up", "down"],
        workspace_w: int,
        workspace_h: int,
    ) -> bool:
        """Navigate 2D grid geometrically using pane center coordinates."""
        best_id = self.pane_id_in_direction(self.focused_id, direction, workspace_w, workspace_h)
        if best_id is not None:
            self.focused_id = best_id
            return True
        return False


class StreamManager:
    """Runs message streams in detached tasks so closed panes finish persisting to SQLite."""

    def __init__(self) -> None:
        self._scope = AsyncTaskScope(max_pending=32)
        self._tasks: dict[str, list[asyncio.Task[None]]] = {}
        self._bound_drafts: dict[str, str] = {}
        self._draft_to_chat: dict[str, str] = {}

    @property
    def is_closed(self) -> bool:
        return self._scope.closed

    def is_streaming(self, chat_id: str | None) -> bool:
        return chat_id is not None and bool(
            self._tasks.get(self._bound_drafts.get(chat_id, chat_id))
        )

    def is_pane_streaming(self, pane: PaneState) -> bool:
        return self.is_streaming(pane.chat_id or pane.pane_id)

    def bind_chat(self, pane_id: str, chat_id: str) -> None:
        """Keep a draft's running and queued requests under one key after it becomes a chat."""
        if pane_id in self._tasks:
            self._bound_drafts[chat_id] = pane_id
            self._draft_to_chat[pane_id] = chat_id

    def resolve_bound_chat(self, pane_id: str) -> str | None:
        """Return the real chat_id bound to an active draft stream key, if any."""
        return self._draft_to_chat.get(pane_id)

    def start_stream(
        self,
        chat_id: str,
        coro_factory: Any,
        *,
        on_update: Any,
        on_done: Any,
        on_error: Any,
        on_start: Callable[[], None] | None = None,
    ) -> None:
        """Launch a background stream consumer task detached from any pane lifecycle."""
        if self._scope.closed:
            return
        chat_id = self._bound_drafts.get(chat_id, chat_id)
        tasks = self._tasks.setdefault(chat_id, [])
        prev_task = tasks[-1] if tasks else None

        def _discard(task: asyncio.Task[None]) -> None:
            if task in tasks:
                tasks.remove(task)
            if not tasks and self._tasks.get(chat_id) is tasks:
                self._tasks.pop(chat_id)
                self._draft_to_chat.pop(chat_id, None)
                for bound_id, pane_id in tuple(self._bound_drafts.items()):
                    if pane_id == chat_id:
                        self._bound_drafts.pop(bound_id)

        async def _runner() -> None:
            started = False
            try:
                if prev_task is not None and not prev_task.done():
                    await asyncio.gather(asyncio.shield(prev_task), return_exceptions=True)
                if on_start is not None:
                    on_start()
                started = True
                async for upd in coro_factory():
                    await on_update(chat_id, upd)
                    if isinstance(upd, StreamUpdate) and upd.kind == "generation_end":
                        await on_done(
                            chat_id,
                            upd,
                            provisional=True,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await on_error(chat_id, exc)
            finally:
                cur_task = asyncio.current_task()
                if cur_task is not None:
                    _discard(cur_task)
                if started and not self._scope.closed:
                    await on_done(chat_id, None, provisional=False)

        handle = self._scope.start(_runner, name=f"stream-{chat_id}")
        task = handle.task
        tasks.append(task)
        task.add_done_callback(_discard)

    async def cancel_stream(
        self, chat_id: str, *, cancel_remote: Callable[[], Awaitable[None]] | None = None
    ) -> None:
        """Cancel the running stream and all waiting requests for this chat."""
        tasks = self._tasks.get(self._bound_drafts.get(chat_id, chat_id))
        if not tasks:
            return
        running, *waiting = list(tasks)
        for task in waiting:
            task.cancel()
        try:
            if cancel_remote is not None:
                await cancel_remote()
        finally:
            running.cancel()
            await asyncio.gather(running, *waiting, return_exceptions=True)

    async def cancel_all(self) -> None:
        """Cancel all active background streams (invoked only on TUI exit)."""
        self._tasks.clear()
        self._bound_drafts.clear()
        self._draft_to_chat.clear()
        with contextlib.suppress(Exception):
            await self._scope.aclose()


class SessionLayoutStore:
    """Persists open pane layout and non-temporary chat IDs across TUI restarts."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def save(self, workspace: WorkspaceManager, *, sidebar_open: bool) -> None:
        """Write current split layout excluding temporary chats."""
        panes_payload: dict[str, dict[str, Any]] = {}
        for pid, state in workspace.panes.items():
            panes_payload[pid] = {
                "created_seq": state.created_seq,
                "account_key": state.account_key,
                "provider": state.provider,
                "model": state.model,
                "effort": state.effort,
                "chat_id": None if state.temporary else state.chat_id,
                "collapse_prompts": state.collapse_prompts,
            }
        data = {
            "version": 1,
            "focused_id": workspace.focused_id,
            "sidebar_open": sidebar_open,
            "root": workspace.root.to_dict(),
            "panes": panes_payload,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        staged = NamedTemporaryFile(dir=self._path.parent, prefix=".layout-", delete=False)
        path = Path(staged.name)
        try:
            with staged:
                staged.write(orjson.dumps(data, option=orjson.OPT_INDENT_2))
            if os.name == "posix":
                os.chmod(path, 0o600)
            path.replace(self._path)
        finally:
            path.unlink(missing_ok=True)

    def load(self) -> dict[str, Any] | None:
        """Load persisted layout snapshot if valid, or return None."""
        try:
            raw = orjson.loads(self._path.read_bytes())
        except (OSError, orjson.JSONDecodeError):
            return None
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return None
        return raw
