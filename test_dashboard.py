import contextlib
import curses
import gc
import io
import json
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
import threading
import time
import unittest
import weakref
from unittest import mock
from datetime import datetime, timezone

import item_content
import item_cache
import dashboard


PANE = dashboard.MediaPane(73, 7, 180, 40, 1040, 800, 52, 16)
TODAY_FIXTURE_DAY = datetime.now(timezone.utc).date().isoformat()


class FakeWindow:
    def __init__(self, keys: list[int]) -> None:
        self.keys = keys

    def getch(self) -> int:
        return self.keys.pop(0) if self.keys else -1

    def timeout(self, _: int) -> None:
        pass


class GridWindow:
    """Capture actual draw() cells/styles without claiming native terminal rendering."""

    def __init__(self, width: int = 180, height: int = 40) -> None:
        self.width, self.height = width, height
        self.erase()

    def erase(self) -> None:
        self.cells = [[(" ", curses.A_NORMAL) for _ in range(self.width)] for _ in range(self.height)]

    def getmaxyx(self) -> tuple[int, int]:
        return self.height, self.width

    def addnstr(self, row: int, col: int, value: str, size: int, style: int = curses.A_NORMAL) -> None:
        for offset, character in enumerate(value[:size]):
            if 0 <= row < self.height and 0 <= col + offset < self.width:
                self.cells[row][col + offset] = (character, style)

    def hline(self, row: int, col: int, _: int, size: int) -> None:
        self.addnstr(row, col, "─" * size, size)

    def vline(self, row: int, col: int, _: int, size: int) -> None:
        for offset in range(size):
            self.addnstr(row + offset, col, "│", 1)

    def refresh(self) -> None:
        pass

    def instr(self, row: int, col: int, size: int) -> bytes:
        return self.line(row)[col:].encode()[:size]

    def line(self, row: int) -> str:
        return "".join(character for character, _ in self.cells[row])


def png_header(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)


class TerminalHarness:
    def __init__(self, *arguments: str, bootstrap: str | None = None, columns: int = 180, rows: int = 40) -> None:
        self.arguments = arguments
        self.bootstrap = bootstrap
        self.columns, self.rows = columns, rows
        self.master = -1
        self.process: subprocess.Popen[bytes] | None = None
        self.output = bytearray()

    def __enter__(self) -> "TerminalHarness":
        self.master, slave = pty.openpty()
        import fcntl

        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.columns, self.columns * 10, self.rows * 20))
        command = [sys.executable, str(Path(dashboard.__file__)), *self.arguments]
        if self.bootstrap:
            setup = f"import sys; sys.path.insert(0, {str(Path(dashboard.__file__).parent)!r}); "
            command = [sys.executable, "-c", setup + self.bootstrap, *self.arguments]
        self.process = subprocess.Popen(
            command,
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

    def source_navigation(self):
        """Resolve only explicit test inputs, never the user's default config."""
        if '--json' in self.arguments:
            path = Path(self.arguments[self.arguments.index('--json') + 1])
            sources = [{'id': 'json', 'title': path.stem, 'type': 'json'}]
        elif '--config' in self.arguments:
            path = Path(self.arguments[self.arguments.index('--config') + 1]).resolve()
            assert path.is_relative_to(Path(tempfile.gettempdir()).resolve()), 'source navigation requires a disposable test config'
            sources = dashboard.load_sources(path)
        elif '--feed' in self.arguments:
            urls = [self.arguments[index + 1] for index, arg in enumerate(self.arguments) if arg == '--feed']
            sources = [{'id': f'feed-{index + 1}', 'title': 'Fixture feed', 'type': 'rss', 'url': url} for index, url in enumerate(urls)]
        else:
            raise AssertionError('select_source requires an explicit test --json, --config or --feed')
        dashboard.source_groups.assign_groups(sources, dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml')))
        dashboard.add_combined_views(sources)
        return dashboard.source_groups.Sidebar(sources)

    @property
    def view_count(self):
        return len(self.source_navigation().views)

    def select_source(self, identity: str) -> None:
        """At initial Sources focus, select a named source via real SGR clicks.

        The test keeps exercising the real sidebar and source-order path, not a
        test-only UI or a hardcoded count of views. It avoids unrelated interim
        empty views, so oversized active-body reuse assertions stay meaningful.
        """
        sidebar = self.source_navigation()
        selected = sidebar.indices[identity]
        parent = sidebar.parents.get(selected)
        today = sidebar.views['today']
        def y_for(index):
            rows = sidebar.window(today, 36)  # TerminalHarness sets a 40-row PTY.
            return next(position + 3 for position, row in enumerate(rows) if row.index == index)
        if parent is not None:
            self.write(f'\x1b[<0;3;{y_for(parent)}M'.encode())
            sidebar.toggle(parent, today)
        self.write(f'\x1b[<0;9;{y_for(selected)}M'.encode())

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


class BackgroundRefreshTests(unittest.TestCase):
    def test_idle_worker_releases_consumed_results_and_task_arguments(self) -> None:
        class Payload:
            pass

        result_refs: list[weakref.ReferenceType[Payload]] = []
        argument = Payload()
        argument_ref = weakref.ref(argument)

        def produce(_: Payload) -> Payload:
            payload = Payload()
            result_refs.append(weakref.ref(payload))
            return payload

        worker = dashboard.BackgroundWorker()
        try:
            self.assertTrue(worker.submit(("refresh", "payload"), produce, argument))
            del argument
            deadline = time.monotonic() + 1
            results: list[dashboard.WorkResult] = []
            while not results and time.monotonic() < deadline:
                results = worker.poll()
                if not results:
                    time.sleep(0.001)
            self.assertTrue(results)
            self.assertIsNotNone(result_refs[0](), "unconsumed result was released too early")
            results.clear()
            gc.collect()
            self.assertIsNone(result_refs[0](), "idle worker retained its last polled payload")
            self.assertIsNone(argument_ref(), "idle worker retained the last task's arguments")
        finally:
            worker.close()
            for thread in worker.threads:
                thread.join(1)

    def test_pending_limit_replaces_only_obsolete_queued_images(self) -> None:
        entered, release, latest = threading.Barrier(3), threading.Event(), threading.Event()
        started: list[str] = []

        def active(name: str) -> None:
            started.append(name)
            entered.wait(2)
            release.wait(3)

        def queued(name: str) -> None:
            started.append(name)
            latest.set()

        worker = dashboard.BackgroundWorker(concurrency=2, max_pending=3)
        try:
            for name in ("active-one", "active-two"):
                self.assertTrue(worker.submit(("image", name), active, name))
            entered.wait(2)
            self.assertTrue(worker.submit(("image", "obsolete"), queued, "obsolete"))
            self.assertFalse(worker.submit(("image", "prefetch"), queued, "prefetch"))
            for index in range(200):
                name = f"selected-{index}"
                self.assertTrue(worker.submit(("image", name), queued, name, replace_queued=True))
                self.assertLessEqual(len(worker.pending), 3)
                self.assertEqual(worker.requests.qsize(), 1)
            self.assertFalse(worker.submit(("image", "selected-199"), queued, "duplicate", replace_queued=True))
            self.assertEqual(worker.pending, {("image", "active-one"), ("image", "active-two"), ("image", "selected-199")})
            release.set()
            self.assertTrue(latest.wait(1))
            self.assertCountEqual(started, ["active-one", "active-two", "selected-199"])
        finally:
            worker.close()
            release.set()
            for thread in worker.threads:
                thread.join(1)

    def test_pending_limit_never_cancels_active_work_or_discards_completed_results(self) -> None:
        entered, release = threading.Event(), threading.Event()

        def active() -> str:
            entered.set()
            release.wait(3)
            return "completed"

        worker = dashboard.BackgroundWorker(max_pending=1)
        try:
            self.assertTrue(worker.submit(("image", "active"), active))
            self.assertTrue(entered.wait(1))
            self.assertFalse(worker.submit(("image", "new"), lambda: "new", replace_queued=True))
            release.set()
            deadline = time.monotonic() + 1
            while worker.results.empty() and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertFalse(worker.submit(("image", "new"), lambda: "new", replace_queued=True))
            self.assertEqual(worker.poll(), [dashboard.WorkResult(("image", "active"), "completed", "")])
            self.assertTrue(worker.submit(("image", "new"), lambda: "new"))
        finally:
            worker.close()
            release.set()
            for thread in worker.threads:
                thread.join(1)

    def test_pending_limit_must_allow_every_worker(self) -> None:
        for limit in (0, -1, 1, True, 2.5):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "pending limit"):
                dashboard.BackgroundWorker(concurrency=2, max_pending=limit)

    def test_slow_source_does_not_block_a_fast_source(self) -> None:
        entered, release, fast = threading.Event(), threading.Event(), threading.Event()

        def slow() -> None:
            entered.set()
            release.wait(3)

        worker = dashboard.BackgroundWorker(concurrency=3)
        try:
            self.assertTrue(worker.submit(("refresh", "slow"), slow))
            self.assertTrue(entered.wait(1))
            self.assertTrue(worker.submit(("refresh", "fast"), fast.set))
            self.assertTrue(fast.wait(1), "fast source waited behind an unrelated stalled request")
            self.assertFalse(worker.submit(("refresh", "slow"), slow))
        finally:
            worker.close()
            release.set()
            for thread in worker.threads:
                thread.join(1)

    def test_close_discards_queued_work_and_defers_cleanup_until_active_job_finishes(self) -> None:
        entered, release, cleaned, queued = (threading.Event() for _ in range(4))

        def active() -> None:
            entered.set()
            release.wait(3)

        worker = dashboard.BackgroundWorker(on_close=cleaned.set)
        try:
            worker.submit(("image", "active"), active)
            self.assertTrue(entered.wait(1))
            worker.submit(("image", "queued"), queued.set)
            worker.close()
            worker.close()
            self.assertFalse(cleaned.is_set(), "cleanup ran while an image task still used its directory")
            self.assertFalse(worker.submit(("image", "late"), queued.set))
            release.set()
            self.assertTrue(cleaned.wait(1))
            self.assertFalse(queued.is_set())
            self.assertEqual(worker.pending, set())
            self.assertEqual(worker.poll(), [])
        finally:
            worker.close()
            release.set()
            for thread in worker.threads:
                thread.join(1)

    def test_cached_remote_sources_refresh_at_startup_then_on_schedule(self) -> None:
        sources = [
            {"id": "rss", "type": "rss", "refresh_minutes": "5", "_items": [{"title": "cached"}]},
            {"id": "gmail", "type": "gmail"},
            {"id": "local", "type": "local", "_items": [{"title": "cached local"}]},
            {"id": "__today__", "type": "combined"},
        ]
        schedule = dashboard.RefreshSchedule(sources, now=100)
        worker = mock.Mock()
        worker.submit.return_value = True
        self.assertEqual(schedule.submit_due(worker, now=100), 2)
        self.assertNotIn("_items", worker.submit.call_args_list[0].args[2])
        self.assertEqual(schedule.submit_due(worker, now=101), 0)
        schedule.finished("rss", "", now=101)
        self.assertEqual(schedule.submit_due(worker, now=400), 0)
        self.assertEqual(schedule.wait_ms(now=400), 1000)
        self.assertEqual(schedule.submit_due(worker, now=401), 1)
        self.assertEqual(worker.submit.call_args.args[0], ("refresh", "rss"))

    def test_failed_sources_back_off_without_delaying_healthy_sources(self) -> None:
        schedule = dashboard.RefreshSchedule([
            {"id": "failed", "type": "rss"}, {"id": "healthy", "type": "rss", "refresh_minutes": "15"}
        ], now=0)
        worker = mock.Mock()
        worker.submit.return_value = True
        schedule.submit_due(worker, now=0)
        schedule.finished("healthy", "", now=0)
        for failure, expected in enumerate((60, 120, 240, 480, 960, 1920, 3600, 3600)):
            schedule.finished("failed", "timeout", now=0)
            self.assertEqual(schedule.next_due["failed"], expected)
        self.assertEqual(schedule.next_due["healthy"], 900)
        self.assertEqual(schedule.submit_due(worker, now=900), 1)
        self.assertEqual(worker.submit.call_args.args[0], ("refresh", "healthy"))
        self.assertTrue(schedule.request(worker, "failed"), "manual refresh should bypass backoff")
        schedule.finished("failed", "", now=1000)
        self.assertNotIn("failed", schedule.failures)
        self.assertEqual(schedule.next_due["failed"], 1000 + dashboard.DEFAULT_REFRESH_SECONDS)

    def test_refresh_interval_rejects_nonfinite_and_unreasonable_config_values(self) -> None:
        for value in ("0", "-1", "nan", "inf", "1441", "bad"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "refresh_minutes"):
                dashboard.refresh_interval({"id": "test", "refresh_minutes": value})
        self.assertEqual(dashboard.refresh_interval({"id": "test", "refresh_minutes": "1"}), 60)

    def test_refresh_keeps_the_same_item_when_new_posts_arrive(self) -> None:
        previous = {"_source_id": "rss", "_item_id": "beta", "url": "https://example.com/beta"}
        items = [{"_source_id": "rss", "_item_id": "new"}, {"_source_id": "rss", "_item_id": "alpha"}, previous]
        self.assertEqual(dashboard.selected_item_index(items, previous), 2)
        self.assertIsNone(dashboard.selected_item_index(items[:2], previous))

    def test_refresh_keeps_a_story_when_its_dedupe_representative_changes(self) -> None:
        previous = {"_source_id": "reddit", "_item_id": "discussion", "url": "https://example.com/story"}
        other = {"_source_id": "techmeme", "_item_id": "article", "url": "https://example.com/story"}
        group = {**other, "_group_items": [other, previous]}
        self.assertEqual(dashboard.selected_item_index([{"title": "new"}, group], previous), 1)
        self.assertEqual(dashboard.selected_item_index([other], previous), 0)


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

    def test_input_reader_decodes_complete_sgr_event(self) -> None:
        keys = [27, *map(ord, "[<65;10;5M")]
        self.assertEqual(dashboard.InputReader(FakeWindow(keys)).read(0), dashboard.MouseEvent(9, 4, 3))

    def test_wheel_bursts_coalesce_without_losing_next_key(self) -> None:
        window = FakeWindow([27, *map(ord, "[<65;10;5M"), ord("x")])
        self.assertEqual(
            dashboard.coalesce_sgr_wheel(dashboard.InputReader(window), dashboard.MouseEvent(9, 4, 3)),
            (6, ord("x")),
        )

    def test_wheel_burst_stops_when_pointer_moves_to_another_pane(self) -> None:
        window = FakeWindow([27, *map(ord, "[<65;150;5M")])
        self.assertEqual(
            dashboard.coalesce_sgr_wheel(dashboard.InputReader(window), dashboard.MouseEvent(40, 4, 3), width=180),
            (3, dashboard.MouseEvent(149, 4, 3)),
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
    def test_headline_only_feeds_explain_missing_body_without_changing_cached_content(self) -> None:
        for body in ("", " \n\t"):
            item = {"_kind": "feed", "title": "Headline", "body": body, "url": "https://example.com/article"}
            with self.subTest(body=body):
                lines = "\n".join(line for line, _ in dashboard.preview_lines(item, 60))
                self.assertIn("Headline-only feed. Open original", lines)
                self.assertEqual(item["body"], body)

    def test_headline_only_copy_does_not_replace_content_or_media_or_other_reader_types(self) -> None:
        base = {"_kind": "feed", "title": "Headline", "body": "", "url": "https://example.com/article"}
        for updates in (
            {"body": "<p>ACTUAL_ARTICLE_BODY</p>"},
            {"image": "https://example.com/image.jpg"},
            {"video": "https://example.com/video.mp4"},
            {"_kind": "model"}, {"_kind": "filing"}, {"_kind": "gmail"}, {"url": ""},
        ):
            with self.subTest(updates=updates):
                lines = "\n".join(line for line, _ in dashboard.preview_lines({**base, **updates}, 60))
                self.assertNotIn("Headline-only feed", lines)
                if updates.get("body"):
                    self.assertIn("ACTUAL_ARTICLE_BODY", lines)

    def test_fetch_decodes_gzip_with_or_without_content_encoding_header(self) -> None:
        payload = b"<rss><channel><item><title>COMPRESSED_FEED</title></item></channel></rss>"
        for headers in ({"Content-Encoding": "gzip"}, {}):
            with self.subTest(headers=headers):
                response = io.BytesIO(dashboard.gzip.compress(payload))
                response.headers = headers
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch.object(dashboard, "validate_public_http_url"), \
                     mock.patch.object(dashboard.urllib.request, "build_opener", return_value=opener):
                    items = dashboard.load_feed("https://example.com/feed")
                self.assertEqual(items[0]["title"], "COMPRESSED_FEED")
                self.assertEqual(opener.open.call_args.args[0].get_header("Accept-encoding"), "gzip")

    def test_gzip_decompression_keeps_the_response_size_limit(self) -> None:
        response = io.BytesIO(dashboard.gzip.compress(b"x" * 10000))
        response.headers = {"Content-Encoding": "gzip"}
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(dashboard, "validate_public_http_url"), \
             mock.patch.object(dashboard.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "decompressed response exceeds"):
                dashboard.fetch_url("https://example.com/feed", max_bytes=100)

    def test_unnegotiated_content_encoding_fails_without_returning_binary_as_text(self) -> None:
        response = io.BytesIO(b"compressed bytes")
        response.headers = {"Content-Encoding": "br"}
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(dashboard, "validate_public_http_url"), \
             mock.patch.object(dashboard.urllib.request, "build_opener", return_value=opener):
            with self.assertRaisesRegex(ValueError, "unsupported HTTP content encoding: br"):
                dashboard.fetch_url("https://example.com/feed")

    def test_draw_uses_cached_source_rows_without_recomputing_deduplication(self) -> None:
        item = {"title": "Cached row", "body": "Reader content"}
        sources = [{"id": "rss", "title": "Feed", "type": "rss", "_items": [item], "_display_items": [item]}]
        window = mock.Mock()
        window.getmaxyx.return_value = (40, 180)
        with mock.patch.object(dashboard, "deduplicate_items", side_effect=AssertionError("header cache ignored")), \
             mock.patch.object(curses, "ACS_HLINE", 0, create=True), \
             mock.patch.object(curses, "ACS_VLINE", 0, create=True):
            dashboard.draw(window, sources, 0, [item], 0, 0, "Ready", "preview", "post", None)

    def test_rss_full_article_content_takes_precedence_over_short_summary(self) -> None:
        payload = b'''<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>
            <title>Newsletter</title><link>https://example.com/article</link><description>Short teaser</description>
            <content:encoded><![CDATA[<p>FULL_ARTICLE_CONTENT</p><img src="https://example.com/image.jpg">]]></content:encoded>
            </item></channel></rss>'''
        with mock.patch.object(dashboard, "fetch_url", return_value=payload):
            item = dashboard.load_feed("https://example.com/feed")[0]
        self.assertIn("FULL_ARTICLE_CONTENT", item["body"])
        self.assertEqual(item["image"], "https://example.com/image.jpg")

    def test_atom_uses_article_link_instead_of_feed_self_link(self) -> None:
        payload = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Release</title>
            <link rel="self" href="https://example.com/feed/entry.xml"/>
            <link rel="alternate" href="https://example.com/release"/>
            <content type="html">Release notes</content></entry></feed>'''
        with mock.patch.object(dashboard, "fetch_url", return_value=payload):
            item = dashboard.load_feed("https://example.com/feed")[0]
        self.assertEqual(item["url"], "https://example.com/release")

    def test_html_response_is_not_mistaken_for_an_empty_feed(self) -> None:
        with mock.patch.object(dashboard, "fetch_url", return_value=b"<html><body>Sign in</body></html>"):
            with self.assertRaisesRegex(ValueError, "keeping cached content"):
                dashboard.load_feed("https://example.com/feed")

    def test_rss_history_preserves_posts_that_leave_the_publisher_feed(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection, connection:
            old = {"title": "Previous release", "url": "https://example.com/previous"}
            new = {"title": "Latest release", "url": "https://example.com/latest"}
            dashboard.cache_items(connection, "rss", [old], retain_days=30)
            item = dashboard.cached_items(connection, "rss")[0]
            dashboard.set_item_flag(connection, "rss", item, "read", True)
            dashboard.cache_items(connection, "rss", [new], retain_days=30)
            cached = dashboard.cached_items(connection, "rss")
            self.assertEqual([item["title"] for item in cached], ["Latest release", "Previous release"])
            self.assertEqual(cached[1]["_read"], "1")

    def test_explicit_bounded_rss_history_keeps_saved_and_hidden_state(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection, connection:
            dashboard.cache_items(connection, "rss", [{"title": "Saved"}, {"title": "Hidden"}], retain_days=30)
            saved, hidden = dashboard.cached_items(connection, "rss")
            dashboard.set_item_flag(connection, "rss", saved, "saved", True)
            dashboard.set_item_flag(connection, "rss", hidden, "hidden", True)
            connection.execute("UPDATE items SET updated_at=0 WHERE source_id='rss'")
            with mock.patch.object(item_cache, "MAX_RSS_HISTORY_ITEMS", 3):
                for index in range(6):
                    dashboard.cache_items(connection, "rss", [{"title": f"Post {index}"}],
                                          retain_days=30, retain_unread=False)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM items").fetchone(), (5,))
            self.assertEqual(connection.execute("SELECT saved, hidden FROM items WHERE saved=1 OR hidden=1 ORDER BY position").fetchall(), [(1, 0), (0, 1)])

    def test_gmail_and_local_snapshots_do_not_retain_removed_messages(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection, connection:
            dashboard.cache_items(connection, "gmail", [{"title": "No longer in query"}])
            dashboard.cache_items(connection, "gmail", [{"title": "Current message"}])
            self.assertEqual([item["title"] for item in dashboard.cached_items(connection, "gmail")], ["Current message"])

    def test_local_config_overrides_shared_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(dashboard.default_config(root), root / "dashboard.toml")
            (root / "dashboard.local.toml").touch()
            self.assertEqual(dashboard.default_config(root), root / "dashboard.local.toml")

    def test_item_status_icons_keep_read_saved_and_media_states_visible(self) -> None:
        cases = [
            ({}, "●  "),
            ({"_read": "1"}, "·  "),
            ({"_read": "0", "_saved": "1", "image": "image.jpg"}, "●★▣"),
            ({"_read": "1", "_saved": "1", "image": "poster.jpg", "video": "clip.mp4"}, "·★▶"),
        ]
        for item, expected in cases:
            with self.subTest(item=item):
                self.assertEqual(dashboard.item_status_icons(item), expected)

    def test_virtual_view_groups_platform_links_to_the_same_story(self) -> None:
        sources = [
            {
                "type": "rss",
                "_items": [
                    {
                        "source": "r/test",
                        "title": "Reddit discussion",
                        "body": '<a href="https://www.reddit.com/r/test/comments/abc/story/">comments</a>'
                        '<a href="https://example.com/story?a=1&utm_source=reddit">link</a>',
                        "url": "https://www.reddit.com/r/test/comments/abc/story/",
                        "published": "2026-08-23T12:00:00Z",
                        "_reddit_id": "abc",
                        "_read": "0",
                        "_saved": "0",
                    }
                ],
            },
            {
                "type": "rss",
                "_items": [
                    {
                        "source": "Techmeme",
                        "title": "Article headline",
                        "body": '<a href="https://example.com/story?a=1&utm_source=techmeme">headline</a>',
                        "url": "https://www.techmeme.com/260823/p1#a260823p1",
                        "published": "2026-08-23T11:00:00Z",
                        "_read": "1",
                        "_saved": "1",
                    }
                ],
            },
        ]

        items = dashboard.view_items("today", sources, datetime(2026, 8, 23, 13, tzinfo=timezone.utc).timestamp())

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "r/test + Techmeme")
        self.assertEqual(items[0]["url"], sources[0]["_items"][0]["url"])
        self.assertEqual(dashboard.story_url(items[0]), "https://example.com/story?a=1")
        self.assertEqual(items[0]["_reddit_id"], "abc")
        self.assertEqual((items[0]["_read"], items[0]["_saved"], items[0]["_dedupe_count"]), ("0", "1", "2"))

    def test_group_state_changes_update_every_underlying_story(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            connection = dashboard.open_cache(Path(directory) / "dashboard.sqlite3")
            reddit = {
                "source": "Reddit",
                "title": "Discussion",
                "published": TODAY_FIXTURE_DAY,
                "body": '<a href="https://example.com/story?utm_source=reddit">link</a>',
                "url": "https://reddit.com/r/test/comments/abc/story/",
            }
            techmeme = {
                "source": "Techmeme",
                "title": "Headline",
                "published": TODAY_FIXTURE_DAY,
                "body": '<a href="https://example.com/story">headline</a>',
                "url": "https://techmeme.com/260823/p1#a260823p1",
            }
            dashboard.cache_items(connection, "reddit", [reddit])
            dashboard.cache_items(connection, "techmeme", [techmeme])
            sources = [
                {"id": "reddit", "type": "rss", "_items": dashboard.cached_items(connection, "reddit")},
                {"id": "techmeme", "type": "rss", "_items": dashboard.cached_items(connection, "techmeme")},
            ]
            group = dashboard.view_items("today", sources)[0]

            dashboard.set_item_flag(connection, "today", group, "read", True)

            self.assertEqual(connection.execute("SELECT source_id, read FROM items ORDER BY source_id").fetchall(), [
                ("reddit", 1),
                ("techmeme", 1),
            ])
            connection.close()

    def test_malformed_story_urls_remain_separate(self) -> None:
        items = [{"title": "One", "url": "http://example.com:bad/one"}, {"title": "Two", "url": "http://[bad"}]
        self.assertEqual(dashboard.deduplicate_items(items), items)

    def test_mail_urls_are_not_story_deduplicated(self) -> None:
        items = [
            {"title": "First", "url": "https://mail.google.com/mail/u/0/#all/one", "_kind": "gmail"},
            {"title": "Second", "url": "https://mail.google.com/mail/u/0/#all/two", "_kind": "gmail"},
        ]
        self.assertEqual(dashboard.deduplicate_items(items), items)

    def test_virtual_views_derive_from_existing_item_state(self) -> None:
        now = datetime(2026, 8, 21, 20, tzinfo=timezone.utc).timestamp()
        sources = [
            {
                "type": "rss",
                "_items": [
                    {
                        "title": "Reddit",
                        "published": "2026-08-21T18:00:00Z",
                        "image": "story.jpg",
                        "_read": "0",
                        "_saved": "0",
                        "_hidden": "0",
                    },
                    {
                        "title": "Saved",
                        "published": "2026-08-20T10:00:00Z",
                        "video": "clip.mp4",
                        "_read": "1",
                        "_saved": "1",
                        "_hidden": "0",
                    },
                    {"title": "Hidden", "_read": "0", "_saved": "0", "_hidden": "1"},
                ],
            },
            {
                "type": "gmail",
                "_items": [
                    {
                        "title": "Email",
                        "published": "2026-08-21T19:00:00Z",
                        "_read": "0",
                        "_saved": "0",
                        "_hidden": "0",
                    }
                ],
            },
            {
                "type": "local",
                "_items": [
                    {"title": "Local video", "video": "local.mp4", "_read": "0", "_saved": "0", "_hidden": "0"}
                ],
            },
        ]
        titles = lambda view: [item["title"] for item in dashboard.view_items(view, sources, now)]
        self.assertEqual(titles("today"), ["Email", "Reddit"])
        self.assertEqual(titles("unread"), ["Email", "Reddit", "Local video"])
        self.assertEqual(titles("saved"), ["Saved"])
        self.assertEqual(titles("media"), ["Reddit", "Saved", "Local video"])
        self.assertEqual(titles("mail"), ["Email"])

    def test_search_matches_all_terms_across_item_content(self) -> None:
        items = [
            {"title": "Alpha launch", "body": "<p>Robotics update</p>", "source": "Techmeme"},
            {"title": "Alpha launch", "body": "Finance update", "source": "Gmail"},
        ]
        self.assertEqual(dashboard.search_items(items, "alpha robotics"), [items[0]])
        self.assertEqual(dashboard.search_items(items, ""), items)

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
        self.assertEqual([item["title"] for item in dashboard.view_items("today", sources, now)], ["Email", "Reddit"])

        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "legacy.sqlite3"
            legacy = sqlite3.connect(cache)
            legacy.execute(
                "CREATE TABLE items (source_id TEXT, item_id TEXT, position INTEGER, data TEXT, "
                "read INTEGER DEFAULT 0, saved INTEGER DEFAULT 0, updated_at REAL, PRIMARY KEY (source_id, item_id))"
            )
            legacy.close()
            with contextlib.closing(dashboard.open_cache(cache)) as connection, connection:
                dashboard.cache_items(connection, "reddit", [{"title": "Reddit", "url": "https://example.com"}])
                item = dashboard.cached_items(connection, "reddit")[0]
                dashboard.set_item_flag(connection, "today", item, "hidden", True)
                self.assertEqual(dashboard.cached_items(connection, "reddit"), [])

    def test_rss_media_enrichment_detects_gallery_and_video(self) -> None:
        item = {
            "body": '<img src="https://img/one.jpg"><img src="https://img/two.jpg">'
            '<a href="https://v.redd.it/clip">video</a>'
        }
        dashboard.enrich_media(item)
        self.assertEqual(dashboard.item_images(item), ["https://img/one.jpg", "https://img/two.jpg"])
        self.assertEqual(item["video"], "https://v.redd.it/clip")
        item["_media_index"] = "1"
        self.assertEqual(dashboard.media_label(item), "VIDEO · GALLERY 2/2")

    def test_feed_media_ignores_tiny_permalink_icons(self) -> None:
        body = (
            '<img src="https://techmeme.com/story.jpg">'
            '<img width="11" height="12" src="https://techmeme.com/img/pml.png">'
        )
        self.assertEqual(dashboard.html_images(body), ("https://techmeme.com/story.jpg",))

    def test_video_preview_fetches_thumbnail_without_downloading_video(self) -> None:
        command = dashboard.video_thumbnail_command("https://v.redd.it/clip")
        self.assertIn("--skip-download", command)
        self.assertIn("--dump-single-json", command)
        self.assertNotIn("--write-thumbnail", command)
        self.assertIn("--ignore-config", command)
        self.assertNotIn("--convert-thumbnails", command)
        self.assertNotIn("--format", command)
        self.assertNotIn("--max-filesize", command)

    def test_image_prefetch_prioritizes_adjacent_gallery_then_nearby_post(self) -> None:
        items = [
            {"image": "current", "images": '["current", "gallery"]'},
            {"image": "next"},
            {"image": "later"},
            {"image": "outside-window"},
        ]
        self.assertEqual(dashboard.image_prefetch_urls(items, 0, set(), 3), ["current", "gallery", "next"])

    def test_image_prefetch_does_not_repeat_excluded_urls(self) -> None:
        items = [{"image": "first"}, {"image": "second"}]
        self.assertEqual(dashboard.image_prefetch_urls(items, 1, {"first", "second"}, 3), [])

    def test_hidden_items_are_filtered_from_direct_source_searches(self) -> None:
        visible = {"title": "Visible"}
        self.assertEqual(dashboard.search_items([{"title": "Hidden", "_hidden": "1"}, visible], ""), [visible])

    def test_duplicate_source_ids_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            config.write_text(
                '[[sources]]\nid="same"\ntype="local"\n'
                '[[sources]]\nid="same"\ntype="local"\n'
            )
            with self.assertRaisesRegex(ValueError, "duplicate source id: same"):
                dashboard.load_sources(config)

    def test_feed_fetch_rejects_private_network_destinations_and_redirects(self) -> None:
        for url in ("http://127.0.0.1/image.png", "http://[::1]/image.png"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "non-public"):
                dashboard.validate_public_http_url(url)
        with self.assertRaisesRegex(ValueError, "non-public"):
            dashboard.PublicRedirectHandler().redirect_request(None, None, 302, "", {}, "http://10.0.0.1/x")

    def test_video_thumbnail_failure_removes_partial_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            def fail(command, **kwargs):
                return subprocess.CompletedProcess([], 1, stderr="thumbnail failed")
            with mock.patch.object(dashboard.subprocess, "run", side_effect=fail):
                with self.assertRaisesRegex(RuntimeError, "thumbnail failed"):
                    dashboard.materialize_video_thumbnail("https://fixture.invalid/video", Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])


@unittest.skipUnless(os.name == "posix" and hasattr(termios, "TIOCSWINSZ"), "requires a POSIX PTY")
class SignalAndHealthTests(unittest.TestCase):
    def test_filter_terms_are_literal_case_insensitive_and_do_not_scan_bodies(self) -> None:
        source = {"exclude_title_terms": json.dumps(["[meme]", "a.*b"])}
        self.assertIn("[meme]", dashboard.filter_reason(source, {"title": "[MEME] Joke"}))
        self.assertIn("a.*b", dashboard.filter_reason(source, {"title": "A.*B literally"}))
        self.assertEqual(dashboard.filter_reason(source, {"title": "Useful meme analysis", "body": "[meme]"}), "")
        self.assertEqual(dashboard.filter_reason(source, {"title": "a long b"}), "")

    def test_author_and_category_filters_match_exact_normalized_values(self) -> None:
        source = {"exclude_authors": '["spammer"]', "exclude_categories": '["meme"]'}
        self.assertIn("Author", dashboard.filter_reason(source, {"author": "/u/Spammer"}))
        self.assertIn("Author", dashboard.filter_reason(source, {"author": "u/spammer"}))
        self.assertIn("Category", dashboard.filter_reason(source, {"categories": '["MEME"]'}))
        self.assertEqual(dashboard.filter_reason(source, {"author": "spammer-adjacent", "categories": '["Meme analysis"]'}), "")
        self.assertEqual(dashboard.filter_reason(source, {"categories": '{"meme":true}'}), "")

    def test_filter_config_rejects_strings_empty_terms_and_unbounded_rules(self) -> None:
        invalid = ['"meme"', '[""]', '["' + "a" * 129 + '"]', '[' + ','.join('"x"' for _ in range(101)) + ']', '[1]']
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            for value in invalid:
                config.write_text(f'[[sources]]\nid="feed"\ntype="rss"\nurl="https://example.com"\nexclude_title_terms={value}\n')
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "exclude_title_terms"):
                    dashboard.load_sources(config)
            config.write_text('[[sources]]\nid="feed"\ntype="rss"\nurl="https://example.com"\nexclude_authors=["/u/Ada"]\n')
            self.assertEqual(json.loads(dashboard.load_sources(config)[0]['exclude_authors']), ["/u/Ada"])

    def test_filters_preserve_cache_flags_and_saved_posts_bypass_them(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            dashboard.cache_items(connection, "feed", [{"title": title, "published": TODAY_FIXTURE_DAY}
                                                          for title in ("[meme] Joke", "Useful release")])
            source = {"id": "feed", "title": "Feed", "type": "rss", "exclude_title_terms": '["[meme]"]', "_items": dashboard.cached_items(connection, "feed")}
            changes = connection.total_changes
            dashboard.apply_source_filters(source)
            self.assertEqual(source['_filtered_count'], "1")
            self.assertEqual([item['title'] for item in dashboard.view_items("today", [source])], ["Useful release"])
            self.assertEqual(len(dashboard.view_items("today", [source], include_filtered=True)), 2)
            self.assertEqual(connection.total_changes, changes, "filtering mutated the dashboard database")
            self.assertNotIn('_filter_reason', dashboard.cached_items(connection, "feed")[0])
            joke = source['_items'][0]
            dashboard.set_item_flag(connection, "feed", joke, "saved", True)
            dashboard.apply_source_filters(source)
            self.assertEqual(source['_filtered_count'], "0")
            self.assertEqual(len(dashboard.search_items(source['_items'], "")), 2)
            self.assertEqual(dashboard.view_items("saved", [source]), [joke])
            dashboard.set_item_flag(connection, "feed", joke, "hidden", True)
            self.assertEqual(len(dashboard.search_items(source['_items'], "", include_filtered=True)), 1)

    def test_feed_parser_preserves_author_and_categories(self) -> None:
        cases = [
            b'<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item><title>Post</title><dc:creator>Ada</dc:creator><category>Meme</category></item></channel></rss>',
            b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Post</title><author><name>Ada</name></author><category term="opaque-id" label="Meme"/></entry></feed>',
        ]
        for payload in cases:
            with self.subTest(payload=payload), mock.patch.object(dashboard, "fetch_url", return_value=payload):
                item = dashboard.load_feed("https://example.com/feed")[0]
            self.assertEqual(item['author'], "Ada")
            self.assertEqual(json.loads(item['categories']), ["Meme"])

    def test_health_migration_preserves_legacy_success_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.sqlite3"
            with contextlib.closing(sqlite3.connect(path)) as connection, connection:
                connection.execute("CREATE TABLE source_state (source_id TEXT PRIMARY KEY, refreshed_at REAL, error TEXT NOT NULL DEFAULT '')")
                connection.executemany("INSERT INTO source_state VALUES (?, ?, ?)", [("healthy", 100, ""), ("failed", 90, "TIMEOUT")])
            for _ in range(2):
                with contextlib.closing(dashboard.open_cache(path)) as connection:
                    rows = connection.execute("SELECT source_id, refreshed_at, checked_at, error FROM source_state ORDER BY source_id").fetchall()
                    self.assertEqual(rows, [("failed", 90, None, "TIMEOUT"), ("healthy", 100, 100, "")])

    def test_failed_attempt_retains_last_success_newest_post_and_item_count(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            with mock.patch.object(dashboard.time, "time", return_value=1000):
                dashboard.cache_items(connection, "feed", [{"title": "Release", "published": "2026-10-09T00:00:00Z"}])
            with mock.patch.object(dashboard.time, "time", return_value=1060):
                dashboard.record_source_error(connection, "feed", "HTTP 403 <forbidden>")
            source = {"id": "feed", "title": "Feed", "type": "rss"}
            dashboard.load_source_state(connection, source)
            self.assertEqual(float(source['_refreshed_at']), 1000)
            self.assertEqual(float(source['_checked_at']), 1060)
            self.assertEqual(float(source['_newest_at']), dashboard.timestamp_seconds("2026-10-09T00:00:00Z"))
            self.assertEqual(source['_item_count'], "1")
            self.assertEqual(dashboard.source_health_status(source, now=1060), "ERROR")
            self.assertIn("<forbidden>", dashboard.html_to_text(dashboard.source_health_item(source, 1060)['body']))

    def test_quiet_publication_is_distinct_from_overdue_or_failed_fetch(self) -> None:
        source = {"id": "feed", "title": "Quiet blog", "type": "rss", "refresh_minutes": "5", "_refreshed_at": "1000", "_newest_at": "1"}
        self.assertEqual(dashboard.source_health_status(source, now=1100), "OK")
        self.assertEqual(dashboard.source_health_status(source, now=1901), "OVERDUE")
        source['_refreshing'] = "1"
        self.assertEqual(dashboard.source_health_status(source, now=1901), "UPDATING")
        source['_error'] = "timeout"
        self.assertIn("Last error: timeout", dashboard.source_health_item(source, 1901)['body'])
        self.assertEqual(dashboard.source_health_status({"type": "local"}), "LOCAL")
        self.assertEqual(dashboard.source_health_status({"id": "new", "type": "rss"}), "NEVER")

    def test_empty_fetch_does_not_claim_retained_history_came_from_latest_fetch(self) -> None:
        source = {"id": "feed", "title": "Feed", "type": "rss", "_item_count": "0", "_items": [{"published": "2026-10-01T00:00:00Z"}]}
        body = dashboard.source_health_item(source, time.time())['body']
        self.assertIn("not reported by last fetch", body)
        self.assertNotIn("last fetch unknown", body)

    def test_health_rows_have_stable_identity_and_cannot_be_read_saved_or_hidden(self) -> None:
        source = {"id": "feed", "title": "Feed", "type": "rss"}
        row = dashboard.view_items("health", [source], now=1000)[0]
        self.assertEqual(dashboard.reader_tabs(row, "post"), "[SOURCE HEALTH]")
        self.assertEqual(dashboard.item_status_icons(row), "")
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            before = connection.total_changes
            for flag in ("read", "saved", "hidden"):
                dashboard.set_item_flag(connection, "feed", row, flag, True)
            self.assertEqual(dashboard.mark_item_read_on_leave(connection, source, row, 0, 1), 1)
            self.assertEqual(connection.total_changes, before)
        source['_error'] = "timeout"
        self.assertEqual(dashboard.selected_item_index(dashboard.view_items("health", [source], now=1060), row), 0)

    def test_filter_explanation_does_not_move_inline_image_slot(self) -> None:
        plain = {"title": "Portrait", "body": "Body", "image": "image.png"}
        filtered = {**plain, "_filter_reason": "Category matches 'meme'"}
        self.assertEqual(dashboard.preview_image_row(plain, 60), dashboard.preview_image_row(filtered, 60))
        media_row = next(index for index, (line, _) in enumerate(dashboard.preview_lines(filtered, 60)) if line.startswith("IMAGE [Expand e]"))
        explanation = next(index for index, (line, _) in enumerate(dashboard.preview_lines(filtered, 60)) if "Filter match" in line)
        self.assertGreater(explanation - media_row, dashboard.INLINE_IMAGE_ROWS + 1)

    def test_footer_keeps_quit_help_filter_and_health_visible_at_supported_widths(self) -> None:
        item = {"url": "https://example.com", "images": '["one.jpg","two.jpg"]', "video": "video.mp4"}
        for width in (96, 120, 180):
            for focus in ("sources", "items", "preview"):
                with self.subTest(width=width, focus=focus):
                    controls = dashboard.controls_text(width, focus, item)
                    self.assertLessEqual(len(controls), width - 1)
                    for label in ("q Quit", "? Help", "f Filters", "i Health"):
                        self.assertIn(label, controls)

    def test_draw_preserves_filter_count_and_source_warning_when_titles_are_long(self) -> None:
        item = {"title": "Post"}
        source = {"id": "feed", "title": "Long source name " * 15, "type": "rss", "_items": [item], "_display_items": [item], "_filtered_count": "3", "_error": "timeout"}
        for width in (96, 180):
            window = GridWindow(width)
            with mock.patch.object(curses, "ACS_HLINE", 0, create=True), mock.patch.object(curses, "ACS_VLINE", 0, create=True):
                dashboard.draw(window, [source], 0, [item], 0, 0, "Image loading", "items", "post", None)
            self.assertIn("3 FILTERED", window.line(0))
            self.assertIn("1 source warning", window.line(window.height - 2))
            self.assertIn("q Quit", window.line(window.height - 1))


class ReadViewPerformanceTests(unittest.TestCase):
    def test_recent_failure_history_bounds_messages_and_count_without_affecting_other_items(self) -> None:
        errors = dashboard.OrderedDict()
        for index in range(dashboard.MAX_SESSION_ERRORS):
            dashboard.remember_error(errors, str(index), "failure")
        dashboard.remember_error(errors, "0", "x" * 100_000)
        dashboard.remember_error(errors, "latest", "latest failure")
        self.assertEqual(len(errors), dashboard.MAX_SESSION_ERRORS)
        self.assertIn("0", errors)
        self.assertNotIn("1", errors)
        self.assertEqual(len(errors["0"]), dashboard.MAX_ERROR_LENGTH)
        self.assertTrue(errors["0"].endswith("…"))
        self.assertEqual(errors["latest"], "latest failure")
        errors.pop("latest")
        self.assertNotIn("latest", errors, "manual retry could not remove a cached failure")

    def test_leaving_an_already_read_post_does_not_write_sqlite_again(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            dashboard.cache_items(connection, "feed", [{"title": "Read post"}])
            item = dashboard.cached_items(connection, "feed")[0]
            dashboard.set_item_flag(connection, "feed", item, "read", True)
            revision = connection.total_changes
            self.assertEqual(dashboard.mark_item_read_on_leave(connection, {"id": "feed"}, item, 0, 1), 1)
            self.assertEqual(connection.total_changes, revision)

    def test_read_updates_match_full_views_without_reparsing_unchanged_stories(self) -> None:
        for valid_dates in (False, True):
            with self.subTest(valid_dates=valid_dates):
                self.check_read_updates(valid_dates)

    def check_read_updates(self, valid_dates: bool) -> None:
        now = 1_800_000_000
        sources = [
            {"id": "a", "type": "rss", "title": "First", "exclude_title_terms": '["[meme]"]'},
            {"id": "b", "type": "rss", "title": "Second"},
            {"id": "mail", "type": "gmail", "title": "Mail"},
            {"id": "local", "type": "local", "title": "Local"},
        ]
        posts = [
            [{"title": "Newest shared", "url": "https://example.com/shared", "published": str(now - 10), "body": "First unique body"},
             {"title": "Another shared", "url": "https://example.com/shared", "published": str(now - 20)},
             {"title": "[meme] saved", "url": "https://example.com/saved", "published": str(now - 30)},
             {"title": "[meme] filtered", "url": "https://example.com/filtered", "published": str(now - 40)}],
            [{"title": "Older shared", "url": "https://example.com/shared", "published": str(now - 60), "body": "Second unique body"},
             {"title": "Middle media", "url": "https://example.com/media", "published": str(now - 50), "image": "https://example.com/picture.png"}],
            [{"title": "Email", "published": str(now - 70), "_kind": "gmail"}],
            [{"title": "Local item", "published": str(now - 80)}],
        ]
        if valid_dates:
            for items in posts:
                for item in items:
                    item["published"] = datetime.fromtimestamp(int(item["published"]), timezone.utc).isoformat()
        with contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection, mock.patch.object(dashboard.time, "time", return_value=now):
            for source, items in zip(sources, posts):
                dashboard.cache_items(connection, source["id"], items)
                source["_items"] = dashboard.cached_items(connection, source["id"])
            dashboard.set_item_flag(connection, "a", sources[0]["_items"][2], "saved", True)
            for source in sources:
                dashboard.apply_source_filters(source)
                source["_display_items"] = dashboard.deduplicate_items(dashboard.search_items(source["_items"], ""))
            sources.extend([
                {"id": f"__{view}__", "type": "combined", "view": view, "_items": dashboard.view_items(view, sources)}
                for view, _ in dashboard.VIRTUAL_VIEWS
            ])
            display_ids = [id(source["_display_items"]) for source in sources[:4]]
            targets = [*sources[0]["_items"][:2], sources[1]["_items"][0], sources[2]["_items"][0], sources[1]["_items"][1]]
            for target in targets:
                dashboard.set_item_flag(connection, target["_source_id"], target, "read", True)
                with mock.patch.object(dashboard, "view_items", side_effect=AssertionError("full view rebuild")), mock.patch.object(item_content, "story_url", wraps=dashboard.story_url) as urls:
                    dashboard.refresh_read_views(sources)
                    self.assertLessEqual(urls.call_count, 2, "unchanged history was reparsed on a read update")
                self.assertEqual([id(source["_display_items"]) for source in sources[:4]], display_ids)
                for source in sources:
                    if source.get("type") == "combined":
                        self.assertEqual(source["_items"], dashboard.view_items(source["view"], sources))
                    else:
                        self.assertEqual(source["_display_items"], dashboard.deduplicate_items(dashboard.search_items(source["_items"], "")))


class TerminalIntegrationTests(unittest.TestCase):
    def test_compact_layout_opens_the_selected_story_and_goes_back_to_its_list(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture, cache = Path(directory) / "posts.json", Path(directory) / "state.sqlite3"
            fixture.write_text(json.dumps([{"title": f"Compact story {index:02}", "body": f"OWN_COMPACT_{index:02}_END"}
                                           for index in range(25)]))
            with TerminalHarness("--json", str(fixture), "--cache", str(cache), columns=58, rows=20) as terminal:
                terminal.read_until(b"SOURCES")
                self.assertNotIn(b"OWN_COMPACT_00_END", terminal.output)
                terminal.write(b"\x1b[C")
                terminal.read_until(b"Compact story 00")
                terminal.write(b"\x1b[B\x1b[C")
                terminal.read_until(b"OWN_COMPACT_01_END")
                self.assertNotIn(b"OWN_COMPACT_00_END", terminal.output)
                terminal.output.clear()
                terminal.write(b"\x1b[D")
                terminal.read_until(b"Compact story 01")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute("SELECT SUM(read) FROM items").fetchone(), (0,))

    def test_slow_comments_stay_bounded_and_do_not_block_source_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "comments.json"
            fixture.write_text(json.dumps([
                {"title": f"Post {index:03}", "body": f"COMMENT_TARGET_{index:03}", "_reddit_id": f"post{index:03}",
                 "url": f"https://www.reddit.com/r/test/comments/post{index:03}/"} for index in range(30)
            ]))
            bootstrap = (
                "import dashboard, json, threading\n"
                "release, workers, loads = threading.Event(), [], 0\n"
                "stats = {'max_pending': 0}\n"
                "original_init, original_submit, original_items = dashboard.BackgroundWorker.__init__, dashboard.BackgroundWorker.submit, dashboard.source_items\n"
                "def init(self, *args, **kwargs):\n"
                "    original_init(self, *args, **kwargs)\n    workers.append(self)\n"
                "def submit(self, *args, **kwargs):\n"
                "    admitted = original_submit(self, *args, **kwargs)\n"
                "    if args[0][0] == 'comments':\n        stats['max_pending'] = max(stats['max_pending'], len(self.pending))\n"
                "    return admitted\n"
                "def items(source, fetch=None):\n"
                "    global loads\n    loads += 1\n    result = original_items(source, fetch)\n"
                "    if loads > 1:\n        for row in result:\n            row['body'] = 'SOURCE_REFRESH_READY'\n"
                "    return result\n"
                "def comments(post_id):\n    release.wait(10)\n    return []\n"
                "dashboard.BackgroundWorker.__init__, dashboard.BackgroundWorker.submit = init, submit\n"
                "dashboard.source_items, dashboard.load_comments = items, comments\n"
                "dashboard.main()\nrelease.set()\n"
                "for worker in workers:\n    for thread in worker.threads:\n        thread.join(1)\n"
                "print('COMMENT_METRICS=' + json.dumps(stats))\n"
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"COMMENT_TARGET_000")
                terminal.select_source('json')
                terminal.write(b"\t")
                packet = b"j\t\t\x1b[Z\x1b[Z"
                terminal.write(packet * 15)
                terminal.read_until(b"COMMENT_TARGET_015")
                terminal.write(b"r")
                terminal.read_until(b"SOURCE_REFRESH_READY")
                terminal.write(b"q")
                terminal.read_until(b"COMMENT_METRICS=")
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b"COMMENT_METRICS=", 1)[1].splitlines()[0])
                self.assertEqual(stats['max_pending'], dashboard.MAX_COMMENTS_PENDING)

    def test_post_navigation_and_mouse_wheels_do_not_rebuild_all_views_on_auto_read(self) -> None:
        wheel = b"\x1b[<65;45;10M"
        for navigation, selected in ((b"j" * 40 + b"k" * 20, 20), ((wheel * 2 + b"\x1b[C") * 6, 0)):
            with self.subTest(navigation=navigation[:8]), tempfile.TemporaryDirectory() as directory:
                fixture, cache = Path(directory) / "posts.json", Path(directory) / "state.sqlite3"
                fixture.write_text(json.dumps([{"title": f"Story {index:03}", "body": f"NAV_BODY_{index:03}"} for index in range(100)]))
                bootstrap = (
                    "import dashboard, json\n"
                    "stats = {'builds': 0, 'selected': '', 'requested': None, 'loading': False}\n"
                    "original_view, original_draw = dashboard.view_items, dashboard.draw\n"
                    "def view(*args, **kwargs):\n"
                    "    stats['builds'] += 1\n    return original_view(*args, **kwargs)\n"
                    "def draw(*args, **kwargs):\n"
                    "    stats['requested'], stats['loading'] = args[4], kwargs.get('metadata_pending', False)\n"
                    "    stats['selected'] = args[3][args[4]]['title'] if args[3] else ''\n"
                    "    return original_draw(*args, **kwargs)\n"
                    "dashboard.view_items, dashboard.draw = view, draw\n"
                    "dashboard.main()\nprint('NAV_METRICS=' + json.dumps(stats))\n"
                )
                with TerminalHarness("--json", str(fixture), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                    terminal.read_until(b"NAV_BODY_000")
                    terminal.output.clear()
                    terminal.select_source('json')
                    terminal.read_until(b"NAV_BODY_000")  # The selected source, not the earlier Today page, is ready.
                    terminal.write(b"\t" + navigation + b"q")
                    terminal.read_until(b"NAV_METRICS=")
                    self.assertEqual(terminal.wait(), 0)
                    stats = json.loads(terminal.output.split(b"NAV_METRICS=", 1)[1].splitlines()[0])
                    # q can cancel a cold page after all navigation is consumed.
                    # An empty loading frame is not the previous painted item.
                    self.assertEqual(stats['requested'], selected)
                    self.assertEqual(stats['selected'], '' if stats['loading'] else f"Story {selected:03}")
                    self.assertLessEqual(stats['builds'], terminal.view_count * 4)
                with contextlib.closing(sqlite3.connect(cache)) as connection:
                    expected = 41 if selected == 20 else 0
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM items WHERE read=1").fetchone(), (expected,))

    def test_rapid_image_navigation_keeps_preparation_queue_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "images.json"
            fixture.write_text(json.dumps([
                {"title": f"Image {index:03}", "body": f"IMAGE_NAV_{index:03}", "image": f"https://example.com/{index}.png"}
                for index in range(80)
            ]))
            bootstrap = (
                "import dashboard, json, threading\n"
                "release, workers, largest = threading.Event(), [], 0\n"
                "original_init, original_submit = dashboard.BackgroundWorker.__init__, dashboard.BackgroundWorker.submit\n"
                "def init(self, *args, **kwargs):\n"
                "    original_init(self, *args, **kwargs)\n"
                "    if kwargs.get('on_close'):\n        workers.append(self)\n"
                "def submit(self, *args, **kwargs):\n"
                "    global largest\n    value = original_submit(self, *args, **kwargs)\n"
                "    if args[0][0] == 'image':\n        largest = max(largest, len(self.pending))\n"
                "    return value\n"
                "def image(*args):\n    release.wait(5)\n    raise ValueError('controlled unavailable image')\n"
                "dashboard.BackgroundWorker.__init__, dashboard.BackgroundWorker.submit = init, submit\n"
                "dashboard.materialize_image = image\ndashboard.main()\nrelease.set()\n"
                "for worker in workers:\n    for thread in worker.threads:\n        thread.join(1)\n"
                "print(f'IMAGE_PENDING_MAX={largest}')\n"
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"IMAGE_NAV_000")
                terminal.select_source('json')
                terminal.write(b"\t" + b"j" * 59)
                terminal.read_until(b"IMAGE_NAV_059")
                terminal.write(b"q")
                terminal.read_until(b"IMAGE_PENDING_MAX=")
                self.assertEqual(terminal.wait(), 0)
                maximum = int(terminal.output.split(b"IMAGE_PENDING_MAX=", 1)[1].splitlines()[0])
                self.assertEqual(maximum, dashboard.MAX_IMAGES_PREFETCHED)

    def test_auto_read_does_not_defer_the_periodic_full_view_update(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "clock.json"
            fixture.write_text(json.dumps([{"title": f"Clock story {index:03}"} for index in range(30)]))
            bootstrap = (
                "import dashboard, json\n"
                "stats = {'after_jump': 0, 'selected': ''}\n"
                "offset = 0\n"
                "original_clock, original_view, original_draw = dashboard.time.monotonic, dashboard.view_items, dashboard.draw\n"
                "dashboard.time.monotonic = lambda: original_clock() + offset\n"
                "def view(*args, **kwargs):\n"
                "    if offset:\n        stats['after_jump'] += 1\n"
                "    return original_view(*args, **kwargs)\n"
                "def draw(*args, **kwargs):\n"
                "    global offset\n"
                "    if args[3]:\n        stats['selected'] = args[3][args[4]]['title']\n"
                "    if args[7] == 'items' and args[4] == 9:\n        offset = 65\n"
                "    return original_draw(*args, **kwargs)\n"
                "dashboard.view_items, dashboard.draw = view, draw\n"
                "dashboard.main()\nprint('CLOCK_METRICS=' + json.dumps(stats))\n"
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Clock story 000")
                terminal.select_source('json')
                terminal.write(b"\t" + b"j" * 19 + b"q")
                terminal.read_until(b"CLOCK_METRICS=")
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b"CLOCK_METRICS=", 1)[1].splitlines()[0])
                self.assertEqual(stats['selected'], "Clock story 019")
                self.assertEqual(stats['after_jump'], terminal.view_count)

    def test_refresh_removes_failures_for_images_that_left_every_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "failures.json"
            fixture.write_text(json.dumps([
                {"title": f"Old {index}", "image": f"https://example.com/old-{index}.png"} for index in range(3)
            ]))
            bootstrap = (
                "import dashboard, json, sys\n"
                "original_items, original_draw = dashboard.source_items, dashboard.draw\n"
                "loads, stats = 0, {}\n"
                "def items(source, fetch=None):\n"
                "    global loads\n    loads += 1\n"
                "    return original_items(source, fetch) if loads == 1 else [{'title': 'Replacement', 'body': 'REPLACEMENT_READY'}]\n"
                "def fail(*args):\n    raise ValueError('controlled failed image')\n"
                "def draw(*args, **kwargs):\n"
                "    errors = sys._getframe(1).f_locals['self'].image_errors\n"
                "    if args[3] and args[3][0]['title'].startswith('Old') and len(errors) == 3:\n"
                "        stats['before'] = len(errors)\n        args = (*args[:6], 'FAILURE_HISTORY_READY', *args[7:])\n"
                "    elif args[3] and args[3][0]['title'] == 'Replacement':\n        stats['after'] = len(errors)\n"
                "    return original_draw(*args, **kwargs)\n"
                "dashboard.source_items, dashboard.materialize_image, dashboard.draw = items, fail, draw\n"
                "dashboard.main()\nprint('ERROR_HISTORY=' + json.dumps(stats))\n"
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"FAILURE_HISTORY_READY")
                terminal.select_source('json')
                terminal.write(b"\tr")
                terminal.read_until(b"REPLACEMENT_READY")
                terminal.write(b"q")
                terminal.read_until(b"ERROR_HISTORY=")
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b"ERROR_HISTORY=", 1)[1].splitlines()[0])
                self.assertEqual(stats, {'before': 3, 'after': 0})

    def test_scroll_and_pane_navigation_do_not_rebuild_all_feed_views(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            config.write_text('[[sources]]\nid="local"\ntitle="Local"\ntype="local"\nitem_title="SCROLL_READY"\nbody="' + ('word ' * 600) + '"\n')
            bootstrap = (
                "import dashboard\n"
                "builds = 0\n"
                "original = dashboard.view_items\n"
                "def counted(*args, **kwargs):\n"
                "    global builds\n"
                "    builds += 1\n"
                "    return original(*args, **kwargs)\n"
                "dashboard.view_items = counted\n"
                "dashboard.main()\n"
                "print(f'VIEW_BUILDS={builds}')\n"
            )
            with TerminalHarness("--config", str(config), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Local")
                terminal.select_source('local')
                terminal.read_until(b"SCROLL_READY")
                terminal.write(b"\t\t" + b"\x1b[B" * 20 + b"\x1b[A" * 20 + b"q")
                terminal.read_until(b"VIEW_BUILDS=")
                self.assertEqual(terminal.wait(), 0)
                builds = int(terminal.output.split(b"VIEW_BUILDS=", 1)[1].splitlines()[0])
                self.assertLessEqual(builds, terminal.view_count * 3, "scroll gestures rebuilt the feed queues despite unchanged data")

    def test_filter_toggle_is_reversible_preserves_selection_and_does_not_mark_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "cache.sqlite3"
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.com"\nexclude_title_terms=["[meme]"]\n')
            posts = [{"title": title, "published": TODAY_FIXTURE_DAY}
                     for title in ("[meme] FILTERED_JOKE", "USEFUL_RELEASE")]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, "feed", posts)
            bootstrap = "import dashboard, time\ndashboard.source_items = lambda source, fetch=None: (time.sleep(10) or [])\ndashboard.main()\n"
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"USEFUL_RELEASE")
                terminal.select_source('feed')
                terminal.write(b"\t")
                self.assertNotIn(b"FILTERED_JOKE", terminal.output)
                terminal.write(b"f")
                terminal.read_until(b"FILTERED_JOKE")
                terminal.write(b"fsq")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                rows = connection.execute("SELECT data, read, saved, hidden FROM items ORDER BY position").fetchall()
                self.assertEqual([row[1:] for row in rows], [(0, 0, 0), (0, 1, 0)])
                self.assertIn("USEFUL_RELEASE", rows[1][0])

    def test_health_return_preserves_story_selection_after_new_posts_arrive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "cache.sqlite3"
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.com"\n')
            old = [{"title": "Alpha", "published": TODAY_FIXTURE_DAY},
                   {"title": "Beta", "body": "KEEP_BETA_SELECTED", "published": TODAY_FIXTURE_DAY}]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, "feed", old)
            bootstrap = (
                "import dashboard, time\n"
                "def fetch(source, fetch=None):\n    time.sleep(0.6)\n"
                f"    return {([{'title': 'New', 'published': TODAY_FIXTURE_DAY}, *old])!r}\n"
                "dashboard.source_items = fetch\ndashboard.main()\n"
            )
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Alpha")
                terminal.select_source('feed')
                terminal.write(b"\t\x1b[B")
                terminal.read_until(b"KEEP_BETA_SELECTED")
                terminal.write(b"i")
                terminal.read_until(b"SOURCE HEALTH")
                terminal.read_until(b"Refreshed Feed")
                terminal.write(b"isq")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                saved = connection.execute("SELECT data FROM items WHERE saved=1").fetchall()
                self.assertEqual(len(saved), 1)
                self.assertIn('"title": "Beta"', saved[0][0])

    def test_health_refresh_targets_only_selected_source_and_flags_are_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "cache.sqlite3"
            config.write_text('[[sources]]\nid="first"\ntitle="First"\ntype="rss"\nurl="https://example.com/first"\n\n[[sources]]\nid="second"\ntitle="Second"\ntype="rss"\nurl="https://example.com/second"\n')
            bootstrap = (
                "import dashboard, json, time\ncalls = {}\n"
                "def fetch(source, fetch=None):\n    calls[source['id']] = calls.get(source['id'], 0) + 1\n"
                f"    time.sleep(0.05)\n    return [{{'title': source['title'] + '_POST', 'published': {TODAY_FIXTURE_DAY!r}}}]\n"
                "dashboard.source_items = fetch\ndashboard.main()\nprint('REFRESH_COUNTS=' + json.dumps(calls))\n"
            )
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Second_POST")
                terminal.read_until(b"First_POST")
                # Progressive arrivals preserve the first displayed story;
                # choose the physical source explicitly, not worker finish order.
                terminal.select_source('first')
                terminal.write(b"i")
                terminal.read_until(b"SOURCE HEALTH")
                terminal.output.clear()
                terminal.write(b"msxr")
                # ncurses can reuse the in-flight "Refresh" prefix. The
                # completed suffix plus request/state oracles verifies success.
                terminal.read_until(b"First: 1 items.")
                terminal.write(b"q")
                terminal.read_until(b"REFRESH_COUNTS=")
                self.assertEqual(terminal.wait(), 0)
                counts = json.loads(terminal.output.split(b"REFRESH_COUNTS=", 1)[1].splitlines()[0])
                self.assertEqual(counts, {"first": 2, "second": 1})
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute("SELECT SUM(read), SUM(saved), SUM(hidden) FROM items").fetchone(), (0, 0, 0))

    def test_health_shortcut_opens_details_for_the_current_physical_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "cache.sqlite3"
            config.write_text('[[sources]]\nid="first"\ntitle="First"\ntype="rss"\nurl="https://example.com/first"\n\n[[sources]]\nid="second"\ntitle="Second"\ntype="rss"\nurl="https://example.com/second"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                for identity in ("first", "second"):
                    dashboard.cache_items(connection, identity, [{"title": identity + "_cached", "published": TODAY_FIXTURE_DAY}])
            bootstrap = (
                "import dashboard, time\noriginal = dashboard.draw\nfocused = []\n"
                "def capture(*args, **kwargs):\n    items, selected = args[3], args[4]\n"
                "    if items and items[selected].get('_kind') == 'health':\n"
                "        focused.append(items[selected]['_health_source_id'])\n"
                "    return original(*args, **kwargs)\n"
                "dashboard.draw = capture\n"
                "dashboard.source_items = lambda source, fetch=None: (time.sleep(10) or [])\n"
                "dashboard.main()\nprint('FOCUSED_SOURCE=' + focused[-1])\n"
            )
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"first_cached")
                terminal.select_source('second')
                terminal.write(b"iq")
                terminal.read_until(b"FOCUSED_SOURCE=")
                self.assertEqual(terminal.wait(), 0)
                self.assertIn(b"FOCUSED_SOURCE=second", terminal.output)

    def test_idle_dashboard_refreshes_cached_sources_and_preserves_selection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "dashboard.sqlite3"
            config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://example.com/feed"\n')
            old = [
                {"title": "Alpha", "url": "https://example.com/alpha", "published": TODAY_FIXTURE_DAY},
                {"title": "Beta", "url": "https://example.com/beta", "body": "KEEP_READING_BETA", "published": TODAY_FIXTURE_DAY},
            ]
            with contextlib.closing(dashboard.open_cache(cache)) as connection, connection:
                dashboard.cache_items(connection, "feed", old)
            new = [{"title": "NEW_POST_INSERTED", "url": "https://example.com/new", "published": TODAY_FIXTURE_DAY}, *old]
            bootstrap = (
                "import dashboard, time\n"
                "def fetch(source, fetch=None):\n"
                "    time.sleep(0.6)\n"
                f"    return {new!r}\n"
                "dashboard.source_items = fetch\n"
                "dashboard.main()\n"
            )
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Alpha")
                terminal.select_source('feed')
                terminal.write(b"\t\x1b[B")
                terminal.read_until(b"KEEP_READING_BETA")
                terminal.read_until(b"NEW_POST_INSERTED")
                terminal.write(b"sq")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                saved = connection.execute("SELECT data FROM items WHERE saved=1").fetchall()
                self.assertEqual(len(saved), 1)
                self.assertIn('"title": "Beta"', saved[0][0])

    def test_periodic_refresh_happens_without_keyboard_input(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            config.write_text('[[sources]]\nid="feed"\ntype="rss"\nurl="https://example.com/feed"\n')
            bootstrap = (
                "import source_health, dashboard\n"
                "revision = 0\n"
                "def fetch(source, fetch=None):\n"
                "    global revision\n"
                "    revision += 1\n"
                f"    return [{{'title': f'TIMER_REVISION_{{revision}}', 'url': 'https://example.com/post', 'published': {TODAY_FIXTURE_DAY!r}}}]\n"
                "dashboard.source_items = fetch\n"
                "source_health.DEFAULT_REFRESH_SECONDS = 0.15\n"
                "dashboard.main()\n"
            )
            with TerminalHarness("--config", str(config), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"TIMER_REVISION_1")
                terminal.read_until(b"TIMER_REVISION_2")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)

    def test_failed_refresh_keeps_cached_posts_and_read_save_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config, cache = Path(directory) / "dashboard.toml", Path(directory) / "dashboard.sqlite3"
            config.write_text('[[sources]]\nid="feed"\ntype="rss"\nurl="https://example.com/feed"\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection, connection:
                dashboard.cache_items(connection, "feed", [{"title": "OFFLINE_CACHED_POST", "published": TODAY_FIXTURE_DAY}])
                item = dashboard.cached_items(connection, "feed")[0]
                dashboard.set_item_flag(connection, "feed", item, "saved", True)
            bootstrap = (
                "import dashboard\n"
                "def fetch(source, fetch=None):\n"
                "    raise TimeoutError('SIMULATED_TIMEOUT')\n"
                "dashboard.source_items = fetch\n"
                "dashboard.main()\n"
            )
            with TerminalHarness("--config", str(config), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"SIMULATED_TIMEOUT")
                terminal.read_until(b"OFFLINE_CACHED_POST")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute("SELECT read, saved FROM items").fetchall(), [(0, 1)])
                self.assertIn("SIMULATED_TIMEOUT", connection.execute("SELECT error FROM source_state").fetchone()[0])

    def test_quit_does_not_wait_for_a_stalled_background_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            config.write_text('[[sources]]\nid="feed"\ntype="rss"\nurl="https://example.com/feed"\n')
            bootstrap = (
                "import dashboard, time\n"
                "def fetch(source, fetch=None):\n"
                "    time.sleep(10)\n"
                "    return []\n"
                "dashboard.source_items = fetch\n"
                "dashboard.main()\n"
            )
            with TerminalHarness("--config", str(config), "--cache", ":memory:", bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Refreshing sources")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(timeout=1), 0)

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

    def test_search_filters_the_selected_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "items.json"
            fixture.write_text('[{"title":"Alpha"},{"title":"Beta"}]')
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:") as terminal:
                terminal.read_until(b"1/2")
                terminal.write(b"/beta\n")
                terminal.read_until(b"1/1")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)

    def test_switching_sources_clears_the_previous_search(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "dashboard.toml"
            config.write_text(
                '[[sources]]\nid="first"\ntitle="First"\ntype="local"\nitem_title="FIRST_ONLY"\n'
                '[[sources]]\nid="second"\ntitle="Second"\ntype="local"\nitem_title="SECOND_ONLY"\n'
            )
            with TerminalHarness("--config", str(config), "--cache", ":memory:") as terminal:
                terminal.read_until(b"Second")
                terminal.select_source('second')
                terminal.write(b"\t/second\n")
                terminal.read_until(b"SECOND_ONLY")
                terminal.output.clear()
                terminal.write(b"h\x1b[A\t")
                terminal.read_until(b"FIRST_ONLY")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)

    def test_single_source_hides_repeated_canonical_urls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "repeated.json"
            fixture.write_text(
                '[{"title":"First","url":"https://example.com/story?utm_source=one"},'
                '{"title":"Second","url":"https://example.com/story"}]'
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:") as terminal:
                terminal.read_until(b"1/1")
                terminal.output.clear()
                terminal.select_source('json')
                terminal.read_until(b"REPEATED")
                terminal.read_until(b"1/1")
                terminal.write(b"q")
                self.assertEqual(terminal.wait(), 0)

    def test_pane_navigation_does_not_mark_item_read(self) -> None:
        for navigation in (b"\t\t", b"\t\x1b[C"):
            with self.subTest(navigation=navigation), tempfile.TemporaryDirectory() as directory:
                fixture = Path(directory) / "items.json"
                cache = Path(directory) / "dashboard.sqlite3"
                fixture.write_text('[{"title":"Unread item"}]')
                with TerminalHarness("--json", str(fixture), "--cache", str(cache)) as terminal:
                    terminal.read_until(b"Unread item")
                    terminal.write(navigation + b"q")
                    self.assertEqual(terminal.wait(), 0)
                with contextlib.closing(sqlite3.connect(cache)) as connection:
                    self.assertEqual(connection.execute("SELECT read FROM items").fetchone(), (0,))

    def test_moving_to_next_unread_marks_previous_without_skipping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "items.json"
            cache = Path(directory) / "dashboard.sqlite3"
            fixture.write_text('[{"title":"Alpha","body":"ALPHA_UNREAD_OWN_END"},{"title":"Beta"},{"title":"Gamma"}]')
            bootstrap = (
                "import dashboard\n"
                "original = dashboard.draw\n"
                "def draw(*args, **kwargs):\n"
                "    result = original(*args, **kwargs)\n"
                "    source = args[1][args[2]]\n"
                "    if source.get('view') == 'unread' and args[3] and args[4] == 0 and args[13].readable:\n"
                "        print('UNREAD_READER_READY', flush=True)\n"
                "    return result\n"
                "dashboard.draw=draw\ndashboard.main()\n"
            )
            with TerminalHarness("--json", str(fixture), "--cache", str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b"Alpha")
                terminal.output.clear()
                terminal.write(b"\x1b[B\x1b[B")  # Brief sits between Today and Unread.
                terminal.read_until(b"UNREAD_READER_READY")
                terminal.write(b"\t\x1b[Bsq")
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(
                    connection.execute("SELECT read, saved FROM items ORDER BY position").fetchall(),
                    [(1, 0), (0, 1), (0, 0)],
                )


if __name__ == "__main__":
    unittest.main()
