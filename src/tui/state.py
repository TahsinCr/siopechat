"""Split-pane tree (max 9), pane state, background StreamManager, and session layout store."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import orjson
from flowcoord import AsyncTaskScope
from siopechat_backend import ChatSummary, MessageRecord, StreamUpdate

MAX_PANES = 9
MIN_PANE_WIDTH = 34
MIN_PANE_HEIGHT = 10
SIDEBAR_TARGET_WIDTH = 38


@dataclass(frozen=True, slots=True)
class EphemeralCard:
    """Temporary chat-inline info or artifact preview card dismissed on Esc/prompt send."""

    title: str
    body: str
    kind: Literal["help", "list", "preview", "info"] = "info"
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
    editing_ai_msg_id: str | None = None
    editing_turn_index: int | None = None
    collapse_prompts: bool = False
    ephemeral_card: EphemeralCard | None = None
    loading_source: Literal["db", "remote", "branch"] | None = None
    loading_task: asyncio.Task[None] | None = None
    streaming: bool = False
    live_text: str = ""
    live_thinking: str = ""
    live_tok_s: float = 0.0
    live_duration: float = 0.0
    live_spark: list[float] = field(default_factory=list)
    pending_create_task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def turns(self) -> list[tuple[MessageRecord | None, list[MessageRecord]]]:
        """Group chronological messages into selectable (User, [Assistant...]) turn pairs."""
        pairs: list[tuple[MessageRecord | None, list[MessageRecord]]] = []
        current_user: MessageRecord | None = None
        current_ai: list[MessageRecord] = []
        for msg in self.messages:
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


@dataclass(slots=True)
class SplitNode:
    """Recursive binary split layout node for arbitrary H/V multi-pane grids."""

    kind: Literal["leaf", "horizontal", "vertical"]
    pane_id: str | None = None
    first: SplitNode | None = None
    second: SplitNode | None = None

    def leaves(self) -> list[str]:
        if self.kind == "leaf":
            return [self.pane_id] if self.pane_id else []
        out: list[str] = []
        if self.first is not None:
            out.extend(self.first.leaves())
        if self.second is not None:
            out.extend(self.second.leaves())
        return out

    def split_leaf(
        self, target_pane_id: str, direction: Literal["h", "v"], new_pane_id: str
    ) -> bool:
        if self.kind == "leaf":
            if self.pane_id != target_pane_id:
                return False
            self.first = SplitNode(kind="leaf", pane_id=target_pane_id)
            self.second = SplitNode(kind="leaf", pane_id=new_pane_id)
            self.kind = "horizontal" if direction == "h" else "vertical"
            self.pane_id = None
            return True
        return (
            self.first is not None and self.first.split_leaf(target_pane_id, direction, new_pane_id)
        ) or (
            self.second is not None
            and self.second.split_leaf(target_pane_id, direction, new_pane_id)
        )

    def remove_leaf(self, target_pane_id: str) -> SplitNode | None:
        if self.kind == "leaf":
            return None if self.pane_id == target_pane_id else self
        new_first = self.first.remove_leaf(target_pane_id) if self.first else None
        new_second = self.second.remove_leaf(target_pane_id) if self.second else None
        if new_first is None:
            return new_second
        if new_second is None:
            return new_first
        self.first = new_first
        self.second = new_second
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
        if self.first is None or self.second is None:
            return {}
        if self.kind == "horizontal":
            left_w = max(0, (w - 1) // 2)
            right_w = max(0, w - 1 - left_w)
            res = self.first.compute_rects(x, y, left_w, h)
            res.update(self.second.compute_rects(x + left_w + 1, y, right_w, h))
            return res
        top_h = max(0, h // 2)
        bot_h = max(0, h - top_h)
        res = self.first.compute_rects(x, y, w, top_h)
        res.update(self.second.compute_rects(x, y + top_h, w, bot_h))
        return res

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "leaf":
            return {"kind": "leaf", "pane_id": self.pane_id}
        return {
            "kind": self.kind,
            "first": self.first.to_dict() if self.first else None,
            "second": self.second.to_dict() if self.second else None,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SplitNode:
        kind = raw.get("kind", "leaf")
        if kind == "leaf":
            return cls(kind="leaf", pane_id=raw.get("pane_id"))
        return cls(
            kind="horizontal" if kind == "horizontal" else "vertical",
            first=cls.from_dict(raw["first"]) if raw.get("first") else None,
            second=cls.from_dict(raw["second"]) if raw.get("second") else None,
        )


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
        rects = self.root.compute_rects(0, 0, workspace_w, workspace_h)
        rect = rects.get(self.focused_id)
        if rect is None:
            return False, "No focused pane."
        _, _, cur_w, cur_h = rect
        if direction == "h":
            new_w = (cur_w - 1) // 2
            if new_w < MIN_PANE_WIDTH:
                return False, f"Pane width would drop below minimum ({MIN_PANE_WIDTH})."
        else:
            new_h = cur_h // 2
            if new_h < MIN_PANE_HEIGHT:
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

    def focus_index(self, one_based: int) -> bool:
        leaves = self.root.leaves()
        idx = one_based - 1
        if 0 <= idx < len(leaves):
            self.focused_id = leaves[idx]
            return True
        return False

    def focus_cycle(self, delta: int) -> bool:
        leaves = self.root.leaves()
        if len(leaves) <= 1:
            return False
        cur_idx = leaves.index(self.focused_id) if self.focused_id in leaves else 0
        self.focused_id = leaves[(cur_idx + delta) % len(leaves)]
        return True

    def focus_direction(
        self,
        direction: Literal["left", "right", "up", "down"],
        workspace_w: int,
        workspace_h: int,
    ) -> bool:
        """Navigate 2D grid geometrically using pane center coordinates."""
        rects = self.root.compute_rects(0, 0, workspace_w, workspace_h)
        cur = rects.get(self.focused_id)
        if cur is None or len(rects) <= 1:
            return False
        cx = cur[0] + cur[2] / 2.0
        cy = cur[1] + cur[3] / 2.0
        best_id: str | None = None
        best_score = float("inf")
        for pid, (x, y, w, h) in rects.items():
            if pid == self.focused_id:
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
        if best_id is not None:
            self.focused_id = best_id
            return True
        return False


class StreamManager:
    """Runs message streams in detached tasks so closed panes finish persisting to SQLite."""

    def __init__(self) -> None:
        self._scope = AsyncTaskScope(max_pending=32)
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._active_chat_ids: set[str] = set()
        self._gen_seq: int = 0
        self._active_gen: dict[str, int] = {}

    @property
    def is_closed(self) -> bool:
        return self._scope.closed

    def is_streaming(self, chat_id: str | None) -> bool:
        return bool(chat_id and chat_id in self._active_chat_ids)

    def start_stream(
        self,
        chat_id: str,
        coro_factory: Any,
        *,
        on_update: Any,
        on_done: Any,
        on_error: Any,
    ) -> None:
        """Launch a background stream consumer task detached from any pane lifecycle."""
        if self._scope.closed:
            return
        self._gen_seq += 1
        gen = self._gen_seq
        self._active_gen[chat_id] = gen
        self._active_chat_ids.add(chat_id)

        async def _runner() -> None:
            try:
                async for upd in coro_factory():
                    await on_update(chat_id, upd)
                    if isinstance(upd, StreamUpdate) and upd.kind == "generation_end":
                        await on_done(chat_id, upd, provisional=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await on_error(chat_id, exc)
            finally:
                cur_task = asyncio.current_task()
                if self._tasks.get(chat_id) is cur_task:
                    self._tasks.pop(chat_id, None)
                if self._active_gen.get(chat_id) == gen:
                    self._active_gen.pop(chat_id, None)
                    self._active_chat_ids.discard(chat_id)
                await on_done(chat_id, None, provisional=False)

        handle = self._scope.start(_runner, name=f"stream-{chat_id}")
        self._tasks[chat_id] = handle.task  # type: ignore[attr-defined]

    async def cancel_all(self) -> None:
        """Cancel all active background streams (invoked only on TUI exit)."""
        self._active_chat_ids.clear()
        self._active_gen.clear()
        self._tasks.clear()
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
        self._path.write_bytes(orjson.dumps(data, option=orjson.OPT_INDENT_2))

    def load(self) -> dict[str, Any] | None:
        """Load persisted layout snapshot if valid, or return None."""
        if not self._path.exists():
            return None
        try:
            raw = orjson.loads(self._path.read_bytes())
        except Exception:
            return None
        if not isinstance(raw, dict) or raw.get("version") != 1:
            return None
        return raw
