"""System-locked and user-customizable keyboard shortcut registry for SiopeChat v2."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# Non-overridable system & navigation/effort bindings
SYSTEM_LOCKED_KEYS: dict[str, str] = {
    "ctrl+c": "system_copy",
    "ctrl+v": "system_paste",
    "ctrl+a": "system_select_all",
    "ctrl+q": "quit",
    "escape": "system_escape",
    "f1": "help",
    "f2": "shortcut",
    **{f"ctrl+{i}": f"effort_index:{i}" for i in range(1, 10)},
    **{f"alt+{i}": f"pane_index:{i}" for i in range(1, 10)},
    "alt+left": "pane_dir:left",
    "alt+right": "pane_dir:right",
    "alt+up": "pane_dir:up",
    "alt+down": "pane_dir:down",
}

LOCKED_KEY_DESCRIPTIONS: dict[str, str] = {
    "ctrl+c": "Copy selection or focused response",
    "ctrl+v": "Paste from clipboard",
    "ctrl+a": "Select all text in composer",
    "ctrl+q": "Quit SiopeChat",
    "escape": "Dismiss picker / card / selection / stop stream",
    "f1": "Open /help reference card",
    "f2": "Open /shortcut reference card",
    "ctrl+1..9": "Select reasoning effort level by rank (lowest to highest)",
    "alt+1..9": "Focus split pane #1..#9",
    "alt+left": "Focus split pane to the left",
    "alt+right": "Focus split pane to the right",
    "alt+up": "Focus split pane above",
    "alt+down": "Focus split pane below",
}

# Default customizable pane & effort cycle bindings
DEFAULT_PANE_SHORTCUTS: dict[str, str] = {
    "pane_next": "alt+quotation_mark",
    "pane_prev": "alt+shift+quotation_mark",
}

DEFAULT_EFFORT_SHORTCUTS: dict[str, str] = {
    "effort_cycle": "ctrl+quotation_mark",
    "effort_cycle_prev": "ctrl+shift+quotation_mark",
}

# Default action bindings (all customizable via /shortcut-edit)
DEFAULT_ACTION_SHORTCUTS: dict[str, str] = {
    "sidebar": "ctrl+b",
    "thinking": "alt+t",
    "select": "ctrl+s",
    "collapse-prompts": "alt+c",
    "split-h": "alt+backslash",
    "split-v": "alt+minus",
    "pane-close": "alt+w",
    "chat-new": "ctrl+t",
    "chat-temp": "ctrl+shift+t",
    "chat-open": "ctrl+o",
    "project-chat-open": "ctrl+shift+o",
    "search": "ctrl+f",
    "model": "ctrl+m",
    "effort": "ctrl+shift+m",
    "project-list": "ctrl+p",
    "account-list": "f3",
}

DEFAULT_ALL_SHORTCUTS: dict[str, str] = {
    **DEFAULT_PANE_SHORTCUTS,
    **DEFAULT_EFFORT_SHORTCUTS,
    **DEFAULT_ACTION_SHORTCUTS,
}

PANE_NAV_ACTIONS: tuple[str, ...] = tuple(DEFAULT_PANE_SHORTCUTS.keys())
EFFORT_NAV_ACTIONS: tuple[str, ...] = tuple(DEFAULT_EFFORT_SHORTCUTS.keys())
EXTRA_BINDABLE_ACTIONS: tuple[str, ...] = PANE_NAV_ACTIONS + EFFORT_NAV_ACTIONS


def is_bindable_action(action: str, command_names: Iterable[str]) -> bool:
    """Return True if `action` is a customizable command or pane/effort navigation action."""
    return (
        action in DEFAULT_PANE_SHORTCUTS
        or action in DEFAULT_EFFORT_SHORTCUTS
        or (action in command_names and action not in {"help", "shortcut"})
    )


def normalize_key(key: str) -> str:
    """Normalize key combo tokens into lowercase canonical Textual key strings."""
    parts = [p.strip().lower() for p in key.strip().split("+") if p.strip()]
    if not parts:
        return ""
    alias = {
        "esc": "escape",
        "return": "enter",
        "control": "ctrl",
        "option": "alt",
        "meta": "alt",
        "\\": "backslash",
        "-": "minus",
        '"': "quotation_mark",
        "quote": "quotation_mark",
        "quotedbl": "quotation_mark",
    }
    norm = [alias.get(p, p) for p in parts]
    modifiers = sorted([p for p in norm if p in {"ctrl", "alt", "shift"}])
    rest = [p for p in norm if p not in {"ctrl", "alt", "shift"}]
    return "+".join(modifiers + rest)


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
    def from_settings_extra(cls, extra: Mapping[str, object] | None) -> ShortcutManager:
        """Build shortcut table merging defaults with persisted user overrides/clears."""
        merged = dict(DEFAULT_ALL_SHORTCUTS)
        raw = (extra or {}).get("shortcuts")
        if isinstance(raw, Mapping):
            for action, key in raw.items():
                if not isinstance(action, str):
                    continue
                if key is None or (isinstance(key, str) and not key.strip()):
                    merged.pop(action, None)
                elif isinstance(key, str):
                    nk = normalize_key(key)
                    if nk and nk not in SYSTEM_LOCKED_KEYS:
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

    def assign(self, action: str, key: str) -> tuple[bool, str]:
        """Assign `key` to `action`, rejecting reserved system shortcuts."""
        nk = normalize_key(key)
        if not nk:
            return False, "Empty key combination."
        if nk in SYSTEM_LOCKED_KEYS:
            return False, f"Key '{nk}' is reserved by system shortcuts."
        prior_action = self._key_to_action.get(nk)
        if prior_action is not None and prior_action != action:
            self.action_to_key.pop(prior_action, None)
        old_key = self.action_to_key.get(action)
        if old_key:
            self._key_to_action.pop(old_key, None)
        self.action_to_key[action] = nk
        self._key_to_action[nk] = action
        return True, nk

    def clear(self, action: str) -> bool:
        """Remove shortcut binding from `action`."""
        old_key = self.action_to_key.pop(action, None)
        if old_key is None:
            return False
        self._key_to_action.pop(old_key, None)
        return True

    def reset_defaults(self) -> None:
        """Restore all default pane-navigation and action shortcuts."""
        self.action_to_key = dict(DEFAULT_ALL_SHORTCUTS)
        self._rebuild_index()
