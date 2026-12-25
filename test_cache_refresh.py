"""Cache ordering, retention, and archive-size regressions; entirely offline."""

import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import item_cache
import dashboard
from item_store import BodyStore, item_body


def post(title, body=None):
    return {"title": title, "url": f"https://fixture.invalid/{title}",
            "body": body if body is not None else f"{title}_COMPLETE_BODY"}


class CacheRefreshTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(":memory:")
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)

    def titles(self, source="feed"):
        return [item["title"] for item in dashboard.cached_items(self.connection, source)]

    def snapshot(self):
        return (
            self.connection.execute("SELECT * FROM items ORDER BY source_id, item_id").fetchall(),
            self.connection.execute("SELECT * FROM source_state ORDER BY source_id").fetchall(),
        )

    def test_small_refresh_does_not_rewrite_or_collect_protected_archive_rows(self):
        for count in (0, 128, 2048):
            with self.subTest(protected_rows=count), \
                 contextlib.closing(dashboard.open_cache(":memory:")) as connection:
                dashboard.cache_items(connection, "feed", [post(f"protected-{index}") for index in range(count)])
                with connection:
                    connection.execute(
                        "UPDATE items SET read=1, saved=(position % 2 = 0), hidden=(position % 2 = 1)"
                    )
                before = connection.execute("SELECT * FROM items ORDER BY item_id").fetchall()
                incoming = [post(f"current-{index}") for index in range(20)]
                statements = []
                connection.set_trace_callback(statements.append)
                changes = connection.total_changes
                dashboard.cache_items(connection, "feed", incoming, retain_days=30)
                connection.set_trace_callback(None)
                # Incoming rows, one provenance invalidation, one source-state
                # upsert. This stays constant regardless of archive size.
                self.assertEqual(connection.total_changes - changes, len(incoming) + 2)
                self.assertEqual(connection.execute('SELECT newest_published FROM source_state').fetchone(), ('',))
                after = connection.execute(
                    "SELECT * FROM items WHERE saved=1 OR hidden=1 ORDER BY item_id"
                ).fetchall()
                self.assertEqual(after, before)
                self.assertFalse(any("SELECT item_id, read, saved, hidden" in sql for sql in statements))

    def test_publisher_order_precedes_history_without_moving_old_rows(self):
        first = [post(title) for title in ("A", "B", "C", "D")]
        dashboard.cache_items(self.connection, "feed", first, retain_days=30)
        old_d = self.connection.execute(
            "SELECT * FROM items WHERE item_id=?", (dashboard.item_id("feed", first[-1]),)
        ).fetchone()
        dashboard.cache_items(self.connection, "feed", [first[2], post("E"), first[0]], retain_days=30)
        self.assertEqual(self.titles(), ["C", "E", "A", "B", "D"])
        dashboard.cache_items(self.connection, "feed", [first[1], post("F")], retain_days=30)
        self.assertEqual(self.titles(), ["B", "F", "C", "E", "A", "D"])
        self.assertEqual(self.connection.execute(
            "SELECT * FROM items WHERE item_id=?", (dashboard.item_id("feed", first[-1]),)
        ).fetchone(), old_d)

    def test_bounded_mode_preserves_flags_for_current_expired_items_and_prunes_only_unprotected_history(self):
        initial = [post(title) for title in ("read-current", "expired", "saved", "hidden")]
        with mock.patch.object(dashboard.time, "time", return_value=1000):
            dashboard.cache_items(self.connection, "feed", initial, retain_days=1, retain_unread=False)
        loaded = dashboard.cached_items(self.connection, "feed")
        for index, flag in ((0, "read"), (2, "saved"), (3, "hidden")):
            dashboard.set_item_flag(self.connection, "feed", loaded[index], flag, True)
        with mock.patch.object(dashboard.time, "time", return_value=200000):
            dashboard.cache_items(self.connection, "feed", [initial[0]], retain_days=1, retain_unread=False)
        self.assertEqual(self.titles(), ["read-current", "saved"])
        self.assertEqual(dashboard.cached_items(self.connection, "feed")[0]["_read"], "1")
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE hidden=1").fetchone()[0], 1)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 3)

    def test_snapshot_pruning_uses_membership_not_clock_and_keeps_current_flags(self):
        for next_time in (1000, 500):
            with self.subTest(clock=next_time):
                source = f"clock-{next_time}"
                initial = [post(title) for title in ("old", "current", "saved", "hidden")]
                with mock.patch.object(dashboard.time, "time", return_value=1000):
                    dashboard.cache_items(self.connection, source, initial)
                loaded = dashboard.cached_items(self.connection, source)
                for index, flag in ((1, "read"), (2, "saved"), (3, "hidden")):
                    dashboard.set_item_flag(self.connection, source, loaded[index], flag, True)
                with mock.patch.object(dashboard.time, "time", return_value=next_time):
                    dashboard.cache_items(self.connection, source, [initial[1], post("new")])
                self.assertEqual(self.titles(source), ["current", "new", "saved"])
                self.assertEqual(dashboard.cached_items(self.connection, source)[0]["_read"], "1")
                dashboard.cache_items(self.connection, source, [])
                self.assertEqual(self.titles(source), ["saved"])
                self.assertEqual(self.connection.execute(
                    "SELECT COUNT(*) FROM items WHERE source_id=? AND hidden=1", (source,)
                ).fetchone()[0], 1)

    def test_empty_history_snapshot_and_duplicate_ids_keep_order_and_counts_valid(self):
        initial = [post("A"), post("B")]
        dashboard.cache_items(self.connection, "feed", initial, retain_days=30)
        dashboard.cache_items(self.connection, "feed", [], retain_days=30)
        self.assertEqual(self.titles(), ["A", "B"])
        dashboard.cache_items(self.connection, "feed", [initial[1], post("C"), initial[1]], retain_days=30)
        self.assertEqual(self.titles(), ["C", "B", "A"])
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items").fetchone()[0], 3)

    def test_bounded_history_limit_keeps_newest_publisher_rows_and_protected_bodies(self):
        initial = [post(title) for title in ("saved", "hidden", "old")]
        dashboard.cache_items(self.connection, "feed", initial, retain_days=30)
        loaded = dashboard.cached_items(self.connection, "feed")
        dashboard.set_item_flag(self.connection, "feed", loaded[0], "saved", True)
        dashboard.set_item_flag(self.connection, "feed", loaded[1], "hidden", True)
        with mock.patch.object(item_cache, "MAX_RSS_HISTORY_ITEMS", 3):
            dashboard.cache_items(self.connection, "feed", [post(title) for title in ("C", "A", "B", "D")],
                                  retain_days=30, retain_unread=False)
        self.assertEqual(self.titles(), ["C", "A", "B", "saved"])
        rows = self.connection.execute("SELECT data FROM items WHERE hidden=1").fetchall()
        self.assertEqual(json.loads(rows[0][0])["body"], "hidden_COMPLETE_BODY")

    def test_refresh_failure_rolls_back_order_pruning_flags_bodies_and_http_state(self):
        initial = dashboard.SourceRefresh([post("old"), post("saved")], "request-one", '"one"')
        dashboard.cache_items(self.connection, "feed", initial.items, http_state=initial)
        saved = dashboard.cached_items(self.connection, "feed")[1]
        dashboard.set_item_flag(self.connection, "feed", saved, "saved", True)
        before = self.snapshot()
        original = dashboard.item_summary

        def fail(item):
            if item["title"] == "fail":
                raise ValueError("controlled summary failure")
            return original(item)

        update = dashboard.SourceRefresh([post("saved", "CHANGED_BODY"), post("fail")], "request-two", '"two"')
        with mock.patch.object(item_cache, "item_summary", side_effect=fail), \
             self.assertRaisesRegex(ValueError, "controlled summary failure"):
            dashboard.cache_items(self.connection, "feed", update.items, http_state=update)
        self.assertEqual(self.snapshot(), before)

    def test_late_commit_failure_restores_pruned_rows_and_modified_content(self):
        for retain_days in (0, 1):
            with self.subTest(retain_days=retain_days), \
                 contextlib.closing(dashboard.open_cache(":memory:")) as connection:
                initial = dashboard.SourceRefresh([post("old"), post("saved")], "request-one", '"one"')
                with mock.patch.object(dashboard.time, "time", return_value=1000):
                    dashboard.cache_items(connection, "feed", initial.items, http_state=initial)
                dashboard.set_item_flag(connection, "feed", dashboard.cached_items(connection, "feed")[1], "saved", True)
                before_items = connection.execute("SELECT * FROM items ORDER BY item_id").fetchall()
                before_state = connection.execute("SELECT * FROM source_state").fetchall()
                with connection:
                    connection.execute(
                        "CREATE TRIGGER reject_snapshot BEFORE INSERT ON source_state "
                        "BEGIN SELECT RAISE(ABORT, 'controlled commit failure'); END"
                    )
                update = dashboard.SourceRefresh([post("saved", "CHANGED_BODY"), post("new")], "request-two", '"two"')
                with mock.patch.object(dashboard.time, "time", return_value=200000), \
                     self.assertRaisesRegex(sqlite3.IntegrityError, "controlled commit failure"):
                    dashboard.cache_items(connection, "feed", update.items, retain_days=retain_days,
                                          http_state=update, retain_unread=False)
                self.assertEqual(connection.execute("SELECT * FROM items ORDER BY item_id").fetchall(), before_items)
                self.assertEqual(connection.execute("SELECT * FROM source_state").fetchall(), before_state)

    def test_other_source_rows_and_state_are_not_touched(self):
        dashboard.cache_items(self.connection, "other", [post("own")], retain_days=30)
        before = self.snapshot()
        dashboard.cache_items(self.connection, "feed", [post("new")], retain_days=30)
        self.assertEqual(self.connection.execute("SELECT * FROM items WHERE source_id='other'").fetchall(), before[0])
        self.assertEqual(self.connection.execute("SELECT * FROM source_state WHERE source_id='other'").fetchall(), before[1])

    def test_legacy_schema_migrates_indexes_without_rewriting_content_and_initializes_new_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sqlite3"
            original = post("saved")
            identity = dashboard.item_id("feed", original)
            with contextlib.closing(sqlite3.connect(path)) as legacy, legacy:
                legacy.execute("CREATE TABLE items (source_id TEXT, item_id TEXT, position INTEGER, data TEXT, "
                               "read INTEGER, saved INTEGER, updated_at REAL, PRIMARY KEY(source_id, item_id))")
                legacy.execute("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?)",
                               ("feed", identity, 9, json.dumps(original), 1, 1, 1000))
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                before = connection.execute("SELECT * FROM items").fetchall()
                with contextlib.closing(dashboard.open_cache(path)) as reopened:
                    self.assertEqual(reopened.execute("SELECT * FROM items").fetchall(), before)
                dashboard.cache_items(connection, "feed", [post("new")], retain_days=30)
                self.assertEqual(connection.execute("SELECT * FROM items WHERE item_id=?", (identity,)).fetchall(), before)
                loaded = dashboard.cached_items(connection, "feed")
                self.assertEqual([item["title"] for item in loaded], ["new", "saved"])
                self.assertEqual([loaded[0][flag] for flag in ("_read", "_saved", "_hidden")], ["0"] * 3)
                queries = (
                    ("SELECT position FROM items WHERE source_id=? ORDER BY position LIMIT 1", ("feed",), "items_source_position"),
                    ("SELECT item_id FROM items WHERE source_id=? AND saved=0 AND hidden=0 ORDER BY position, updated_at DESC", ("feed",), "items_unsaved_position"),
                    ("DELETE FROM items WHERE source_id=? AND saved=0 AND hidden=0 AND updated_at < ?", ("feed", 1000), "items_unsaved_position"),
                    ("SELECT item_id FROM items WHERE source_id=? AND read=1 AND saved=0 AND hidden=0 ORDER BY position, updated_at DESC", ("feed",), "items_read_position"),
                    ("DELETE FROM items WHERE source_id=? AND read=1 AND saved=0 AND hidden=0 AND updated_at < ?", ("feed", 1000), "items_read_position"),
                )
                for query, args, index in queries:
                    plan = connection.execute("EXPLAIN QUERY PLAN " + query, args).fetchall()
                    self.assertIn(index, str(plan))

    def test_projected_recache_preserves_identity_flags_and_full_bodies_after_multiple_refreshes(self):
        initial = [post("A", "FIRST_FULL_BODY"), post("B", "SECOND_FULL_BODY")]
        dashboard.cache_items(self.connection, "feed", initial, retain_days=30)
        with contextlib.closing(BodyStore(self.connection)) as store:
            projected = dashboard.cached_items(self.connection, "feed", body_store=store)
            # BodyStore is byte bounded; no body/identity is derived from a
            # numeric ordering key, which changes independently on refresh.
            dashboard.set_item_flag(self.connection, "feed", projected[0], "read", True)
            dashboard.set_item_flag(self.connection, "feed", projected[1], "saved", True)
            dashboard.cache_items(self.connection, "feed", list(reversed(projected)), retain_days=30)
            refreshed = dashboard.cached_items(self.connection, "feed", body_store=store)
            self.assertEqual([item_body(item) for item in refreshed], ["SECOND_FULL_BODY", "FIRST_FULL_BODY"])
            self.assertEqual([item["_item_id"] for item in refreshed], [item["_item_id"] for item in reversed(projected)])
            self.assertEqual((refreshed[0]["_saved"], refreshed[1]["_read"]), ("1", "1"))


if __name__ == "__main__":
    unittest.main()
