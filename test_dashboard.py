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
from unittest import mock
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
                        '<a href="https://www.example.com/story/?utm_source=reddit&a=1">link</a>',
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
                        "body": '<a href="http://example.com/story?a=1&source=techmeme">headline</a>',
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
        self.assertEqual(items[0]["url"], "https://example.com/story?a=1")
        self.assertEqual(items[0]["_reddit_id"], "abc")
        self.assertEqual((items[0]["_read"], items[0]["_saved"], items[0]["_dedupe_count"]), ("0", "1", "2"))

    def test_group_state_changes_update_every_underlying_story(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            connection = dashboard.open_cache(Path(directory) / "dashboard.sqlite3")
            reddit = {
                "source": "Reddit",
                "title": "Discussion",
                "body": '<a href="https://example.com/story?utm_source=reddit">link</a>',
                "url": "https://reddit.com/r/test/comments/abc/story/",
            }
            techmeme = {
                "source": "Techmeme",
                "title": "Headline",
                "body": '<a href="http://www.example.com/story/">headline</a>',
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
            connection = dashboard.open_cache(cache)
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
        command = dashboard.video_thumbnail_command("https://v.redd.it/clip", Path("thumbnail.%(ext)s"))
        self.assertIn("--skip-download", command)
        self.assertIn("--write-thumbnail", command)
        self.assertNotIn("--format", command)
        self.assertNotIn("--max-filesize", command)

    def test_image_prefetch_selects_one_thumbnail_per_nearby_post(self) -> None:
        items = [
            {"image": "current", "images": '["current", "gallery"]'},
            {"image": "next"},
            {"image": "later"},
            {"image": "outside-window"},
        ]
        self.assertEqual(dashboard.image_prefetch_urls(items, 0, set(), 3), ["current", "next", "later"])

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
            target = Path(directory) / (dashboard.hashlib.sha256(b"video").hexdigest() + ".png")
            target.write_bytes(b"partial")
            completed = subprocess.CompletedProcess([], 1, stderr="thumbnail failed")
            with mock.patch.object(dashboard.subprocess, "run", return_value=completed):
                with self.assertRaisesRegex(RuntimeError, "thumbnail failed"):
                    dashboard.materialize_video_thumbnail("video", Path(directory))
            self.assertFalse(target.exists())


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
                terminal.write(b"G\t/second\n")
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
                '[{"title":"First","url":"https://www.example.com/story/?utm_source=one"},'
                '{"title":"Second","url":"http://example.com/story"}]'
            )
            with TerminalHarness("--json", str(fixture), "--cache", ":memory:") as terminal:
                terminal.read_until(b"1/1")
                terminal.output.clear()
                terminal.write(b"G")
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
                with sqlite3.connect(cache) as connection:
                    self.assertEqual(connection.execute("SELECT read FROM items").fetchone(), (0,))

    def test_moving_to_next_unread_marks_previous_without_skipping(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "items.json"
            cache = Path(directory) / "dashboard.sqlite3"
            fixture.write_text('[{"title":"Alpha"},{"title":"Beta"},{"title":"Gamma"}]')
            with TerminalHarness("--json", str(fixture), "--cache", str(cache)) as terminal:
                terminal.read_until(b"Alpha")
                terminal.write(b"\x1b[B\t\x1b[Bsq")
                self.assertEqual(terminal.wait(), 0)
            with sqlite3.connect(cache) as connection:
                self.assertEqual(
                    connection.execute("SELECT read, saved FROM items ORDER BY position").fetchall(),
                    [(1, 0), (0, 1), (0, 0)],
                )


if __name__ == "__main__":
    unittest.main()
