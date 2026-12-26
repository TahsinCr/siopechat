"""System-locked and user-customizable keyboard shortcut registry for SiopeChat v2."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache

from .commands.registry import COMMAND_BY_NAME

CHORD_PREFIX: str = "ctrl+x"
CHORD_KEYS = frozenset({CHORD_PREFIX, "super+x"})

# Non-overridable system & navigation bindings
SYSTEM_LOCKED_KEYS: dict[str, str] = {
    "ctrl+c": "system_copy",
    "ctrl+v": "system_paste",
    "ctrl+a": "system_select_all",
    "ctrl+q": "quit",
    "escape": "system_escape",
    "f1": "help",
    "f2": "shortcut",
    **{f"ctrl+x {i}": f"pane_index:{i}" for i in range(10)},
    "ctrl+x s": "pane_swap",
    "alt+left": "pane_dir:left",
    "alt+right": "pane_dir:right",
    "alt+up": "pane_dir:up",
    "alt+down": "pane_dir:down",
    "pageup": "scroll_page_up",
    "pagedown": "scroll_page_down",
}

LOCKED_KEY_DESCRIPTIONS: dict[str, str] = {
    "ctrl+c": "Copy selection or focused response",
    "ctrl+v": "Paste from clipboard",
    "ctrl+a": "Select all text in composer",
    "ctrl+q": "Quit SiopeChat",
    "escape": "Dismiss picker / card / selection / stop stream",
    "f1": "Open /help reference card",
    "f2": "Open /shortcut reference card",
    "ctrl+x 0..9": "Focus split pane #0..#9",
    "ctrl+x s": "Swap focused pane with another pane",
    "ctrl+x": "Combo prefix for secondary shortcuts (ctrl+x <key>)",
    "alt+left/right/up/down": "Focus adjacent split pane",
    "pageup/pagedown": "Scroll focused chat one page up/down",
}

# Default customizable pane & effort cycle bindings (unassigned by default)
DEFAULT_PANE_SHORTCUTS: dict[str, str] = {
    "pane_next": "",
    "pane_prev": "",
}

DEFAULT_EFFORT_SHORTCUTS: dict[str, str] = {
    "effort_cycle": "",
    "effort_cycle_prev": "",
}

# Default action bindings (all customizable via /shortcut-edit; combos use ctrl+x <key>)
DEFAULT_ACTION_SHORTCUTS: dict[str, str] = {
    "sidebar": "ctrl+b",
    "voice": "ctrl+h",
    "collapse-prompts": "ctrl+r",
    "thinking": "ctrl+x r",
    "select": "ctrl+s",
    "chat-new": "ctrl+t",
    "chat-temp": "ctrl+x t",
    "chat-open": "ctrl+o",
    "chat-close": "ctrl+w",
    "search": "ctrl+f",
    "model": "ctrl+n",
    "effort": "ctrl+e",
    "account-list": "f3",
    "panel-split-h": "ctrl+x h",
    "panel-split-v": "ctrl+x v",
    "pane-close": "ctrl+x w",
    "project-chat-open": "ctrl+x o",
    "project-chat-new": "ctrl+p",
    "chat-top": "ctrl+x up",
    "chat-bottom": "ctrl+x down",
    "chat-prev": "ctrl+up",
    "chat-next": "ctrl+down",
}

DEFAULT_ALL_SHORTCUTS: dict[str, str] = {
    **DEFAULT_PANE_SHORTCUTS,
    **DEFAULT_EFFORT_SHORTCUTS,
    **DEFAULT_ACTION_SHORTCUTS,
}

PANE_NAV_ACTIONS: tuple[str, ...] = tuple(DEFAULT_PANE_SHORTCUTS.keys())
EFFORT_NAV_ACTIONS: tuple[str, ...] = tuple(DEFAULT_EFFORT_SHORTCUTS.keys())
EXTRA_BINDABLE_ACTIONS: tuple[str, ...] = PANE_NAV_ACTIONS + EFFORT_NAV_ACTIONS

LEGACY_ACTION_ALIASES: dict[str, str] = {
    "split": "panel-split",
    "split-h": "panel-split-h",
    "split-v": "panel-split-v",
    "downloads": "download-list",
    "copy-chat": "chat-copy",
    "account-sync": "sync",
    "copy-response": "copy",
}


def is_bindable_action(action: str, command_names: Iterable[str]) -> bool:
    """Return True if `action` is a customizable command or pane/effort navigation action."""
    return (
        action in DEFAULT_PANE_SHORTCUTS
        or action in DEFAULT_EFFORT_SHORTCUTS
        or (action in command_names and action not in {"help", "shortcut"})
    )


_KEY_ALIASES: dict[str, str] = {
    "esc": "escape",
    "return": "enter",
    "control": "ctrl",
    "option": "alt",
    "meta": "alt",
    "cmd": "super",
    "command": "super",
    "\\": "backslash",
    "-": "minus",
    '"': "quotation_mark",
    "quote": "quotation_mark",
    "quotedbl": "quotation_mark",
}
_MODIFIER_KEYS = frozenset({"ctrl", "alt", "shift", "super"})


@lru_cache(maxsize=512)
def _normalize_single_key(key: str) -> str:
    parts = [p.strip().lower() for p in key.strip().split("+") if p.strip()]
    if not parts:
        return ""
    norm = [_KEY_ALIASES.get(p, p) for p in parts]
    modifiers = sorted(p for p in norm if p in _MODIFIER_KEYS)
    rest = [p for p in norm if p not in _MODIFIER_KEYS]
    if not rest:
        return ""
    return "+".join(modifiers + rest)


@lru_cache(maxsize=512)
def normalize_key(key: str) -> str:
    """Normalize key combo tokens into lowercase canonical Textual key strings (supports `ctrl+x <key>`)."""
    raw = key.strip()
    if not raw:
        return ""
    tokens = raw.split()
    if len(tokens) == 1:
        return _normalize_single_key(tokens[0])
    if len(tokens) == 2:
        p1 = _normalize_single_key(tokens[0])
        p2 = _normalize_single_key(tokens[1])
        if p1 in CHORD_KEYS and p2 and p2 not in CHORD_KEYS:
            return f"{CHORD_PREFIX} {p2}"
    return ""


def terminal_key(key: str) -> str:
    """Normalize control bytes decoded as the last component of a modified key."""
    modifiers, sep, value = key.rpartition("+")
    if not sep or len(value) != 1:
        return key
    if value == "\r":
        return f"{modifiers}+enter"
    if "ctrl" in modifiers.split("+"):
        if value in {"\x08", "\x7f"}:
            return f"{modifiers}+backspace"
        if "\x01" <= value <= "\x1a":
            return f"{modifiers}+{chr(ord(value) + 96)}"
    if value == "\n":
        return f"{modifiers}+enter"
    return key


def locked_action_for_key(key: str) -> str | None:
    """Return built-in non-overridable action name for `key`, if locked."""
    nk = normalize_key(key)
    return SYSTEM_LOCKED_KEYS.get(nk) if nk else None


@dataclass(slots=True)
class ShortcutManager:
    """Resolves key events and validates user shortcut reassignments with O(1) lookup."""

    action_to_key: dict[str, str]
    _key_to_action: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        self._key_to_action = {
            bound_key: action for action, bound_key in self.action_to_key.items() if bound_key
        }

    @classmethod
    def from_settings_extra(
        cls,
        extra: Mapping[str, object] | None,
        *,
        command_names: Iterable[str] | None = None,
    ) -> ShortcutManager:
        """Build shortcut table merging defaults with persisted user overrides/clears."""
        valid_cmds = COMMAND_BY_NAME if command_names is None else frozenset(command_names)
        merged = dict(DEFAULT_ALL_SHORTCUTS)
        raw = (extra or {}).get("shortcuts")
        if isinstance(raw, Mapping):
            # Migrate renamed legacy actions first when the new action isn't explicitly set.
            normalized_raw: dict[str, object] = {}
            for action, key in raw.items():
                if not isinstance(action, str):
                    continue
                target = LEGACY_ACTION_ALIASES.get(action, action)
                if target != action and target in raw:
                    continue
                if not is_bindable_action(target, valid_cmds):
                    continue
                normalized_raw[target] = key

            for action, key in normalized_raw.items():
                if key is None or (isinstance(key, str) and not key.strip()):
                    merged.pop(action, None)
                elif isinstance(key, str):
                    nk = normalize_key(key)
                    if nk and nk not in SYSTEM_LOCKED_KEYS and nk not in CHORD_KEYS:
                        for other_act, other_key in list(merged.items()):
                            if other_key == nk and other_act != action:
                                merged.pop(other_act, None)
                        merged[action] = nk
        return cls(action_to_key=merged)

    def to_settings_dict(self) -> dict[str, str]:
        """Serialize bindings including explicitly cleared defaults as '' so clears persist."""
        out = dict(self.action_to_key)
        for default_act in DEFAULT_ALL_SHORTCUTS:
            if default_act not in out:
                out[default_act] = ""
        return out

    def key_for(self, action: str) -> str:
        """Return currently bound key string for `action`, or '' if unassigned."""
        return self.action_to_key.get(action, "")

    def action_for_key(self, key: str) -> str | None:
        """Look up custom or pane-nav action bound to `key` (excluding locked system keys)."""
        nk = normalize_key(key)
        if not nk or nk in SYSTEM_LOCKED_KEYS:
            return None
        return self._key_to_action.get(nk)

    def conflict_for(self, action: str, key: str) -> str | None:
        """Return the conflicting action name if `key` is already bound to another action."""
        nk = normalize_key(key)
        if not nk:
            return None
        prior = self._key_to_action.get(nk)
        if prior is not None and prior != action:
            return prior
        return None

    def assign(self, action: str, key: str) -> tuple[bool, str]:
        """Assign `key` to `action`, rejecting reserved system shortcuts, conflicts, and bad chords."""
        raw_tokens = key.strip().split()
        nk = normalize_key(key)
        if not nk:
            if len(raw_tokens) > 1:
                return False, f"Only '{CHORD_PREFIX} <key>' combos are supported."
            return False, "Empty key combination."
        if nk in CHORD_KEYS:
            return False, f"'{CHORD_PREFIX}' is reserved as the combo prefix."
        if nk in SYSTEM_LOCKED_KEYS:
            return False, f"Key '{nk}' is reserved by system shortcuts."
        prior_action = self._key_to_action.get(nk)
        if prior_action is not None and prior_action != action:
            return False, f"Shortcut '{nk}' is already assigned to '{prior_action}'."
        old_key = self.action_to_key.get(action)
        if old_key:
            self._key_to_action.pop(old_key, None)
        self.action_to_key[action] = nk
        self._key_to_action[nk] = action
        return True, nk

    def clear(self, action: str) -> bool:
        """Remove shortcut binding from `action`."""
        old_key = self.action_to_key.pop(action, None)
        if not old_key:
            return False
        self._key_to_action.pop(old_key, None)
        return True

    def reset_defaults(self) -> None:
        """Restore all default pane-navigation and action shortcuts."""
        self.action_to_key = dict(DEFAULT_ALL_SHORTCUTS)
        self._rebuild_index()
