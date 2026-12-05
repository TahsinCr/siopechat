"""Xterm keyboard fallback for Textual's default POSIX driver."""

import os

from textual.drivers.linux_driver import LinuxDriver


class PosixDriver(LinuxDriver):
    def start_application_mode(self) -> None:
        super().start_application_mode()
        if os.isatty(self.fileno):
            self.write("\x1b[>4;2m")
            self.flush()

    def stop_application_mode(self) -> None:
        if os.isatty(self.fileno):
            self.write("\x1b[>4;0m")
        super().stop_application_mode()
