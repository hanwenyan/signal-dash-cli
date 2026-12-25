"""Distinct feed updates on one landing page must not share a read receipt.

Generated RSS/Atom, disposable caches and owned curses PTYs only.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import dashboard
import flag_writes
from item_store import BodyStore, item_body
import rss_sources
import story_keys
import queue_search
from test_dashboard import TerminalHarness
from test_http_cache import requests, response

URL = 'https://fixture.invalid/feed.xml'
PAGE = 'https://fixture.invalid/model-history'
SOURCE = {'id': 'updates', 'type': 'rss', 'url': URL, 'title': 'Publisher updates', 'group': 'AI labs & APIs'}


def feed(*, atom=False, ids=('sdk', 'sonic', 'model'), unique_links=False, fragments=False):
    root = ET.Element(rss_sources.ATOM + 'feed' if atom else 'rss')
    channel = root if atom else ET.SubElement(root, 'channel')
    prefix = rss_sources.ATOM if atom else ''
    for index, identity in enumerate(ids):
        entry = ET.SubElement(channel, prefix + ('entry' if atom else 'item'))
        ET.SubElement(entry, prefix + 'title').text = f'Update {index}'
        link = PAGE + (f'/{index}' if unique_links else f'#section-{index}' if fragments else '')
        if atom:
            ET.SubElement(entry, prefix + 'link', href=link)
        else:
            ET.SubElement(entry, 'link').text = link
        ET.SubElement(entry, prefix + ('published' if atom else 'pubDate')).text = '2026-10-16T12:00:00Z'
        ET.SubElement(entry, prefix + ('content' if atom else 'description')).text = f'OWN_BODY_{index}_END'
        if identity is not None:
            ET.SubElement(entry, prefix + ('id' if atom else 'guid')).text = identity
    return ET.tostring(root)


def load(payload, url=URL):
    return dashboard.load_feed(url, lambda _: payload)


class SharedFeedParserTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_rss_and_atom_distinct_ids_on_one_page_keep_every_own_body_and_real_url(self):
        for atom in (False, True):
            for fragments in (False, True):
                with self.subTest(atom=atom, fragments=fragments):
                    items = load(feed(atom=atom, fragments=fragments))
                    self.assertEqual(len(dashboard.deduplicate_items(items)), 3)
                    self.assertEqual([row['body'] for row in items], [f'OWN_BODY_{i}_END' for i in range(3)])
                    self.assertEqual([row['url'] for row in items],
                                     [PAGE + (f'#section-{i}' if fragments else '') for i in range(3)])
                    keys = [story_keys.group_key(row, dashboard.story_url(row)) for row in items]
                    self.assertEqual(len(set(keys)), 3)
                    self.assertTrue(all(len(key) <= 80 for key in keys))

    def test_unique_article_urls_keep_cross_feed_dedup_and_new_guid_addresses(self):
        items = load(feed(unique_links=True))
        self.assertTrue(all('_feed_entry_key' not in row for row in items))
        for row in items:
            expected = '\0'.join(('updates', row['url'], row['title'], ''))
            legacy = {key:value for key,value in row.items() if key not in {'_feed_id_key','_feed_origin_key'}}
            self.assertEqual(dashboard.item_id('updates', legacy), hashlib.sha256(expected.encode()).hexdigest()[:20])
            self.assertEqual(dashboard.item_id('updates', row), hashlib.sha256(
                ('updates\0feed-entry\0'+row['_feed_id_key']).encode()).hexdigest()[:20])
        other = [{**row, 'source': 'Other coverage'} for row in items]
        groups = dashboard.deduplicate_items([*items, *other])
        self.assertEqual(len(groups), 3)
        self.assertEqual([row['_dedupe_count'] for row in groups], ['2'] * 3)

    def test_missing_ids_do_not_invent_distinct_publications(self):
        for ids in ((None, None, None), ('one', None, None)):
            with self.subTest(ids=ids):
                items = load(feed(ids=ids))
                self.assertTrue(all('_feed_entry_key' not in row for row in items))
                self.assertEqual(len(dashboard.deduplicate_items(items)), 1)

    def test_conflicting_records_with_reused_ids_remain_separate_notices(self):
        for atom in (False, True):
            items = load(feed(atom=atom, ids=('same', 'same', 'same')))
            self.assertEqual(len(dashboard.deduplicate_items(items)), 3)
            self.assertTrue(all('_feed_variant_key' in row for row in items))

    def test_entry_ids_are_opaque_not_destinations_or_media_authority(self):
        ids = ('file:///private/not-readable', 'not even a URL', 'https://fixture.invalid/must-not-fetch')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('extra request')), \
             mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('media request')):
            items = load(feed(ids=ids))
        for item in items:
            self.assertEqual(item['url'], PAGE)
            self.assertRegex(item['_feed_entry_key'], r'^[0-9a-f]{64}$')
            self.assertFalse(dashboard.item_images(item))
            self.assertFalse(item.get('video'))

    def test_reused_ids_are_scoped_to_the_feed_but_duplicate_configurations_still_group(self):
        first = load(feed())
        same = load(feed())
        other = load(feed(), 'https://other.invalid/feed.xml')
        self.assertEqual(len(dashboard.deduplicate_items([*first, *same])), 3)
        self.assertEqual(len(dashboard.deduplicate_items([*first, *other])), 6)

    def test_invalid_or_foreign_entry_keys_cannot_change_normal_story_semantics(self):
        for key in ('', 'f' * 63, 'x' * 64, None, 7, 'f' * 10000):
            with self.subTest(key=key):
                self.assertEqual(story_keys.group_key({'_kind': 'feed', '_feed_entry_key': key}, PAGE), PAGE)
        for kind in ('model', 'json', None):
            self.assertEqual(story_keys.group_key({'_kind': kind, '_feed_entry_key': 'f' * 64}, PAGE), PAGE)
        self.assertEqual(story_keys.group_key({'_kind': 'feed', '_feed_entry_key': 'f' * 64}, ''), '')

    def test_new_parser_key_does_not_accept_old_conditional_snapshot(self):
        with mock.patch.object(rss_sources, 'PARSER_VERSION', '6'):
            old_key = dashboard.source_request_key(SOURCE)
        self.assertNotEqual(old_key, dashboard.source_request_key(SOURCE))
        state = {'request_key': old_key, 'etag': '"old"', 'cache_available': '1', 'date_available': '1'}
        with requests(response(feed(), url=URL)) as opener:
            update = dashboard.refresh_source(SOURCE, state)
        self.assertIsNone(opener.open.call_args.args[0].get_header('If-none-match'))
        self.assertEqual(len(update.items), 3)

    def test_grouping_metadata_stays_bounded_and_keeps_cancellation_checkpoints(self):
        checks = []
        items = rss_sources.parse_feed(feed(ids=tuple(str(i) for i in range(500))),
                                       base_url=URL, check=lambda: checks.append(1))
        self.assertEqual(len(items), 500)
        self.assertGreater(len(checks), 500)
        self.assertTrue(all(len(item['_feed_entry_key']) == 64 for item in items))
        self.assertEqual(len({item['_feed_entry_key'] for item in items}), 500)


class SharedFeedCacheTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.items = load(feed())

    def store(self):
        store = dashboard.make_queue_store(self.connection, [SOURCE], self.bodies)
        self.addCleanup(store.close)
        return store

    def test_upgrade_keeps_legacy_cache_ids_and_each_read_save_hide_flag(self):
        old = [{key: value for key, value in row.items()
                if key not in {'_feed_entry_key','_feed_id_key','_feed_origin_key'}} for row in self.items]
        dashboard.cache_items(self.connection, SOURCE['id'], old, 30)
        cached = dashboard.cached_items(self.connection, SOURCE['id'])
        for row, flag in zip(cached, ('read', 'saved', 'hidden')):
            dashboard.set_item_flag(self.connection, SOURCE['id'], row, flag, True)
        before = self.connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall()
        dashboard.cache_items(self.connection, SOURCE['id'], self.items, 30)
        self.assertEqual(self.connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY position').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 3)
        self.assertEqual(len(self.store().rows(source_id=SOURCE['id'])), 2)  # one explicitly hidden

    def test_native_and_list_queues_keep_distinct_updates_without_loading_bodies(self):
        dashboard.cache_items(self.connection, SOURCE['id'], self.items, 30)
        store = self.store()
        self.assertEqual(len(store.rows(view='ai-updates')), 3)
        rows = list(store.rows(source_id=SOURCE['id']))
        golden = dashboard.deduplicate_items(dashboard.cached_items(self.connection, SOURCE['id'], body_store=self.bodies))
        self.assertEqual([row['_item_id'] for row in rows], [row['_item_id'] for row in golden])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        for index, row in enumerate(rows):
            self.assertEqual(item_body(row), f'OWN_BODY_{index}_END')
        self.assertEqual(self.bodies.cache_stats()['misses'], 3)

    def test_read_save_hide_apply_only_to_the_selected_update_and_keep_warm_counts_exact(self):
        dashboard.cache_items(self.connection, SOURCE['id'], self.items, 30)
        store = self.store()
        rows = store.rows(view='ai-updates')
        selected = rows[0]
        for flag, value in (('saved', True), ('read', True), ('hidden', True), ('hidden', False)):
            with self.subTest(flag=flag, value=value):
                before = store.flag_snapshot(selected)
                dashboard.set_item_flag(self.connection, SOURCE['id'], selected, flag, value)
                store.flags_changed(before, flag=flag)
                self.assertEqual(store.counts(), store._count_values())
                self.assertEqual(self.connection.execute('SELECT read,saved,hidden FROM items WHERE position>0').fetchall(),
                                 [(0, 0, 0), (0, 0, 0)])
        self.assertEqual(len(store.rows(view='ai-updates')), 2)
        self.assertEqual(len(store.rows(view='saved')), 1)

    def test_a_narrower_feed_window_does_not_merge_retained_updates_or_reset_flags(self):
        dashboard.cache_items(self.connection, SOURCE['id'], self.items, 30)
        first = dashboard.cached_items(self.connection, SOURCE['id'])[0]
        dashboard.set_item_flag(self.connection, SOURCE['id'], first, 'saved', True)
        for incoming in (load(feed(ids=('sdk',))), self.items):
            dashboard.cache_items(self.connection, SOURCE['id'], incoming, 30)
            store = self.store()
            self.assertEqual(len(store.rows(source_id=SOURCE['id'])), 3)
            self.assertEqual(len(store.rows(view='saved')), 1)

    def test_stale_group_read_is_rejected_atomically_after_refresh_splits_entries(self):
        legacy = [{key: value for key, value in row.items()
                   if key not in {'_feed_entry_key','_feed_id_key','_feed_origin_key'}} for row in self.items]
        dashboard.cache_items(self.connection, SOURCE['id'], legacy, 30)
        old_group = dashboard.deduplicate_items(dashboard.cached_items(self.connection, SOURCE['id']))[0]
        old_read = flag_writes.freeze(SOURCE['id'], old_group, 'read', True, dashboard.item_id)
        self.assertEqual(len(old_read.targets), 3)
        self.assertTrue(all(target.guard == 'feed' and target.digest == '' for target in old_read.targets))
        dashboard.cache_items(self.connection, SOURCE['id'], self.items, 30)
        before = self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items ORDER BY position').fetchall()
        import sqlite3
        def deny_payload(action, table, field, *_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and field in {'data', 'summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(deny_payload)
        try:
            self.assertIs(flag_writes.apply(self.connection, old_read), False)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items ORDER BY position').fetchall(), before)
        first = dashboard.cached_items(self.connection, SOURCE['id'])[0]
        self.assertTrue(flag_writes.apply(self.connection,
            flag_writes.freeze(SOURCE['id'], first, 'read', True, dashboard.item_id)))
        self.assertEqual(self.connection.execute('SELECT read FROM items ORDER BY position').fetchall(), [(1,), (0,), (0,)])

    def test_normal_feed_read_receipt_survives_body_edits_and_never_loads_the_body(self):
        from item_store import BodyReference
        old = load(feed(unique_links=True))
        dashboard.cache_items(self.connection, SOURCE['id'], old, 30)
        cached = dashboard.cached_items(self.connection, SOURCE['id'], body_store=self.bodies)[0]
        with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body read while freezing')):
            command = flag_writes.freeze(SOURCE['id'], cached, 'read', True, dashboard.item_id)
        old[0]['body'] = 'EDITED_BODY_END'
        dashboard.cache_items(self.connection, SOURCE['id'], old, 30)
        self.assertTrue(flag_writes.apply(self.connection, command))
        self.assertEqual(self.connection.execute('SELECT read FROM items ORDER BY position').fetchall(), [(1,), (0,), (0,)])

    def test_fifo_writer_rechecks_read_after_an_earlier_shared_page_refresh(self):
        import sqlite3
        from cache_writer import SerialWrites
        with tempfile.TemporaryDirectory(prefix='sd-shared-writer-') as directory, \
             closing(dashboard.open_cache(Path(directory)/'cache.sqlite3')) as connection:
            legacy = [{key: value for key, value in row.items()
                       if key not in {'_feed_entry_key','_feed_id_key','_feed_origin_key'}} for row in self.items]
            dashboard.cache_items(connection, SOURCE['id'], legacy, 30)
            group = dashboard.deduplicate_items(dashboard.cached_items(connection, SOURCE['id']))[0]
            command = flag_writes.freeze(SOURCE['id'], group, 'read', True, dashboard.item_id)
            prepared = dashboard.prepare_cache_items(SOURCE['id'], self.items)
            path = Path(directory)/'cache.sqlite3'
            writer = SerialWrites(lambda: sqlite3.connect(path))
            try:
                self.assertTrue(writer.ready.wait(2))
                self.assertTrue(writer.submit('source', lambda conn: dashboard.cache_items(conn, SOURCE['id'], prepared, 30)))
                self.assertTrue(writer.submit('stale-read', lambda conn: flag_writes.apply(conn, command)))
                results, deadline = [], time.monotonic() + 3
                while len(results) < 2 and time.monotonic() < deadline:
                    results.extend(writer.poll())
                    time.sleep(.001)
                self.assertEqual([result.outcome for result in results], ['committed', 'committed'])
                self.assertIs(results[1].value, False)
                self.assertEqual(connection.execute('SELECT read FROM items ORDER BY position').fetchall(), [(0,), (0,), (0,)])
            finally:
                self.assertTrue(writer.close(2))

    def test_large_shared_page_uses_bounded_metadata_pages_without_body_reads(self):
        items = load(feed(ids=tuple(str(i) for i in range(500))))
        dashboard.cache_items(self.connection, SOURCE['id'], items, 30)
        store = self.store()
        rows = store.rows(source_id=SOURCE['id'])
        self.assertEqual(len(rows), 500)
        self.assertEqual(rows.unread_count, 500)
        self.assertEqual(rows[0]['title'], 'Update 0')
        self.assertEqual(rows[499]['title'], 'Update 499')
        self.assertLessEqual(store.cache_stats()['decoded_rows'], 128)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_body_search_and_selection_fallback_keep_the_exact_update(self):
        with tempfile.TemporaryDirectory(prefix='sd-shared-search-') as directory, \
             closing(dashboard.open_cache(Path(directory)/'owned.sqlite3')) as connection:
            dashboard.cache_items(connection, SOURCE['id'], self.items, 30)
            with closing(BodyStore(connection)) as bodies, \
                 closing(dashboard.make_queue_store(connection, [SOURCE], bodies)) as store:
                search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                    deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
                try:
                    rows = store.rows(source_id=SOURCE['id'])
                    search.update(rows, 'OWN_BODY_1_END')
                    deadline = time.monotonic() + 4
                    while search.pending and time.monotonic() < deadline:
                        search.update(rows, 'OWN_BODY_1_END')
                        time.sleep(.005)
                    self.assertFalse(search.pending)
                    self.assertFalse(search.error)
                    self.assertEqual(len(search.items), 1)
                    selected = search.items[0]
                    self.assertEqual(item_body(selected), 'OWN_BODY_1_END')
                    fallback = {**selected, '_source_id': 'removed-source'}
                    self.assertEqual(rows.find_index(fallback), 1)
                    self.assertEqual(search.items.find_index(fallback), 0)
                finally:
                    search.close()


class SharedFeedTerminalTests(unittest.TestCase):
    def test_real_controller_reads_only_selected_update_then_navigates_all_three(self):
        with tempfile.TemporaryDirectory(prefix='sd-shared-terminal-') as directory:
            root = Path(directory)
            fixture, cache = root/'posts.json', root/'cache.sqlite3'
            fixture.write_text(json.dumps(load(feed())))
            # This fixture starts in Today. Keep its supplied publication
            # inside that window rather than letting the test expire tomorrow.
            bootstrap = ('import dashboard; '
                         'dashboard.time.time=lambda: dashboard.timestamp_seconds("2026-10-16T18:00:00Z"); '
                         'dashboard.main()')
            with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_BODY_0_END')
                terminal.select_source('json')
                terminal.write(b'\tm')
                terminal.read_until(b'Marked read.')
                with closing(dashboard.open_cache(cache)) as connection:
                    self.assertEqual(connection.execute('SELECT read FROM items ORDER BY position').fetchall(),
                                     [(1,), (0,), (0,)])
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 3)
                terminal.write(b'\x1b[B')
                terminal.read_until(b'OWN_BODY_1_END')
                terminal.write(b'\x1b[B')
                terminal.read_until(b'OWN_BODY_2_END')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
                self.assertNotIn(b'ResourceWarning', terminal.output)


if __name__ == '__main__':
    unittest.main()
