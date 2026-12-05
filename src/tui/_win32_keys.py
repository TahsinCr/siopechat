"""Windows console input fix for Textual Kitty/VT sequences (Esc, Ctrl+X, Shift+Enter)."""

from __future__ import annotations

import sys
from codecs import getincrementaldecoder


def _extract_win32_char(ke: object) -> str:
    ch = getattr(getattr(ke, "uChar", None), "UnicodeChar", "") or ""
    vk = int(getattr(ke, "wVirtualKeyCode", 0) or 0)
    ctrl_state = int(getattr(ke, "dwControlKeyState", 0) or 0)
    shift = bool(ctrl_state & 0x0010)
    alt = bool(ctrl_state & 0x0003)
    ctrl = bool(ctrl_state & 0x000C)
    if vk == 0x0D and ch in ("\r", "\n", "\x00", "") and (shift or alt or ctrl):
        return f"\x1b[13;{1 + shift + 2 * alt + 4 * ctrl}u"
    if vk == 0x08 and (alt or ctrl):
        return f"\x1b[127;{1 + shift + 2 * alt + 4 * ctrl}u"
    if ch and ch != "\x00":
        return ch
    if vk == 0x1B:
        return "\x1b"
    # LEFT_CTRL_PRESSED (0x0008) | RIGHT_CTRL_PRESSED (0x0004)
    if ctrl and not alt and 0x41 <= vk <= 0x5A:
        return chr(vk - 0x40)
    return ""


def install_win32_vt_escape_fix() -> None:
    """Prevent Textual's win32 EventMonitor from dropping/splitting ESC, Ctrl+*, and CSI-u keys."""
    if sys.platform != "win32":
        return

    from ctypes import byref, wintypes

    from textual import constants
    from textual._xterm_parser import XTermParser
    from textual.drivers import win32

    if getattr(win32.EventMonitor.run, "__module__", "") == __name__:
        return

    def _patched_run(self: win32.EventMonitor) -> None:
        exit_requested = self.exit_event.is_set
        parser = XTermParser(debug=constants.DEBUG)
        decode = getincrementaldecoder("utf-16-le")(errors="replace").decode
        try:
            read_count = wintypes.DWORD(0)
            hIn = win32.GetStdHandle(win32.STD_INPUT_HANDLE)
            max_events = 1024
            key_event_type = 0x0001
            resize_event_type = 0x0004
            input_records = (win32.INPUT_RECORD * max_events)()
            read_console = win32.KERNEL32.ReadConsoleInputW
            keys: list[str] = []
            append_key = keys.append

            while not exit_requested():
                for event in parser.tick():
                    self.process_event(event)
                if win32.wait_for_handles([hIn], 100) is None:
                    continue

                del keys[:]
                new_size: tuple[int, int] | None = None

                if not read_console(hIn, byref(input_records), max_events, byref(read_count)):
                    raise OSError("ReadConsoleInputW failed")
                for rec in input_records[: read_count.value]:
                    if rec.EventType == key_event_type:
                        ke = rec.Event.KeyEvent
                        if ke.bKeyDown and (ch := _extract_win32_char(ke)):
                            append_key(ch * max(1, ke.wRepeatCount))
                    elif rec.EventType == resize_event_type:
                        sz = rec.Event.WindowBufferSizeEvent.dwSize
                        new_size = (sz.X, sz.Y)

                if keys and (decoded := decode("".join(keys).encode("utf-16-le", "surrogatepass"))):
                    for event in parser.feed(decoded):
                        self.process_event(event)
                if new_size is not None:
                    self.on_size_change(*new_size)
        except Exception as error:
            self.app.log.error("EVENT MONITOR ERROR", error)

    win32.EventMonitor.run = _patched_run  # type: ignore[method-assign]
