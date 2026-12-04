"""Windows console input fix for Textual Kitty/VT sequences (Esc, Ctrl+X, Shift+Enter)."""

from __future__ import annotations

import sys


def _has_incomplete_escape(buf: list[str]) -> bool:
    if not buf:
        return False
    if buf[-1] == "\x1b":
        return True
    text = "".join(buf)
    esc_idx = text.rfind("\x1b")
    if esc_idx < 0:
        return False
    tail = text[esc_idx + 1 :]
    if not tail:
        return True
    if tail[0] == "[":
        # CSI sequence ends with a byte in 0x40..0x7E ('@'..'~')
        return not any(0x40 <= ord(c) <= 0x7E for c in tail[1:])
    return False


def _extract_win32_char(ke: object) -> str:
    ch = getattr(getattr(ke, "uChar", None), "UnicodeChar", "") or ""
    vk = int(getattr(ke, "wVirtualKeyCode", 0) or 0)
    ctrl_state = int(getattr(ke, "dwControlKeyState", 0) or 0)
    # SHIFT_PRESSED (0x0010) + VK_RETURN (0x0D) -> emit Kitty CSI-u Shift+Enter so it never submits
    if vk == 0x0D and ch in ("\r", "\n", "\x00", "") and (ctrl_state & 0x0010):
        return "\x1b[13;2u"
    if ch and ch != "\x00":
        return ch
    if vk == 0x1B:
        return "\x1b"
    # LEFT_CTRL_PRESSED (0x0008) | RIGHT_CTRL_PRESSED (0x0004)
    if (ctrl_state & 0x000C) and 0x41 <= vk <= 0x5A:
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

    def _patched_run(self: win32.EventMonitor) -> None:
        exit_requested = self.exit_event.is_set
        parser = XTermParser(debug=constants.DEBUG)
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

                while True:
                    read_console(hIn, byref(input_records), max_events, byref(read_count))
                    for rec in input_records[: read_count.value]:
                        if rec.EventType == key_event_type:
                            ke = rec.Event.KeyEvent
                            if ke.bKeyDown:
                                ch = _extract_win32_char(ke)
                                if ch:
                                    append_key(ch)
                        elif rec.EventType == resize_event_type:
                            sz = rec.Event.WindowBufferSizeEvent.dwSize
                            new_size = (sz.X, sz.Y)
                    if not _has_incomplete_escape(keys):
                        break
                    if win32.wait_for_handles([hIn], 15) is None:
                        break

                if keys:
                    decoded = "".join(keys).encode("utf-16", "surrogatepass").decode("utf-16")
                    for event in parser.feed(decoded):
                        self.process_event(event)
                if new_size is not None:
                    self.on_size_change(*new_size)
        except Exception as error:
            self.app.log.error("EVENT MONITOR ERROR", error)

    win32.EventMonitor.run = _patched_run  # type: ignore[method-assign]
