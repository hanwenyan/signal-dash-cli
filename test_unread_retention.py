"""Unread feed history must survive rolling-window expiry; entirely offline."""

import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import item_cache
import dashboard
from item_store import BodyStore, item_body
from test_dashboard import TerminalHarness


def post(title):
    return {"title": title, "url": f"https://fixture.invalid/{title}",
            "body": f"<p>{title}_OWN_COMPLETE_BODY_END</p>"}


class UnreadRetentionTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(":memory:")
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def titles(self, source="feed"):
        return [row["title"] for row in dashboard.cached_items(self.connection, source)]

    def seed(self, titles, source="feed", now=1000):
        with mock.patch.object(dashboard.time, "time", return_value=now):
            dashboard.cache_items(self.connection, source, [post(title) for title in titles], retain_days=30)

    def test_unread_history_survives_age_expiry_empty_feed_and_repeated_refresh(self):
        self.seed(["missed-release", "missed-earnings"])
        before = self.connection.execute("SELECT * FROM items ORDER BY item_id").fetchall()
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
            dashboard.cache_items(self.connection, "feed", [], retain_days=30)
        self.assertEqual(self.titles(), ["new", "missed-release", "missed-earnings"])
        old = self.connection.execute("SELECT * FROM items WHERE updated_at=1000 ORDER BY item_id").fetchall()
        self.assertEqual(old, before)
        with contextlib.closing(BodyStore(self.connection)) as store:
            rows = dashboard.cached_items(self.connection, "feed", body_store=store)
            self.assertEqual([item_body(row) for row in rows],
                             [post(title)["body"] for title in self.titles()])
            self.assertTrue(all("body" not in row and row["_read"] == "0" for row in rows))

    def test_unread_history_does_not_consume_read_history_limit(self):
        initial = ["read-0", "unread-0", "read-1", "unread-1", "read-2", "unread-2", "read-3"]
        self.seed(initial)
        with self.connection:
            self.connection.execute("UPDATE items SET read=1 WHERE json_extract(data, '$.title') LIKE 'read-%'")
        with mock.patch.object(item_cache, "MAX_RSS_HISTORY_ITEMS", 2), \
             mock.patch.object(dashboard.time, "time", return_value=1001):
            dashboard.cache_items(self.connection, "feed", [post("new-unread")], retain_days=30)
        self.assertEqual(self.titles(), ["new-unread", "read-0", "unread-0", "read-1", "unread-1", "unread-2"])
        rows = dashboard.cached_items(self.connection, "feed")
        self.assertEqual(sum(row["_read"] == "0" for row in rows), 4)
        self.assertEqual(sum(row["_read"] == "1" for row in rows), 2)

    def test_read_releases_expired_history_but_saved_hidden_and_unread_remain(self):
        self.seed(["reviewed", "saved", "hidden", "still-unread"])
        rows = dashboard.cached_items(self.connection, "feed")
        for index in range(3):
            dashboard.set_item_flag(self.connection, "feed", rows[index], "read", True)
        dashboard.set_item_flag(self.connection, "feed", rows[1], "saved", True)
        dashboard.set_item_flag(self.connection, "feed", rows[2], "hidden", True)
        protected = self.connection.execute("SELECT * FROM items WHERE saved=1 OR hidden=1 ORDER BY item_id").fetchall()
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
        self.assertEqual(self.titles(), ["new", "saved", "still-unread"])
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE saved=1 OR hidden=1 ORDER BY item_id").fetchall(), protected)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 4)

    def test_marking_read_item_unread_restores_protection_without_changing_body(self):
        self.seed(["review-again"])
        item = dashboard.cached_items(self.connection, "feed")[0]
        dashboard.set_item_flag(self.connection, "feed", item, "read", True)
        dashboard.set_item_flag(self.connection, "feed", item, "read", False)
        before = self.connection.execute("SELECT * FROM items").fetchone()
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", [], retain_days=30)
        self.assertEqual(self.connection.execute("SELECT * FROM items").fetchone(), before)

    def test_current_read_record_keeps_flags_and_own_updated_body_while_old_read_expires(self):
        self.seed(["current", "old-read", "old-unread"])
        rows = dashboard.cached_items(self.connection, "feed")
        for row in rows[:2]:
            dashboard.set_item_flag(self.connection, "feed", row, "read", True)
        current = {**post("current"), "body": "CURRENT_UPDATED_OWN_BODY"}
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", [current], retain_days=30)
        refreshed = dashboard.cached_items(self.connection, "feed")
        self.assertEqual([(row["title"], row["_read"], row["body"]) for row in refreshed],
                         [("current", "1", current["body"]), ("old-unread", "0", post("old-unread")["body"])])

    def test_saved_hidden_and_other_source_rows_do_not_consume_read_history_limit(self):
        self.seed(["read-0", "saved", "hidden", "unread", "read-1"])
        rows = dashboard.cached_items(self.connection, "feed")
        for row in rows:
            if row["title"] != "unread":
                dashboard.set_item_flag(self.connection, "feed", row, "read", True)
        dashboard.set_item_flag(self.connection, "feed", rows[1], "saved", True)
        dashboard.set_item_flag(self.connection, "feed", rows[2], "hidden", True)
        self.seed(["other"], source="other")
        other = self.connection.execute("SELECT * FROM items WHERE source_id='other'").fetchall()
        with mock.patch.object(item_cache, "MAX_RSS_HISTORY_ITEMS", 1), \
             mock.patch.object(dashboard.time, "time", return_value=1001):
            dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
        self.assertEqual(self.titles(), ["new", "read-0", "saved", "unread"])
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE source_id='other'").fetchall(), other)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE hidden=1").fetchone()[0], 1)

    def test_late_commit_failure_rolls_back_read_pruning_and_new_unread_rows(self):
        self.seed(["old-read", "unread"])
        dashboard.set_item_flag(self.connection, "feed", dashboard.cached_items(self.connection, "feed")[0], "read", True)
        before_items = self.connection.execute("SELECT * FROM items ORDER BY item_id").fetchall()
        before_state = self.connection.execute("SELECT * FROM source_state").fetchall()
        with self.connection:
            self.connection.execute("CREATE TRIGGER reject_snapshot BEFORE INSERT ON source_state "
                                    "BEGIN SELECT RAISE(ABORT, 'controlled commit failure'); END")
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS), \
             self.assertRaisesRegex(sqlite3.IntegrityError, "controlled commit failure"):
            dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
        self.assertEqual(self.connection.execute("SELECT * FROM items ORDER BY item_id").fetchall(), before_items)
        self.assertEqual(self.connection.execute("SELECT * FROM source_state").fetchall(), before_state)

    def test_304_and_failure_leave_complete_unread_history_unchanged(self):
        update = dashboard.SourceRefresh([post("unread")], "identity", '"one"')
        with mock.patch.object(dashboard.time, "time", return_value=1000):
            dashboard.cache_items(self.connection, "feed", update.items, retain_days=30, http_state=update)
        before = self.connection.execute("SELECT * FROM items").fetchall()
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.record_source_unchanged(self.connection, "feed", update._replace(items=None))
            dashboard.record_source_error(self.connection, "feed", "controlled failure", "identity")
        self.assertEqual(self.connection.execute("SELECT * FROM items").fetchall(), before)

    def test_large_unread_backlog_is_not_rewritten_or_body_loaded_during_small_refresh(self):
        self.seed([f"unread-{index}" for index in range(2048)])
        before = self.connection.execute("SELECT * FROM items ORDER BY item_id").fetchall()
        changes = self.connection.total_changes
        incoming = [post(f"new-{index}") for index in range(20)]
        with mock.patch.object(dashboard, "cached_items", side_effect=AssertionError("must not load archive")), \
             mock.patch.object(BodyStore, "read", side_effect=AssertionError("must not read bodies")), \
             mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", incoming, retain_days=30)
        # One source provenance invalidation plus its committed replacement;
        # no protected history is rewritten.
        self.assertEqual(self.connection.total_changes - changes, len(incoming) + 2)
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE updated_at=1000 ORDER BY item_id").fetchall(), before)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2068)
        plan = self.connection.execute(
            "EXPLAIN QUERY PLAN DELETE FROM items WHERE source_id=? AND read=1 AND saved=0 AND hidden=0 AND updated_at<?",
            ("feed", 200000),
        ).fetchall()
        self.assertIn("items_read_position", str(plan))

    def test_retained_old_unread_items_remain_available_in_unread_view_with_own_bodies(self):
        self.seed(["old-release", "old-finance"])
        with mock.patch.object(dashboard.time, "time", return_value=1000 + 90 * dashboard.TODAY_SECONDS):
            dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
        with contextlib.closing(BodyStore(self.connection)) as store:
            source = {"id": "feed", "type": "rss", "_items": dashboard.cached_items(self.connection, "feed", body_store=store)}
            unread = dashboard.view_items("unread", [source])
            self.assertEqual([row["title"] for row in unread], ["new", "old-release", "old-finance"])
            self.assertEqual([item_body(row) for row in unread], [post(row["title"])["body"] for row in unread])
            dashboard.set_item_flag(self.connection, "feed", unread[1], "read", True)
            self.assertEqual([row["title"] for row in dashboard.view_items("unread", [source])], ["new", "old-finance"])

    def test_configuration_defaults_only_history_sources_to_unread_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            for kind, options in (("rss", 'url="https://fixture.invalid/feed"'), ("index", 'provider="zai-api"'),
                                  ("huggingface", 'author="Qwen"'), ("sec", 'cik="1045810"'), ("gmail", ""), ("local", "")):
                with self.subTest(kind=kind):
                    path.write_text(f'[[sources]]\nid="feed"\ntype="{kind}"\n{options}\n')
                    source = dashboard.load_sources(path)[0]
                    self.assertEqual(dashboard.history_retains_unread(source), kind in dashboard.HISTORY_SOURCE_TYPES)
                    self.assertEqual(source["retain_unread"], str(kind in dashboard.HISTORY_SOURCE_TYPES))

    def test_configuration_optout_is_boolean_and_does_not_change_request_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            base = '[[sources]]\nid="feed"\ntype="rss"\nurl="https://fixture.invalid/feed"\n'
            path.write_text(base)
            default = dashboard.load_sources(path)[0]
            path.write_text(base + 'retain_unread=false\n')
            bounded = dashboard.load_sources(path)[0]
            self.assertFalse(dashboard.history_retains_unread(bounded))
            self.assertEqual(dashboard.source_request_key(default), dashboard.source_request_key(bounded))
            for invalid in ('"false"', '1', '[]', '{}'):
                with self.subTest(value=invalid):
                    path.write_text(base + f'retain_unread={invalid}\n')
                    with self.assertRaisesRegex(ValueError, "TOML boolean"):
                        dashboard.load_sources(path)
            for kind in ("gmail", "local"):
                with self.subTest(kind=kind):
                    path.write_text(f'[[sources]]\nid="feed"\ntype="{kind}"\nretain_unread=true\n')
                    with self.assertRaisesRegex(ValueError, "only supported for feed history"):
                        dashboard.load_sources(path)

    def test_non_boolean_cache_policy_fails_before_any_item_or_state_write(self):
        self.seed(["unread"])
        before = self.connection.execute("SELECT * FROM items").fetchall()
        changes = self.connection.total_changes
        for value in ("False", 0, 1, None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "must be a boolean"):
                dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30, retain_unread=value)
        self.assertEqual(self.connection.execute("SELECT * FROM items").fetchall(), before)
        self.assertEqual(self.connection.total_changes, changes)

    def test_real_headless_process_preserves_unread_across_restart_and_honors_optout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / "config.toml", root / "cache.sqlite3"
            config.write_text('[[sources]]\nunread_days=0\nid="protected"\ntype="rss"\nurl="https://fixture.invalid/protected"\n'
                              '[[sources]]\nid="bounded"\ntype="rss"\nurl="https://fixture.invalid/bounded"\nretain_unread=false\n')
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                with mock.patch.object(dashboard.time, "time", return_value=1000):
                    for identity in ("protected", "bounded"):
                        dashboard.cache_items(connection, identity, [post("old"), post("saved"), post("hidden")], retain_days=30)
                        rows = dashboard.cached_items(connection, identity)
                        dashboard.set_item_flag(connection, identity, rows[1], "saved", True)
                        dashboard.set_item_flag(connection, identity, rows[2], "hidden", True)
            xml = b'<rss><channel><item><title>new</title><link>https://fixture.invalid/new</link><description>NEW_OWN_COMPLETE_BODY_END</description></item></channel></rss>'
            now = 1000 + 90 * dashboard.TODAY_SECONDS
            reports = []
            for current, due in ((now, True), (now + 1, False)):
                bootstrap = 'import dashboard\n' + f'dashboard.time.time=lambda:{current}\n'
                if due:
                    bootstrap += f'dashboard.fetch_url=lambda *args,**options: {xml!r}\n'
                else:
                    bootstrap += 'def fetch(*args,**options): raise AssertionError("MUST_NOT_FETCH")\ndashboard.fetch_url=fetch\n'
                result = subprocess.run([sys.executable, '-W', 'error::ResourceWarning', '-c', bootstrap + 'dashboard.main()\n',
                                         '--refresh-once', '--config', str(config), '--cache', str(cache)],
                                        cwd=Path(dashboard.__file__).parent, capture_output=True, text=True, timeout=5,
                                        env={**os.environ, 'TERM': 'dumb'})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, '')
                reports.append(json.loads(result.stdout))
            self.assertEqual((reports[0]['updated'], reports[1]['not_due']), (2, 2))
            with contextlib.closing(dashboard.open_cache(cache)) as connection, contextlib.closing(BodyStore(connection)) as store:
                for identity, titles in (("protected", ["new", "old", "saved"]), ("bounded", ["new", "saved"])):
                    rows = dashboard.cached_items(connection, identity, body_store=store)
                    self.assertEqual([row["title"] for row in rows], titles)
                    self.assertEqual([item_body(row) for row in rows],
                                     ["NEW_OWN_COMPLETE_BODY_END" if title == "new" else post(title)["body"] for title in titles])
                    self.assertEqual(rows[-1]["_saved"], "1")
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM items WHERE source_id=? AND hidden=1", (identity,)).fetchone()[0], 1)

    def test_real_curses_ui_applies_retention_policy_on_refresh(self):
        for protect in (True, False):
            with self.subTest(protect=protect), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config, cache = root / "config.toml", root / "cache.sqlite3"
                config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://fixture.invalid/feed"\n' +
                                  ('unread_days=0\n' if protect else 'retain_unread=false\n'))
                with contextlib.closing(dashboard.open_cache(cache)) as connection, \
                     mock.patch.object(dashboard.time, "time", return_value=1000):
                    dashboard.cache_items(connection, "feed", [post("OLD_UNREAD")], retain_days=30)
                xml = b'<rss><channel><item><title>NEW_UNREAD</title><link>https://fixture.invalid/new</link><description>NEW_OWN_COMPLETE_BODY_END</description></item></channel></rss>'
                bootstrap = ('import dashboard\n' + f'dashboard.time.time=lambda:{1000 + 90 * dashboard.TODAY_SECONDS}\n' +
                             f'dashboard.fetch_url=lambda *args,**options: {xml!r}\ndashboard.main()\n')
                with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                    # Refresh preserves selection of the retained old item;
                    # it must not replace its preview with the new item's body.
                    # ncurses may reuse the already-visible "Refresh" prefix.
                    terminal.read_until(b'Feed: 1 items.')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(), 0)
                    self.assertNotIn(b'Traceback', terminal.output)
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    rows = dashboard.cached_items(connection, "feed")
                    self.assertEqual([row["title"] for row in rows], ["NEW_UNREAD", "OLD_UNREAD"] if protect else ["NEW_UNREAD"])
                    self.assertTrue(all(row["_read"] == "0" for row in rows))
                    if protect:
                        self.assertEqual(rows[1]["body"], post("OLD_UNREAD")["body"])

    def test_a_feed_longer_than_the_history_limit_does_not_bring_read_posts_back(self):
        items = [{"title": f"Post {index}", "url": f"https://fixture.invalid/{index}", "body": "", "published": ""} for index in range(4)]
        with mock.patch.object(item_cache, "MAX_RSS_HISTORY_ITEMS", 2), contextlib.closing(dashboard.open_cache(Path(":memory:"))) as connection:
            for _ in range(2):
                dashboard.cache_items(connection, "a", items, 30)
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 4)
                with connection:
                    connection.execute("UPDATE items SET read = 1")
            dashboard.cache_items(connection, "a", items, 30)
            self.assertEqual(connection.execute("SELECT COUNT(*), SUM(read) FROM items").fetchone(), (4, 4))
            dashboard.cache_items(connection, "a", items[:1], 30)  # Posts that left the feed still obey the limit.
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
