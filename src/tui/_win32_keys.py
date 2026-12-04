"""Windows console input fix for Textual Kitty/VT sequences (Esc, Ctrl+X)."""

from __future__ import annotations

import sys


def install_win32_vt_escape_fix() -> None:
    """Prevent Textual's win32 EventMonitor from dropping ESC/VT bytes when NumLock/Ctrl is active."""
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
                read_console(hIn, byref(input_records), max_events, byref(read_count))
                del keys[:]
                new_size: tuple[int, int] | None = None
                for rec in input_records[: read_count.value]:
                    if rec.EventType == key_event_type:
                        ke = rec.Event.KeyEvent
                        if ke.bKeyDown:
                            ch = ke.uChar.UnicodeChar
                            # Only skip null/empty key events; keep ESC and VT sequence bytes
                            # even when wVirtualKeyCode == 0 and NumLock/Ctrl sets dwControlKeyState.
                            if not ch or ch == "\x00":
                                continue
                            append_key(ch)
                    elif rec.EventType == resize_event_type:
                        sz = rec.Event.WindowBufferSizeEvent.dwSize
                        new_size = (sz.X, sz.Y)
                if keys:
                    decoded = "".join(keys).encode("utf-16", "surrogatepass").decode("utf-16")
                    for event in parser.feed(decoded):
                        self.process_event(event)
                if new_size is not None:
                    self.on_size_change(*new_size)
        except Exception as error:
            self.app.log.error("EVENT MONITOR ERROR", error)

    win32.EventMonitor.run = _patched_run  # type: ignore[method-assign]
