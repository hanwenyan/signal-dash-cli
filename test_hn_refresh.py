"""HN activity is current data, not a new identity or a discarded article edit."""
from contextlib import closing
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET

import cache_jobs as jobs
from cache_writer import SerialWrites
import dashboard
import hn_metadata
import rss_sources
from test_hn_metadata import SOURCE, URL, footer, rss


def entry(number=12345, *, points='150', comments='25', context='OWN_ORIGINAL_CONTEXT', title='Complete headline'):
    discussion = f'https://news.ycombinator.com/item?id={number}'
    body = '<p>' + context + '</p>\n' + footer(points, comments, discussion)
    root = ET.fromstring(rss(body, discussion=discussion, guid=discussion))
    node = root.find('./channel/item')
    node.find('link').text = f'https://fixture.invalid/article/{number}'
    node.find('title').text = title
    return rss_sources.parse_feed(ET.tostring(root), base_url=URL)[0]


class HnRefreshTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='signal-dash-hn-refresh-')
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'owned.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = dict(SOURCE, group='Daily brief')
        self.sources = [self.source]
        settings = dashboard.queue_store.policies(self.sources, dashboard.filter_values)
        catalog = jobs.Catalog.freeze(self.sources, settings, dashboard.filter_values)
        self.owner = jobs.Jobs(catalog, jobs.Helpers(dashboard.commit_source_refresh, dashboard.SourceRefresh,
                                                    dashboard.record_source_error, dashboard.load_source_state))

    def seed(self, rows):
        dashboard.cache_items(self.connection, self.source['id'], rows, 30)
        for item in dashboard.cached_items(self.connection, self.source['id']):
            for flag in ('read', 'saved', 'hidden'):
                self.assertTrue(dashboard.set_item_flag(self.connection, self.source['id'], item, flag, True))

    def stored(self, connection=None):
        rows = (connection or self.connection).execute(
            'SELECT item_id,read,saved,hidden,data,summary,queue_story FROM items WHERE source_id=? ORDER BY item_id',
            (self.source['id'],)).fetchall()
        return {json.loads(row[4])['_feed_origin_key']: row for row in rows}

    def writer(self, kind=sqlite3.Connection):
        def factory():
            connection = sqlite3.connect(self.path, timeout=.02, factory=kind)
            try:
                connection.execute('PRAGMA synchronous=FULL').close()
                connection.execute('PRAGMA wal_autocheckpoint=1000').close()
                self.owner.start(connection)
            except BaseException:
                connection.close()
                raise
            return connection
        writer = SerialWrites(factory)
        self.addCleanup(lambda: self.assertTrue(writer.close(2), 'owned writer did not close'))
        self.assertTrue(writer.ready.wait(2))
        self.assertFalse(writer.error)
        return writer

    def command(self, rows):
        prepared = dashboard.prepare_cache_items(self.source['id'], rows)
        return jobs.Refresh.freeze(self.source['id'], dashboard.SourceRefresh(
            prepared, request_key='owned-hn', feed_digest=rss_sources.snapshot_digest('owned-hn', rows)))

    def apply(self, writer, command, *, outcome='committed'):
        key = object()
        self.assertTrue(self.owner.submit(writer, key, command, jobs.View(False, 0)))
        results, deadline = [], time.monotonic() + 3
        while not results and time.monotonic() < deadline:
            results.extend(writer.poll(8))
            if not results:
                threading.Event().wait(.001)
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertIs(result.key, key)
        self.assertEqual(result.outcome, outcome, result)
        self.assertFalse(result.state_error, result)
        if outcome == 'committed':
            self.assertTrue(result.value.applied.value, result)
        return result

    def assert_current(self, expected, before, connection=None):
        stored = self.stored(connection)
        key = expected['_feed_origin_key']
        row = stored[key]
        self.assertEqual(row[:4], before[key][:4], 'activity or edits changed identity/flags')
        original, summary = json.loads(row[4]), json.loads(row[5])
        for field in ('title', 'body', hn_metadata.FIELD):
            self.assertEqual(original[field], expected[field])
        self.assertEqual(summary[hn_metadata.FIELD], expected[hn_metadata.FIELD])
        return stored

    def test_counter_refresh_preserves_flags_and_persists_latest_counts_after_restart(self):
        original, current = entry(), entry(points='210', comments='41')
        self.seed([original])
        before = self.stored()
        writer = self.writer()
        self.apply(writer, self.command([current]))
        self.assertEqual(len(self.assert_current(current, before)), 1)
        self.assertTrue(writer.close(2))
        self.assertTrue(writer.connection_closed.is_set())
        with closing(dashboard.open_cache(self.path)) as restarted:
            self.assertEqual(len(self.assert_current(current, before, restarted)), 1)

    def test_genuine_headline_excerpt_and_preview_edits_are_not_skipped_as_counter_churn(self):
        original = entry()
        self.seed([original])
        before, writer = self.stored(), self.writer()
        variants = [entry(title='OWN_UPDATED_HEADLINE'), entry(context='OWN_UPDATED_EXCERPT_END')]
        preview = entry()
        preview.update(_feed_image='https://fixture.invalid/owned-image.png', _feed_image_key='a' * 64)
        variants.append(preview)
        for current in variants:
            with self.subTest(kind=current['title'], preview=bool(current.get('_feed_image'))):
                self.apply(writer, self.command([current]))
                self.assertEqual(len(self.assert_current(current, before)), 1)
                raw = json.loads(self.stored()[current['_feed_origin_key']][4])
                self.assertEqual(raw.get('_feed_image'), current.get('_feed_image'))

    def test_snapshot_churn_and_reappearance_keep_history_and_each_items_flags(self):
        first, second = entry(12345), entry(54321)
        self.seed([first, second])
        for item in dashboard.cached_items(self.connection, self.source['id']):
            for flag in ('saved', 'hidden'):
                self.assertTrue(dashboard.set_item_flag(self.connection, self.source['id'], item, flag, False))
        before, writer = self.stored(), self.writer()
        for current in (entry(12345, points='220'), entry(54321, comments='48')):
            self.apply(writer, self.command([current]))
            stored = self.assert_current(current, before)
            self.assertEqual(set(stored), set(before))
            self.assertEqual({key: value[:4] for key, value in stored.items()},
                             {key: value[:4] for key, value in before.items()})

    def test_activity_refresh_preserves_all_eight_read_save_hide_combinations(self):
        original = [entry(100 + number) for number in range(8)]
        dashboard.cache_items(self.connection, self.source['id'], original, 30)
        for item in dashboard.cached_items(self.connection, self.source['id']):
            number = int(json.loads(item[hn_metadata.FIELD])['item_id']) - 100
            for bit, flag in enumerate(('read', 'saved', 'hidden')):
                self.assertTrue(dashboard.set_item_flag(self.connection, self.source['id'], item, flag,
                                                       bool(number & (1 << bit))))
        before = self.stored()
        self.assertEqual({row[1:4] for row in before.values()},
                         {(number & 1, (number >> 1) & 1, (number >> 2) & 1) for number in range(8)})
        current = [entry(100 + number, points=str(200 + number), comments=str(50 + number)) for number in range(8)]
        self.apply(self.writer(), self.command(current))
        for item in current:
            self.assertEqual(len(self.assert_current(item, before)), 8)

    def test_failed_commit_does_not_acknowledge_or_persist_new_activity(self):
        class RejectCommit(sqlite3.Connection):
            def commit(inner):
                raise sqlite3.OperationalError('OWN_REJECTED_HN_COMMIT')
        self.seed([entry()])
        before = self.stored()
        old_health = self.connection.execute('SELECT * FROM source_state').fetchall()
        writer = self.writer(RejectCommit)
        result = self.apply(writer, self.command([entry(points='999', comments='888')]), outcome='failed')
        self.assertIsNone(result.value)
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), old_health)

    def test_frozen_refresh_cannot_follow_later_source_dictionary_mutation(self):
        self.seed([entry()])
        before, incoming = self.stored(), entry(points='200')
        expected = copy.deepcopy(incoming)
        command = self.command([incoming])
        incoming.update(entry(points='999', context='OWN_LATE_MUTATION'))
        self.apply(self.writer(), command)
        self.assert_current(expected, before)

    def test_missing_counts_remain_unknown_and_do_not_reset_identity_or_flags(self):
        self.seed([entry()])
        before, current = self.stored(), entry(points='not-an-integer')
        claim = json.loads(current[hn_metadata.FIELD])
        self.assertNotIn('points', claim)
        self.assertNotIn('comments', claim)
        self.apply(self.writer(), self.command([current]))
        self.assertEqual(len(self.assert_current(current, before)), 1)

    def test_counter_and_true_content_updates_both_change_complete_snapshot_digest(self):
        original = entry()
        for current in (entry(points='220'), entry(comments='50'), entry(title='Changed headline'),
                        entry(context='OWN_CHANGED_CONTEXT_END')):
            with self.subTest(title=current['title']):
                self.assertNotEqual(rss_sources.snapshot_digest('owned-hn', [original]),
                                    rss_sources.snapshot_digest('owned-hn', [current]))
        self.assertEqual(rss_sources.snapshot_digest('owned-hn', [original]),
                         rss_sources.snapshot_digest('owned-hn', [copy.deepcopy(original)]))


if __name__ == '__main__':
    unittest.main()
