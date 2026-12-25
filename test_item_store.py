import contextlib
import gc
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import weakref
from unittest import mock

import item_content
import item_cache
import dashboard
from item_store import BodyReference, BodyStore, BodyUnavailable, body_digest, item_body
from test_dashboard import GridWindow, TerminalHarness


class ArchivedBodyTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.store = BodyStore(self.connection)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.store.close)
        self.addCleanup(dashboard.clear_content_caches)
        dashboard.clear_content_caches()

    def seed(self, source='fixture', items=None):
        items = items or [{'title': 'First', 'source': source, 'url': 'https://example.com/first',
                           'body': '<p>FIRST_BODY</p><p>COMPLETE_END</p>', '_kind': 'feed'}]
        dashboard.cache_items(self.connection, source, items, retain_days=30)
        return dashboard.cached_items(self.connection, source, body_store=self.store)

    def test_projected_queues_omit_bodies_but_read_complete_original_content(self):
        body = '<p>START_' + '漢字 and article context ' * 5000 + '_COMPLETE_END</p>'
        item = self.seed(items=[{'title': 'Newsletter', 'body': body}])[0]
        self.assertNotIn('body', item)
        self.assertIsInstance(item['_body_ref'], BodyReference)
        self.assertEqual(self.store.cache_stats()['misses'], 0)
        self.assertEqual(item_body(item), body)
        self.assertEqual(item_body(item), body)
        self.assertEqual(self.store.cache_stats()['misses'], 1)
        self.assertEqual(self.store.cache_stats()['hits'], 1)
        self.assertEqual(json.loads(self.connection.execute('SELECT data FROM items').fetchone()[0])['body'], body)
        self.assertEqual(dashboard.cached_items(self.connection, 'fixture')[0]['body'], body)
        self.assertNotIn('body', json.loads(self.connection.execute('SELECT summary FROM items').fetchone()[0]))

    def test_media_dedup_filters_and_virtual_views_do_not_load_any_body(self):
        for source in ('reddit', 'other'):
            self.seed(source, [{'title': 'Release', 'source': source, '_kind': 'feed',
                                'url': f'https://www.reddit.com/r/test/comments/{source}/post/',
                                'body': '<p>Own article</p><a href="https://example.com/release?utm_source=feed">original</a>'
                                        '<img src="https://example.com/preview.png">',
                                'published': '2026-10-11T00:00:00Z'}])
        sources = [{'id': source, 'title': source, 'type': 'rss',
                    '_items': dashboard.cached_items(self.connection, source, body_store=self.store)}
                   for source in ('reddit', 'other')]
        with mock.patch.object(item_content, 'html_details', side_effect=AssertionError('queue parsed HTML')):
            for source in sources:
                dashboard.apply_source_filters(source)
            for view, _ in dashboard.VIRTUAL_VIEWS:
                dashboard.view_items(view, sources, now=1791676800)
            grouped = dashboard.view_items('media', sources)
            self.assertEqual(len(grouped), 1)
            self.assertEqual(grouped[0]['_dedupe_count'], '2')
            self.assertEqual(grouped[0]['url'], sources[0]['_items'][0]['url'])
            self.assertEqual(dashboard.story_url(grouped[0]), 'https://example.com/release')
            self.assertEqual(dashboard.item_images(grouped[0]), ['https://example.com/preview.png'])
            dashboard.selected_item_index(grouped, sources[1]['_items'][0])
        self.assertEqual(self.store.cache_stats()['misses'], 0)

    def test_warm_queue_loading_selects_only_metadata_and_does_not_parse_html(self):
        self.seed()
        statements = []
        self.connection.set_trace_callback(statements.append)
        with mock.patch.object(item_content, 'html_details', side_effect=AssertionError('warm queue parsed HTML')):
            loaded = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)
        self.connection.set_trace_callback(None)
        self.assertEqual(len(loaded), 1)
        self.assertFalse(any('SELECT data FROM items' in statement for statement in statements))
        self.assertTrue(any('SELECT item_id, summary,' in statement for statement in statements))
        self.assertEqual(self.store.cache_stats()['misses'], 0)

    def test_original_schema_migration_preserves_json_order_flags_and_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.sqlite3'
            with contextlib.closing(sqlite3.connect(path)) as legacy:
                legacy.execute('CREATE TABLE items (source_id TEXT, item_id TEXT, position INTEGER, data TEXT, '
                               'read INTEGER, saved INTEGER, updated_at REAL, PRIMARY KEY(source_id, item_id))')
                originals = []
                for index in range(75):
                    payload = json.dumps({'title': str(index), 'body': f'<p>BODY_{index}_END</p>'})
                    originals.append((str(index), payload, index % 2, index % 3 == 0, 12345.0))
                    legacy.execute('INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?)',
                                   ('legacy', str(index), index, payload, index % 2, index % 3 == 0, 12345.0))
                legacy.commit()
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                store = BodyStore(connection)
                try:
                    loaded = dashboard.cached_items(connection, 'legacy', body_store=store)
                    self.assertEqual([row['title'] for row in loaded], [str(index) for index in range(75)])
                    self.assertEqual([item_body(row) for row in loaded], [f'<p>BODY_{index}_END</p>' for index in range(75)])
                    self.assertEqual(connection.execute('SELECT item_id, data, read, saved, updated_at FROM items ORDER BY position').fetchall(), originals)
                    self.assertEqual(connection.execute('SELECT count(*) FROM items WHERE summary_version = ?',
                                                        (dashboard.ITEM_SUMMARY_VERSION,)).fetchone()[0], 75)
                finally:
                    store.close()

    def test_summary_rebuild_is_atomic_and_keeps_hidden_records_ready_to_unhide(self):
        self.seed(items=[{'title': str(index), 'body': f'BODY_{index}'} for index in range(3)])
        with self.connection:
            self.connection.execute('UPDATE items SET summary = NULL, summary_version = 0')
            self.connection.execute('UPDATE items SET hidden = 1 WHERE position = 2')
        original_rows = self.connection.execute('SELECT data, read, saved, hidden, updated_at FROM items ORDER BY position').fetchall()
        original = dashboard.item_summary
        calls = []

        def fail(item):
            calls.append(item['title'])
            if len(calls) == 2:
                raise ValueError('controlled summary failure')
            return original(item)

        with mock.patch.object(item_cache, 'item_summary', fail):
            with self.assertRaisesRegex(ValueError, 'controlled summary failure'):
                dashboard.cached_items(self.connection, 'fixture', body_store=self.store)
        self.assertEqual(self.connection.execute('SELECT count(*) FROM items WHERE summary IS NOT NULL').fetchone()[0], 0)
        loaded = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)
        self.assertEqual([row['title'] for row in loaded], ['0', '1'])
        self.assertEqual(self.connection.execute('SELECT data, read, saved, hidden, updated_at FROM items ORDER BY position').fetchall(), original_rows)
        hidden = json.loads(self.connection.execute('SELECT summary FROM items WHERE hidden = 1').fetchone()[0])
        self.assertEqual(hidden['title'], '2')
        self.assertEqual(self.connection.execute('SELECT queue_version FROM items WHERE hidden = 1').fetchone()[0],
                         dashboard.queue_store.PROJECTION_VERSION)

    def test_same_url_and_same_clock_refresh_has_a_new_body_identity(self):
        base = {'title': 'Unchanged title', 'source': 'Fixture', 'url': 'https://example.com/same'}
        with mock.patch.object(dashboard.time, 'time', return_value=1791676800):
            first = self.seed(items=[{**base, 'body': 'FIRST_OWN_BODY'}])[0]
            uncached_first = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)[0]
            layout = dashboard.ReaderLayout()
            self.assertIn('FIRST_OWN_BODY', str(layout.render(first, [], 'post', 60)))
            dashboard.cache_items(self.connection, 'fixture', [{**base, 'body': 'SECOND_OWN_BODY'}], retain_days=30)
            second = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)[0]
            self.assertNotEqual(first['_body_ref'].digest, second['_body_ref'].digest)
            rendered = layout.render(second, [], 'post', 60)
            self.assertIn('SECOND_OWN_BODY', str(rendered))
            self.assertNotIn('FIRST_OWN_BODY', str(rendered))
            # A cached old snapshot is internally consistent, not a new body
            # attached to old metadata. An uncached old digest never substitutes.
            self.assertEqual(item_body(first), 'FIRST_OWN_BODY')
            other_store = BodyStore(self.connection)
            try:
                ref = uncached_first['_body_ref']
                stale = {**uncached_first, '_body_ref': BodyReference(other_store, ref.source_id, ref.item_id, ref.digest, ref.story_url)}
                self.assertIn('changed during refresh', item_body(stale))
                self.assertNotIn('SECOND_OWN_BODY', item_body(stale))
                with self.assertRaises(BodyUnavailable):
                    item_body(stale, strict=True)
            finally:
                other_store.close()

    def test_byte_and_count_bounds_do_not_truncate_or_admit_oversized_bodies(self):
        body = 'LARGE_START ' + 'newsletter ' * 30000 + ' LARGE_END'
        items = [{'title': str(index), 'body': f'BODY_{index}'} for index in range(8)] + [{'title': 'Large', 'body': body}]
        store = BodyStore(self.connection, max_bytes=1200, max_entries=2)
        try:
            self.seed(items=items)
            loaded = dashboard.cached_items(self.connection, 'fixture', body_store=store)
            for row in loaded:
                self.assertEqual(item_body(row), items[int(row['title'])]['body'] if row['title'] != 'Large' else body)
                stats = store.cache_stats()
                self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
                self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertGreater(store.cache_stats()['evictions'], 0)
            self.assertGreater(store.cache_stats()['oversized_or_disabled'], 0)
        finally:
            store.close()

    def test_oversized_active_reader_reads_disk_once_for_scroll_and_again_only_on_change(self):
        self.seed(items=[{'title': 'Large', 'body': 'FIRST_START ' + 'long ' * 30000 + ' FIRST_END'},
                         {'title': 'Next', 'body': 'SECOND_OWN_BODY'}])
        store = BodyStore(self.connection, max_bytes=1)
        try:
            first, second = dashboard.cached_items(self.connection, 'fixture', body_store=store)
            layout = dashboard.ReaderLayout()
            initial = layout.render(first, [], 'post', 60)
            for _ in range(60):
                self.assertIs(layout.render(first, [], 'post', 60), initial)
            self.assertIn('FIRST_END', str(initial))
            self.assertEqual(store.cache_stats()['misses'], 1)
            changed = layout.render(second, [], 'post', 60)
            self.assertIn('SECOND_OWN_BODY', str(changed))
            self.assertNotIn('FIRST_START', str(changed))
            self.assertEqual(store.cache_stats()['misses'], 2)
            layout.render(first, [], 'post', 60)
            self.assertEqual(store.cache_stats()['misses'], 3)
        finally:
            store.close()

    def test_saved_hidden_read_and_deduplicated_state_survive_refresh(self):
        first, second = self.seed(items=[{'title': 'First', 'url': 'https://example.com/one', 'body': 'ONE'},
                                        {'title': 'Second', 'url': 'https://example.com/two', 'body': 'TWO'}])
        dashboard.set_item_flag(self.connection, 'fixture', first, 'saved', True)
        dashboard.set_item_flag(self.connection, 'fixture', first, 'read', True)
        dashboard.set_item_flag(self.connection, 'fixture', second, 'hidden', True)
        dashboard.cache_items(self.connection, 'fixture', [{'title': 'New', 'body': 'NEW'}], retain_days=30)
        loaded = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)
        saved = next(row for row in loaded if row['title'] == 'First')
        self.assertEqual((saved['_read'], saved['_saved']), ('1', '1'))
        self.assertEqual(item_body(saved), 'ONE')
        self.assertNotIn('Second', [row['title'] for row in loaded])
        self.assertEqual(self.connection.execute('SELECT count(*) FROM items WHERE hidden = 1').fetchone()[0], 1)

    def test_projected_rows_can_be_re_cached_without_serializing_references_or_losing_bodies(self):
        rows = self.seed(items=[{'title': 'First', 'body': 'FULL_BODY_END'}])
        dashboard.cache_items(self.connection, 'fixture', rows)
        self.assertEqual(dashboard.cached_items(self.connection, 'fixture')[0]['body'], 'FULL_BODY_END')
        self.assertNotIn('_body_ref', json.loads(self.connection.execute('SELECT data FROM items').fetchone()[0]))

    def test_stale_projection_cannot_overwrite_current_original_body(self):
        base = {'title': 'Same', 'url': 'https://example.com/same'}
        stale = self.seed(items=[{**base, 'body': 'OLD_BODY'}])
        self.assertEqual(item_body(stale[0]), 'OLD_BODY')
        dashboard.cache_items(self.connection, 'fixture', [{**base, 'body': 'NEW_BODY'}])
        with self.assertRaises(BodyUnavailable):
            dashboard.cache_items(self.connection, 'fixture', stale)
        self.assertEqual(dashboard.cached_items(self.connection, 'fixture')[0]['body'], 'NEW_BODY')

    def test_projected_media_re_cache_keeps_original_item_identity_and_saved_flags(self):
        row = self.seed(items=[{'title': 'Video', 'url': 'https://example.com/video',
                                'body': '<a href="https://v.redd.it/example">video</a>'}])[0]
        stable_id = row['_item_id']
        dashboard.set_item_flag(self.connection, 'fixture', row, 'saved', True)
        dashboard.cache_items(self.connection, 'fixture', [row])
        reloaded = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)
        self.assertEqual(len(reloaded), 1)
        self.assertEqual((reloaded[0]['_item_id'], reloaded[0]['_saved']), (stable_id, '1'))

    def test_body_read_failure_recovers_with_fresh_reference_for_unchanged_content(self):
        row = self.seed()[0]
        original = self.connection.execute('SELECT data FROM items').fetchone()[0]
        with self.connection:
            self.connection.execute("UPDATE items SET data = 'invalid JSON'")
        layout = dashboard.ReaderLayout()
        self.assertIn('could not be read', str(layout.render(row, [], 'post', 60)))
        with self.connection:
            self.connection.execute('UPDATE items SET data = ?', (original,))
        repaired = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)[0]
        self.assertIn('FIRST_BODY', str(layout.render(repaired, [], 'post', 60)))
        self.assertNotIn('could not be read', str(layout.lines))

    def test_original_json_updates_invalidate_summary_without_changing_timestamp_or_flags(self):
        first = self.seed(items=[{'title': 'Old', '_kind': 'feed',
                                 'url': 'https://www.reddit.com/r/test/comments/same/post/',
                                 'body': '<a href="https://example.com/old">OLD_BODY</a>'}])[0]
        dashboard.set_item_flag(self.connection, 'fixture', first, 'saved', True)
        state = self.connection.execute('SELECT updated_at, read, saved, hidden FROM items').fetchone()
        replacement = {'title': 'New', '_kind': 'feed', 'url': first['url'],
                       'body': '<a href="https://example.com/new">NEW_BODY</a><img src="https://example.com/new.png">'}
        with self.connection:
            self.connection.execute('UPDATE items SET data = ?', (json.dumps(replacement),))
        self.assertEqual(self.connection.execute('SELECT summary, summary_version FROM items').fetchone(), (None, 0))
        updated = dashboard.cached_items(self.connection, 'fixture', body_store=self.store)[0]
        self.assertEqual(updated['title'], 'New')
        self.assertEqual(dashboard.story_url(updated), 'https://example.com/new')
        self.assertEqual(dashboard.item_images(updated), ['https://example.com/new.png'])
        self.assertIn('NEW_BODY', item_body(updated))
        self.assertNotIn('OLD_BODY', item_body(updated))
        self.assertEqual(self.connection.execute('SELECT updated_at, read, saved, hidden FROM items').fetchone(), state)

    def test_normal_content_write_keeps_complete_current_summary(self):
        base = {'title': 'Same', 'url': 'https://example.com/same'}
        self.seed(items=[{**base, 'body': 'OLD_BODY'}])
        dashboard.cache_items(self.connection, 'fixture', [{**base, 'body': 'NEW_BODY'}])
        summary, version = self.connection.execute('SELECT summary, summary_version FROM items').fetchone()
        self.assertEqual(version, dashboard.ITEM_SUMMARY_VERSION)
        self.assertEqual(json.loads(summary)['_body_digest'], body_digest('NEW_BODY'))

    def test_missing_invalid_closed_body_and_foreign_store_fail_without_wrong_content(self):
        row = self.seed()[0]
        with self.connection:
            self.connection.execute("UPDATE items SET data = 'invalid JSON'")
        self.assertIn('could not be read', item_body(row))
        with self.connection:
            self.connection.execute('DELETE FROM items')
        self.assertIn('no longer available', item_body(row))
        self.store.close()
        self.assertIn('closed', item_body(row))
        with contextlib.closing(dashboard.open_cache(':memory:')) as other:
            with self.assertRaisesRegex(ValueError, 'current SQLite connection'):
                dashboard.cached_items(other, 'fixture', body_store=self.store)

    def test_fake_body_reference_does_not_override_user_body_or_canonical_url(self):
        item = {'body': 'OWN_BODY', '_body_ref': 'untrusted string', '_story_url': 'https://wrong.example',
                'url': 'https://example.com/original'}
        self.assertEqual(item_body(item), 'OWN_BODY')
        self.assertEqual(dashboard.story_url(item), 'https://example.com/original')
        self.assertNotEqual(body_digest('a'), body_digest('b'))
        self.assertEqual(len(body_digest('\ud800')), 64)

    def test_closed_session_releases_body_cache_and_connection_reference(self):
        self.seed()
        store = BodyStore(self.connection)
        row = dashboard.cached_items(self.connection, 'fixture', body_store=store)[0]
        item_body(row)
        self.assertGreater(store.cache_stats()['estimated_bytes'], 0)
        store.close()
        self.assertEqual(store.cache_stats()['estimated_bytes'], 0)
        self.assertIsNone(store.connection)
        reference = weakref.ref(store)
        row = None
        store = None
        gc.collect()
        self.assertIsNone(reference())

    def test_projected_reader_matches_eager_draw_cells_and_action_positions(self):
        projected = self.seed()[0]
        eager = dashboard.cached_items(self.connection, 'fixture')[0]
        for width in (96, 180):
            before, after = GridWindow(width), GridWindow(width)
            for item, window in ((eager, before), (projected, after)):
                source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [item]}
                with mock.patch.multiple(dashboard.curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(window, [source], 0, [item], 0, 0, 'Fixture', 'preview', 'post', [], 1,
                                   reader_layout=dashboard.ReaderLayout())
            self.assertEqual(before.cells, after.cells)
            self.assertIn('[ OPEN ORIGINAL ]', after.line(after.height-3))
            self.assertIn('[ COPY LINK ]', after.line(after.height-3))


class ActiveSearchTests(unittest.TestCase):
    def test_replaced_same_text_item_uses_current_link_and_state_not_previous_object(self):
        results = dashboard.SearchResults()
        first = {'title': 'Same', 'body': 'matching body', 'url': 'https://example.com/old'}
        second = {**first, 'url': 'https://example.com/new'}
        self.assertIs(results.search([first], 'matching')[0], first)
        self.assertIs(results.search([second], 'matching')[0], second)
        refreshed = {**second, '_read': '1'}
        self.assertIs(results.search([refreshed], 'matching')[0], refreshed)

    def test_full_body_search_is_cached_during_navigation_but_invalidates_content_and_visibility(self):
        results = dashboard.SearchResults()
        items = [{'title': 'First', 'body': '<p>Uncommon late body needle</p>', '_read': '0', '_saved': '0'},
                 {'title': 'Second', 'body': 'Other', '_read': '0', '_saved': '0'}]
        with mock.patch.object(dashboard, 'search_items', wraps=dashboard.search_items) as searches:
            found = results.search(items, 'late needle')
            self.assertEqual(found, [items[0]])
            for _ in range(30):
                self.assertIs(results.search(items, 'late needle'), found)
            items[0]['_read'] = '1'
            self.assertIs(results.search(items, 'late needle'), found)
            self.assertEqual(searches.call_count, 1)
            items[1]['body'] = 'late needle'
            self.assertEqual(results.search(items, 'late needle'), items)
            items[0]['_hidden'] = '1'
            self.assertEqual(results.search(items, 'late needle'), [items[1]])
            self.assertEqual(results.search(items, 'other'), [])
        results.search(items, '')
        self.assertIsNone(results.key)
        self.assertEqual(results.items, [])

    def test_search_scans_each_body_once_per_query_and_preserves_saved_filter_exception(self):
        items = [{'title': 'Filtered', 'body': 'alpha beta gamma', '_filter_reason': 'rule'},
                 {'title': 'Visible', 'body': 'alpha beta gamma'}]
        results = dashboard.SearchResults()
        with mock.patch.object(dashboard, 'html_to_text', wraps=dashboard.html_to_text) as parsed:
            self.assertEqual(results.search(items, 'alpha beta gamma'), [items[1]])
            self.assertEqual(parsed.call_count, 1)
            items[0]['_saved'] = '1'
            self.assertEqual(results.search(items, 'alpha beta gamma'), items)
            self.assertEqual(parsed.call_count, 3)
            self.assertEqual(results.search(items, 'alpha beta gamma', True), items)

    def test_projected_search_finds_full_tail_without_repeated_disk_reads_on_scroll(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, 'fixture', [{'title': str(index), 'body': 'body ' * 200 + f'TAIL_{index}'}
                                                          for index in range(80)])
            store = BodyStore(connection, max_bytes=1)
            try:
                items = dashboard.cached_items(connection, 'fixture', body_store=store)
                results = dashboard.SearchResults()
                found = results.search(items, 'TAIL_73')
                self.assertEqual([row['title'] for row in found], ['73'])
                self.assertEqual(store.cache_stats()['misses'], 80)
                for _ in range(30):
                    self.assertIs(results.search(items, 'TAIL_73'), found)
                self.assertEqual(store.cache_stats()['misses'], 80)
            finally:
                store.close()


class ArchivedBodyTerminalTests(unittest.TestCase):
    def test_real_pty_full_body_search_scans_once_and_clears_on_exit_from_query(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'search.json'
            fixture.write_text(json.dumps([
                {'title': f'Story {index:03}', 'body': f'OWN_BODY_{index:03} FULL_TAIL_{index:03}'}
                for index in range(80)
            ]))
            bootstrap = (
                'import dashboard, json\n'
                'stats = {"query_scans": 0, "active_queries_cleared": 0}\n'
                'original_search, original_clear = dashboard.archive_search.scan_batches, dashboard.ArchiveSearch.clear\n'
                'def search(job, extract_text):\n'
                '    stats["query_scans"] += 1\n'
                '    return original_search(job, extract_text)\n'
                'def clear(self):\n'
                '    if self.key is not None:\n        stats["active_queries_cleared"] += 1\n'
                '    original_clear(self)\n'
                'dashboard.archive_search.scan_batches, dashboard.ArchiveSearch.clear = search, clear\n'
                'dashboard.main()\nprint("SEARCH_SESSION=" + json.dumps(stats))\n'
            )
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_BODY_000')
                terminal.select_source('json')
                terminal.write(b'\t/FULL_TAIL_050\n')
                terminal.read_until(b'OWN_BODY_050')
                terminal.write(b'\x1b[C' + b'\x1b[B' * 30 + b'\x1b[A' * 30)
                terminal.write(b'/\n')
                terminal.read_until(b'Search cleared.')
                terminal.write(b'q')
                terminal.read_until(b'SEARCH_SESSION=')
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b'SEARCH_SESSION=', 1)[1].splitlines()[0])
                self.assertEqual(stats['query_scans'], 1)
                self.assertEqual(stats['active_queries_cleared'], 1)

    def test_real_pty_oversized_scroll_navigation_and_save_keep_own_body(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'synthetic.json'
            fixture.write_text(json.dumps([
                {'title': 'OVERSIZED_ARCHIVE_FIRST', 'body': 'FIRST_START ' + 'content ' * 2000 + ' FIRST_END'},
                {'title': 'NEXT_ARCHIVE_SECOND', 'body': 'SECOND_OWN_BODY'},
            ]))
            bootstrap = (
                'import dashboard, json\n'
                'counts = {}\n'
                'original_init, original_load = dashboard.BodyStore.__init__, dashboard.BodyStore._load\n'
                'def init(self, connection, **kwargs):\n    original_init(self, connection, max_bytes=1)\n'
                'def load(self, source, identity, digest):\n'
                '    counts[identity] = counts.get(identity, 0) + 1\n'
                '    return original_load(self, source, identity, digest)\n'
                'dashboard.BodyStore.__init__, dashboard.BodyStore._load = init, load\n'
                'dashboard.main()\nprint("BODY_READ_COUNTS=" + json.dumps(counts))\n'
            )
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OVERSIZED_ARCHIVE_FIRST')
                terminal.select_source('json')
                terminal.write(b'\t\x1b[C' + b'\x1b[<65;145;14M' * 30 + b'\x1b[<64;145;14M' * 30)
                terminal.write(b'\x1b[D\x1b[B')
                terminal.read_until(b'SECOND_OWN_BODY')
                terminal.write(b's')
                terminal.read_until(b'Saved.')
                terminal.write(b'q')
                terminal.read_until(b'BODY_READ_COUNTS=')
                self.assertEqual(terminal.wait(), 0)
                counts = json.loads(terminal.output.split(b'BODY_READ_COUNTS=', 1)[1].splitlines()[0])
                self.assertEqual(sorted(counts.values()), [1, 1])


if __name__ == '__main__':
    unittest.main()
