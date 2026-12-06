"""Per-item progress output for the long-running loops.

On a terminal, one bar line is redrawn in place and only notable results
(errors, retries) are printed above it. Anywhere else (a pipe, a log file, a
schedule) each item gets its own ``[n/total] label... status`` line, so the
output stays readable after the fact.
"""

import shutil
import sys
from typing import TextIO

BAR_WIDTH = 24


class Progress:
    """Report progress through ``total`` items.

    Call :meth:`start` before each item and :meth:`finish` after it, then
    :meth:`close` once the loop is done; used as a context manager, it closes
    even when the loop raises. A disabled instance prints nothing.
    """

    def __init__(
        self,
        total: int,
        *,
        enabled: bool = True,
        stream: TextIO | None = None,
        tty: bool | None = None,
    ) -> None:
        self.total = total
        self.enabled = enabled
        self.stream = stream if stream is not None else sys.stdout
        self.tty = self.stream.isatty() if tty is None else tty
        self.index = 0
        self.label = ""
        self._drawn = False
        self._open = False

    def __enter__(self) -> Progress:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self, label: str) -> None:
        """Begin the next item."""
        self.index += 1
        self.label = label
        self._open = True
        if not self.enabled:
            return
        if self.tty:
            self._draw(self.index - 1)
        else:
            self._write(f"[{self.index}/{self.total}] {label}... ")

    def finish(self, status: str, *, notable: bool = False) -> None:
        """End the current item with ``status``.

        On a terminal, a routine status only advances the bar; a ``notable``
        one is also printed on its own line, above the bar.
        """
        self._open = False
        if not self.enabled:
            return
        if not self.tty:
            self._write(f"{status}\n")
            return
        if notable:
            self._clear()
            self._write(f"{self.label}: {status}\n")
        self._draw(self.index)

    def close(self) -> None:
        """End the bar line so later output starts on a fresh one.

        Off a terminal, an item started but never finished (the loop raised)
        has its line ended here.
        """
        if self.enabled and self.tty and self._drawn:
            self._clear()
            self._drawn = False
        elif self.enabled and not self.tty and self._open:
            self._write("\n")
        self._open = False

    def _draw(self, done: int) -> None:
        filled = BAR_WIDTH * done // self.total if self.total else BAR_WIDTH
        bar = "#" * filled + "-" * (BAR_WIDTH - filled)
        line = f"[{bar}] {done}/{self.total} {self.label}"
        width = shutil.get_terminal_size().columns - 1
        self._write(f"\r\x1b[K{line[:width]}")
        self._drawn = True

    def _clear(self) -> None:
        if self._drawn:
            self._write("\r\x1b[K")

    def _write(self, text: str) -> None:
        self.stream.write(text)
        self.stream.flush()
