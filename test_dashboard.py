import contextlib
import curses
import io
import os
from pathlib import Path
import pty
import select
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from datetime import datetime, timezone

import dashboard


PANE = dashboard.MediaPane(73, 7, 180, 40, 1040, 800, 52, 16)


class FakeWindow:
    def __init__(self, keys: list[int]) -> None:
        self.keys = keys

    def getch(self) -> int:
        return self.keys.pop(0) if self.keys else -1

    def timeout(self, _: int) -> None:
        pass


def png_header(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)


class TerminalHarness:
    def __init__(self, *arguments: str) -> None:
        self.arguments = arguments
        self.master = -1
        self.process: subprocess.Popen[bytes] | None = None
        self.output = bytearray()

    def __enter__(self) -> "TerminalHarness":
        self.master, slave = pty.openpty()
        import fcntl

        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 180, 800, 3600))
        self.process = subprocess.Popen(
            [sys.executable, str(Path(dashboard.__file__)), *self.arguments],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={**os.environ, "TERM": "xterm-256color"},
            close_fds=True,
        )
        os.close(slave)
        return self

    def read_until(self, marker: bytes, timeout: float = 3) -> None:
        deadline = time.monotonic() + timeout
        while marker not in self.output and time.monotonic() < deadline:
            ready, _, _ = select.select([self.master], [], [], 0.1)
            if ready:
                try:
                    self.output.extend(os.read(self.master, 65536))
                except OSError:
                    break
        if marker not in self.output:
            raise AssertionError(f"terminal output did not contain {marker!r}")

    def write(self, value: bytes) -> None:
        os.write(self.master, value)

    def wait(self, timeout: float = 3) -> int | None:
        assert self.process
        deadline = time.monotonic() + timeout
        while self.process.poll() is None and time.monotonic() < deadline:
            ready, _, _ = select.select([self.master], [], [], 0.1)
            if ready:
                try:
                    self.output.extend(os.read(self.master, 65536))
                except OSError:
                    break
        return self.process.poll()

    def __exit__(self, *_: object) -> None:
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        os.close(self.master)


class MouseInputTests(unittest.TestCase):
    def test_ghostty_sgr_wheel_directions_and_click(self) -> None:
        cases = {
            "<64;10;5M": dashboard.MouseEvent(9, 4, -3),
            "<65;10;5M": dashboard.MouseEvent(9, 4, 3),
            "<0;10;5M": dashboard.MouseEvent(9, 4, 0, True),
            "<4;10;5M": dashboard.MouseEvent(9, 4, 0, True, True),
        }
        for sequence, expected in cases.items():
            with self.subTest(sequence=sequence):
                self.assertEqual(dashboard.parse_sgr_mouse(sequence), expected)

    def test_read_key_decodes_complete_sgr_event(self) -> None:
        keys = [27, *map(ord, "[<65;10;5M")]
        self.assertEqual(dashboard.read_key(FakeWindow(keys)), dashboard.MouseEvent(9, 4, 3))

    def test_wheel_bursts_coalesce_without_losing_next_key(self) -> None:
        window = FakeWindow([27, *map(ord, "[<65;10;5M"), ord("x")])
        self.assertEqual(
            dashboard.coalesce_sgr_wheel(window, dashboard.MouseEvent(9, 4, 3)),
            (6, ord("x")),
        )


class KittyImageTests(unittest.TestCase):
    def image_command(self, width: int, height: int) -> str:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.png"
            path.write_bytes(png_header(width, height))
            return dashboard.kitty_image_command(str(path), PANE)

    def test_landscape_image_constrains_only_width(self) -> None:
        command = self.image_command(1600, 900)
        self.assertIn(",c=52,", command)
        self.assertNotIn(",r=", command)

    def test_portrait_image_constrains_only_height(self) -> None:
        command = self.image_command(900, 1600)
        self.assertIn(",r=16,", command)
        self.assertNotIn(",c=", command)

    def test_inline_image_is_not_retransmitted_on_every_redraw(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.png"
            path.write_bytes(png_header(1600, 900))
            image = dashboard.InlineImage()
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertTrue(image.show(str(path), PANE))
                self.assertTrue(image.show(str(path), PANE))
                image.clear()
        self.assertEqual(output.getvalue().count("\033_Ga=T"), 1)


class DashboardStateTests(unittest.TestCase):
    def test_today_merges_recent_visible_remote_items_and_hide_persists(self) -> None:
        now = datetime(2026, 8, 21, 20, tzinfo=timezone.utc).timestamp()
        sources = [
            {
                "id": "reddit",
                "type": "rss",
                "_items": [
                    {"title": "Reddit", "published": "2026-08-21T18:00:00Z", "_hidden": "0"},
                    {"title": "Hidden", "published": "2026-08-21T19:00:00Z", "_hidden": "1"},
                ],
            },
            {
                "id": "gmail",
                "type": "gmail",
                "_items": [{"title": "Email", "published": "2026-08-21T19:00:00Z", "_hidden": "0"}],
            },
            {"id": "local", "type": "local", "_items": [{"title": "Video"}]},
        ]
        self.assertEqual([item["title"] for item in dashboard.today_items(sources, now)], ["Email", "Reddit"])

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "legacy.sqlite3"
            legacy = sqlite3.connect(cache)
            legacy.execute(
                "CREATE TABLE items (source_id TEXT, item_id TEXT, position INTEGER, data TEXT, "
                "read INTEGER DEFAULT 0, saved INTEGER DEFAULT 0, updated_at REAL, PRIMARY KEY (source_id, item_id))"
            )
            legacy.close()
            connection = dashboard.open_cache(cache)
            dashboard.cache_items(connection, "reddit", [{"title": "Reddit", "url": "https://example.com"}])
            item = dashboard.cached_items(connection, "reddit")[0]
            dashboard.set_item_flag(connection, "today", item, "hidden", True)
            self.assertEqual(dashboard.cached_items(connection, "reddit"), [])


@unittest.skipUnless(os.name == "posix" and hasattr(termios, "TIOCSWINSZ"), "requires a POSIX PTY")
class TerminalIntegrationTests(unittest.TestCase):
    def test_diagnostic_mode_decodes_mouse_and_restores_terminal(self) -> None:
        with TerminalHarness("--diagnose-input") as terminal:
            terminal.read_until(b"\x1b[?1006h")
            terminal.write(b"\x1b[<65;80;10M")
            terminal.read_until(b"wheel=3")
            terminal.write(b"q")
            terminal.read_until(b"\x1b[?1006l")
            self.assertEqual(terminal.wait(), 0)

    def test_item_change_invalidates_terminal_before_repainting_shorter_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "items.json"
            fixture.write_text(
                '[{"title":"STALE_SENTINEL ' + ('long ' * 60) + '","body":"first"},'
                '{"title":"Short title","body":"SECOND_PREVIEW_SENTINEL"}]'
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:") as terminal:
                terminal.read_until(b"STALE_SENTINEL")
                start = len(terminal.output)
                terminal.write(b"\t\x1b[B")
                terminal.read_until(b"SECOND_PREVIEW_SENTINEL")
                self.assertIn(b"\x1b[H\x1b[2J", terminal.output[start:])
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)


if __name__ == "__main__":
    unittest.main()
