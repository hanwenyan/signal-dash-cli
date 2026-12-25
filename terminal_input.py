"""Bounded raw terminal input; partial packets never run dashboard shortcuts.

Only the calling UI thread reads curses. Packet assembly is incremental and
wheel coalescing uses nonblocking reads. No global/window-lifetime cache.
"""

import curses
import math
import time
from typing import NamedTuple


ESCAPE_SECONDS = .040
SEQUENCE_SECONDS = .100
MAX_SEQUENCE_BYTES = 64
MAX_READ_BYTES = 64
ARROWS = {"A": curses.KEY_UP, "B": curses.KEY_DOWN,
          "C": curses.KEY_RIGHT, "D": curses.KEY_LEFT,
          "Z": getattr(curses, "KEY_BTAB", 353)}


class MouseEvent(NamedTuple):
    x: int
    y: int
    wheel: int = 0
    left_click: bool = False
    shift: bool = False


def parse_sgr_mouse(value: str) -> MouseEvent | None:
    if not value.startswith("<") or value[-1:] not in {"M", "m"}:
        return None
    try:
        button, x, y = (int(part) for part in value[1:-1].split(";"))
    except (TypeError, ValueError):
        return None
    if x < 1 or y < 1:
        return None
    wheel = 0
    if button & 64:
        wheel = -3 if button & 3 == 0 else 3 if button & 3 == 1 else 0
    return MouseEvent(x - 1, y - 1, wheel,
                      value[-1] == "M" and button & 3 == 0 and not button & (32 | 64),
                      bool(button & 4))


class InputReader:
    def __init__(self, window, *, clock=None):
        self.window = window
        self.clock = clock or time.monotonic
        self.clear()

    def clear(self):
        self.sequence, self.discard = "", ""
        self.queued_key = None
        self.started = self.deadline = 0.0

    def _expire(self, now):
        if not self.sequence or now < self.deadline:
            return None
        if self.sequence == "\x1b":
            self.clear()
            return 27
        # A late release terminator must not become the 'm' read shortcut.
        self.discard = ("mouse" if self.sequence.startswith("\x1b[<") else
                        "ss3" if self.sequence.startswith("\x1bO") else "csi")
        self.sequence = ""
        return None

    def _drop(self, key):
        character = chr(key)
        if self.discard in {"mouse", "invalid_mouse"}:
            if character in "Mm":
                self.clear()
            elif character == "q" or self.discard == "mouse" and character not in "0123456789;":
                self.clear()
                return key  # Not a possible mouse suffix; normal input resumes.
        elif self.discard == "ss3" or 0x40 <= key <= 0x7e:
            self.clear()
        return None

    def _accept(self, key, now):
        if key >= 256:
            return key  # Resize/curses events are not packet bytes.
        if key == 27:
            previous_escape = self.sequence == "\x1b"
            self.clear()
            self.sequence, self.started, self.deadline = "\x1b", now, now + ESCAPE_SECONDS
            return 27 if previous_escape else None
        if self.discard:
            return self._drop(key)
        if not self.sequence:
            return key
        character = chr(key)
        if self.sequence == "\x1b":
            if character in "[O":
                self.sequence += character
                self.deadline = self.started + SEQUENCE_SECONDS
            elif now >= self.deadline:
                self.clear()
                self.queued_key = key
                return 27
            else:
                self.clear()  # Ignore an unsupported Alt key, not its next key.
            return None
        if self.sequence == "\x1bO":
            self.clear()
            return ARROWS.get(character)
        if len(self.sequence) >= MAX_SEQUENCE_BYTES:
            self.discard = "mouse" if self.sequence.startswith("\x1b[<") else "csi"
            self.sequence = ""
            return self._drop(key)
        self.sequence += character
        if self.sequence.startswith("\x1b[<"):
            if character in "Mm":
                value = parse_sgr_mouse(self.sequence[2:])
                self.clear()
                return value
            if character not in "0123456789;<":
                self.sequence, self.discard = "", "invalid_mouse"
                return self._drop(key)
            return None
        if 0x40 <= key <= 0x7e:
            value = ARROWS.get(character) if len(self.sequence) == 3 else None
            self.clear()
            return value
        if not 0x20 <= key <= 0x3f:
            self.clear()
        return None

    def read(self, idle_timeout=-1) -> int | MouseEvent:
        """Read one event, retaining partial packets between calls.

        Only the first getch may wait. Subsequent bytes are drained without
        waiting; a later call completes the packet or services its deadline.
        read(0), used for wheel bursts, never introduces a blocking timeout.
        """
        try:
            if self.queued_key is not None:
                key, self.queued_key = self.queued_key, None
                return key
            for index in range(MAX_READ_BYTES):
                now = self.clock()
                delay = idle_timeout if index == 0 else 0
                if self.sequence and delay != 0:
                    # Already queued bytes may have arrived on time while a
                    # cache commit was busy. Drain them before expiring a
                    # prefix; otherwise an arrow's ESC could quit the app.
                    remaining = max(0, math.ceil((self.deadline - now) * 1000))
                    delay = remaining if delay < 0 else min(delay, remaining)
                self.window.timeout(delay)
                key = self.window.getch()
                if key == -1:
                    expired = self._expire(self.clock())
                    return expired if expired is not None else -1
                value = self._accept(key, self.clock())
                if value is not None:
                    return value
            return -1
        finally:
            self.window.timeout(idle_timeout)
