"""Author-rule badge deltas use complete groups, not unrelated archive bodies."""
from dataclasses import replace
import contextlib
import curses
import gc
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import weakref

import author_mutes
from author_panel import AuthorPanel
import dashboard
from item_store import BodyStore
import queue_store
import source_groups
from test_dashboard import GridWindow
from test_date_migration import legacy_cache, ORIGINAL_FIELDS

NOW = 1791676800


def post(title, url='', **values):
    return {'title': title, 'url': url, 'author': '/u/Repeat',
            'published': '2026-10-11T00:00:00Z', 'body': title + '_OWN_END', **values}


class AuthorCountTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'reddit', 'title': 'Reddit fixture', 'type': 'rss',
             'url': 'https://www.reddit.com/r/fixture/.rss', 'group': 'Daily brief',
             'exclude_title_terms': '["meme"]', 'exclude_categories': '["hide-me"]',
             'exclude_authors': '["configured"]'},
            {'id': 'news', 'title': 'News', 'type': 'rss', 'group': 'Daily brief',
             'exclude_title_terms': '["unrelated term"]'},
            {'id': 'finance', 'title': 'Finance', 'type': 'rss', 'group': 'Business & finance'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail', 'group': ''},
            {'id': 'local', 'title': 'Local', 'type': 'local', 'group': ''},
        ]
        self.seed('reddit', [
            post('Shared', 'https://fixture.invalid/shared'),
            post('Same-source copy', 'https://fixture.invalid/shared?utm_source=copy', author='/u/Other'),
            post('Only target', 'https://fixture.invalid/target', video='https://fixture.invalid/video'),
            post('No canonical link', published=''),
            post('Saved exception', 'https://fixture.invalid/saved'),
            post('Hidden target', 'https://fixture.invalid/hidden'),
            post('Read target', 'https://fixture.invalid/read', image='https://fixture.invalid/image.png'),
            post('Meme target'), post('Category target', categories='["hide-me"]'),
            post('Day target', published='2026-10-10'),
            post('Old target', published='2026-09-01T00:00:00Z'),
            post('Already configured', author='/u/Configured'),
        ])
        self.seed('news', [post('News sibling', 'https://fixture.invalid/shared', author='Publisher'),
                           post('Saved sibling', 'https://fixture.invalid/saved', author='Publisher')] +
                  [post(f'UNRELATED_NEWS_{index}', f'https://fixture.invalid/news/{index}', author='Publisher')
                   for index in range(50)])
        self.seed('finance', [post('Finance sibling', 'https://fixture.invalid/target', author='Publisher')])
        self.seed('mail', [post('Mail sibling', 'https://fixture.invalid/read', author='Sender'),
                           post('Hidden sibling', 'https://fixture.invalid/hidden', author='Sender')])
        self.seed('local', [post('Local sibling', 'https://fixture.invalid/shared', author='Local')])
        self.seed('unconfigured', [post('Unconfigured sibling', 'https://fixture.invalid/shared')])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='reddit' AND position=4")
            self.connection.execute("UPDATE items SET hidden=1 WHERE source_id='reddit' AND position=5")
            self.connection.execute("UPDATE items SET read=1 WHERE (source_id='reddit' AND position IN (0,6)) "
                                    "OR source_id='finance'")
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def seed(self, identity, items):
        with mock.patch.object(dashboard.time, 'time', return_value=NOW):
            dashboard.cache_items(self.connection, identity, items, 30)

    def oracle(self):
        sources = []
        physical = {}
        for original in self.sources:
            source = {**original, '_items': dashboard.cached_items(self.connection, original['id'], body_store=self.bodies)}
            dashboard.apply_source_filters(source)
            sources.append(source)
            if source['_items']:
                rows = dashboard.deduplicate_items(dashboard.search_items(source['_items'], '', self.store.include_filtered))
                physical[source['id']] = (len(source['_items']), len(rows),
                    sum(row.get('_read') != '1' for row in rows), int(source['_filtered_count']))
        views = [view for view, _ in dashboard.VIRTUAL_VIEWS if view != 'health']
        views += [view for view, _ in source_groups.update_views(sources)]
        views += [view for view, _, _ in source_groups.topics(sources)]
        combined = {}
        for view in views:
            rows = dashboard.view_items(view, sources, now=NOW, include_filtered=self.store.include_filtered)
            combined[view] = len(rows), sum(row.get('_read') != '1' for row in rows)
        return physical, combined

    def change(self, muted, snapshot=None):
        if snapshot is None:
            snapshot = self.store.author_snapshot('reddit', '/u/REPEAT')
        author_mutes.set_muted(self.connection, self.sources[0], 'u/repeat', muted)
        self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
        return snapshot

    def test_mute_and_undo_match_all_list_badges_with_duplicate_flags_dates_topics_and_saved_exceptions(self):
        before = self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall()
        health = self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall()
        for include in (False, True):
            self.store.set_include_filtered(include)
            self.store.counts()
            for muted in (True, False):
                with self.subTest(include=include, muted=muted):
                    snapshot = self.change(muted)
                    self.assertIsNotNone(snapshot.delta)
                    self.assertEqual(self.store.counts(), self.oracle())
                    self.assertEqual(self.store.counts(), self.store._count_values())
                    rows = self.store.rows(source_id='reddit')
                    self.assertIn('Saved exception', [row['title'] for row in rows])
                    self.assertNotIn('Hidden target', [row['title'] for row in rows])
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall(), health)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_both_directions_and_noop_reuse_counts_without_unrestricted_recounts(self):
        self.store.counts()
        with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as count:
            for muted in (True, True, False, False):
                self.assertIsNotNone(self.change(muted).delta)
                self.store.counts()
            self.assertEqual(count.call_count, 8)
            self.assertTrue(all(call.args[0].startswith(' AND i.rowid IN') for call in count.call_args_list))

    def test_scoped_counts_use_author_story_and_rowid_indexes_without_content_reads(self):
        self.store.counts()
        statements, calls = [], []
        previous = queue_store.filter_expression
        def counted(settings):
            expression, arguments = previous(settings)
            return expression.replace('instr(', 'counted_instr('), arguments
        def instrument(haystack, needle):
            calls.append(haystack)
            return haystack.find(needle) + 1
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.create_function('counted_instr', 2, instrument)
        self.connection.set_trace_callback(statements.append)
        self.connection.set_authorizer(authorize)
        try:
            with mock.patch.object(queue_store, 'filter_expression', side_effect=counted), \
                    mock.patch.object(self.bodies, 'read', side_effect=AssertionError('body read')):
                self.change(True)
                self.store.counts()
        finally:
            self.connection.set_trace_callback(None)
            self.connection.set_authorizer(None)
        self.assertFalse(any('unrelated_news_' in value for value in calls))
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)
        plans = []
        for sql in statements:
            if 'i.rowid IN' in sql:
                with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN ' + sql)) as cursor:
                    plans.extend(row[-1] for row in cursor)
        self.assertTrue(any('items_author_filter' in row for row in plans), plans)
        self.assertTrue(any('items_queue_story' in row for row in plans), plans)
        self.assertTrue(any('INTEGER PRIMARY KEY' in row for row in plans), plans)

    def test_snapshot_owns_no_decoded_bodies_or_story_key_list_and_excludes_unconfigured_siblings(self):
        self.store.counts()
        snapshot = self.store.author_snapshot('reddit', 'repeat')
        self.assertEqual(snapshot.author, 'repeat')
        self.assertEqual(len(snapshot.delta.arguments), 5)
        self.assertNotIn('fixture.invalid', repr(snapshot.delta.arguments))
        physical, _ = snapshot.delta.counts
        self.assertNotIn('unconfigured', physical)
        # The saved-only canonical link cannot change membership under an author rule.
        self.assertEqual(physical['news'][0], 1)

    def test_cold_counts_and_unknown_source_or_empty_author_do_not_run_scoped_queries(self):
        with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as count:
            self.assertIsNone(self.store.author_snapshot('reddit', 'repeat').delta)
            self.assertEqual(count.call_count, 0)
        self.store.counts()
        for source, author in (('removed', 'repeat'), ('reddit', '')):
            with mock.patch.object(self.store, '_count_values') as count:
                self.assertIsNone(self.store.author_snapshot(source, author).delta)
                count.assert_not_called()

    def test_dominant_author_or_duplicate_fanout_keeps_full_recount_fallback(self):
        for sibling_scope in (True, False):
            with self.subTest(siblings=sibling_scope):
                with self.connection:
                    self.connection.execute("UPDATE items SET queue_story='https://fixture.invalid/shared' "
                                            "WHERE source_id='news'" if sibling_scope else
                                            "UPDATE items SET queue_author='repeat',saved=0 WHERE source_id='reddit'")
                    if not sibling_scope:
                        self.connection.execute("DELETE FROM items WHERE source_id != 'reddit'")
                self.store.invalidate()
                self.store.counts()
                self.assertIsNone(self.store.author_snapshot('reddit', 'repeat').delta)

    def test_expired_author_with_no_posts_is_a_valid_zero_delta(self):
        self.store.counts()
        before = self.store.counts()
        snapshot = self.store.author_snapshot('reddit', 'expired')
        self.assertIsNotNone(snapshot.delta)
        author_mutes.set_muted(self.connection, self.sources[0], 'expired', True)
        self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
        self.assertEqual(self.store.counts(), before)

    def test_rank_offsets_and_equivalent_normalized_rule_forms_preserve_count_delta(self):
        self.store.counts()
        snapshot = self.store.author_snapshot('reddit', 'repeat')
        settings = tuple(replace(policy, rank=policy.rank+7,
            authors=('/u/CONFIGURED', 'u/REPEAT', 'repeat') if policy.identity == 'reddit' else policy.authors)
                         for policy in self.store.settings)
        with mock.patch.object(self.store, '_count_values', wraps=self.store._count_values) as count:
            self.store.authors_changed(snapshot, settings)
            self.assertEqual(self.store.counts(), self.store._count_values())
            self.assertTrue(count.call_args_list[0].args[0])
        self.assertEqual(self.store.settings, settings)

    def test_other_policy_changes_reject_an_incomplete_delta(self):
        variants = (
            lambda values: (replace(values[0], authors=values[0].authors+('repeat', 'other')), *values[1:]),
            lambda values: (replace(values[0], titles=('changed',)), *values[1:]),
            lambda values: (replace(values[0], group='different'), *values[1:]),
            lambda values: (values[0], replace(values[1], authors=('publisher',)), *values[2:]),
            lambda values: values[:-1],
        )
        for variant in variants:
            with self.subTest(variant=variant):
                self.store.settings = queue_store.policies(self.sources, dashboard.filter_values)
                self.store.invalidate()
                self.store.counts()
                snapshot = self.store.author_snapshot('reddit', 'repeat')
                self.store.authors_changed(snapshot, variant(self.store.settings))
                self.assertIsNone(self.store._counts)
                self.assertEqual(self.store.counts(), self.store._count_values())

    def test_stale_generations_clock_or_unexpected_writes_cannot_reuse_counts(self):
        for stale in ('generation', 'clock', 'writes', 'settings'):
            with self.subTest(stale=stale):
                self.store.settings = queue_store.policies(self.sources, dashboard.filter_values)
                self.store.invalidate()
                self.store.counts()
                snapshot = self.store.author_snapshot('reddit', 'repeat')
                if stale == 'generation':
                    self.store.set_include_filtered(not self.store.include_filtered)
                elif stale == 'clock':
                    self.store.tick(NOW + 3 * 86400)
                elif stale == 'writes':
                    with self.connection:
                        self.connection.execute('UPDATE items SET read=1-read WHERE source_id="news"')
                else:
                    self.store.settings = (replace(self.store.settings[0], titles=()), *self.store.settings[1:])
                self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
                self.assertIsNone(self.store._counts)
                self.assertEqual(self.store.counts(), self.store._count_values())

    def test_failed_after_count_discards_pages_and_badges_but_not_committed_preferences(self):
        self.store.counts()
        self.store.rows(source_id='reddit')[0]
        snapshot = self.store.author_snapshot('reddit', 'repeat')
        author_mutes.set_muted(self.connection, self.sources[0], 'repeat', True)
        with mock.patch.object(self.store, '_count_values', side_effect=sqlite3.OperationalError('fixture')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.authors_changed(snapshot, queue_store.policies(self.sources, dashboard.filter_values))
        self.assertIsNone(self.store._counts)
        self.assertEqual(self.store.cache_stats()['entries'], 0)
        self.assertEqual(author_mutes.read(self.connection, self.sources[0]), ('repeat',))
        self.assertEqual(self.store.counts(), self.oracle())
        self.assertNotIn('Only target', [row['title'] for row in self.store.rows(source_id='reddit')])

    def test_consumed_snapshots_are_released_and_pages_stay_bounded_over_finite_cycles(self):
        self.store.counts()
        for cycle in range(50):
            snapshot = self.change(cycle % 2 == 0)
            reference = weakref.ref(snapshot)
            self.store.rows(source_id='reddit')[0]
            del snapshot
            self.assertIsNone(reference())
            stats = self.store.cache_stats()
            self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
        gc.collect()
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(self.store.counts(), self.oracle())


class AuthorCountMigrationTests(unittest.TestCase):
    def test_new_index_preserves_legacy_data_flags_health_and_other_indexes_on_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.sqlite3'
            legacy_cache(path, [post('Saved'), post('Visible'), post('Hidden')])
            with contextlib.closing(sqlite3.connect(path)) as connection:
                before = connection.execute(f'SELECT {ORIGINAL_FIELDS} FROM items ORDER BY item_id').fetchall()
                health_columns = ','.join(row[1] for row in connection.execute('PRAGMA table_info(source_state)'))
                health = connection.execute('SELECT ' + health_columns + ' FROM source_state').fetchall()
                custom = connection.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone()
            definitions = []
            for _ in range(2):
                with contextlib.closing(dashboard.open_cache(path)) as connection:
                    definitions.append(connection.execute("SELECT sql FROM sqlite_master WHERE name='items_author_filter'").fetchone())
                    self.assertEqual(connection.execute(f'SELECT {ORIGINAL_FIELDS} FROM items ORDER BY item_id').fetchall(), before)
                    self.assertEqual(connection.execute('SELECT ' + health_columns + ' FROM source_state').fetchall(), health)
                    self.assertEqual(connection.execute("SELECT sql FROM sqlite_master WHERE name='custom_keep'").fetchone(), custom)
            self.assertEqual(definitions[0], definitions[1])
            self.assertIn('source_id, queue_author, queue_story', definitions[0][0])
            self.assertIn('saved = 0', definitions[0][0])

    def test_unknown_reserved_index_aborts_without_replacement_partial_migration_or_connection_leak(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.sqlite3'
            legacy_cache(path, [post('Saved'), post('Hidden')])
            with contextlib.closing(sqlite3.connect(path)) as connection, connection:
                connection.execute('CREATE INDEX items_author_filter ON items (saved)')
                schema = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall()
                records = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            actual = sqlite3.connect(path)
            with mock.patch.object(dashboard.sqlite3, 'connect', return_value=actual):
                with self.assertRaisesRegex(ValueError, 'unknown definition'):
                    dashboard.open_cache(path)
            with self.assertRaises(sqlite3.ProgrammingError):
                actual.execute('SELECT 1')
            with contextlib.closing(sqlite3.connect(path)) as connection:
                self.assertEqual(connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY name').fetchall(), schema)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), records)


class AuthorCountInputTests(unittest.TestCase):
    def exercise(self, failure=''):
        sources = [{'id': identity, 'title': identity, 'type': 'rss', 'group': '',
                    'url': f'https://www.reddit.com/r/{identity}/.rss'} for identity in ('reddit', 'other')]
        captures, queries, workers = [], [], []
        keys = iter((ord('a'), 13, 13, 27, 9, curses.KEY_DOWN, ord('q')))

        class IdleWorker:
            def __init__(self, **options):
                self.pending, self.closed, self.on_close = set(), False, options.get('on_close')
                self.threads = []
                workers.append(self)
            def submit(self, *args, **kwargs): return False
            def poll(self, *args, **kwargs): return []
            def close(self):
                if not self.closed:
                    self.closed = True
                    if self.on_close:
                        self.on_close()

        class InputWindow(GridWindow):
            def __init__(self): super().__init__(180, 40)
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def refresh(self): captures.append('\n'.join(self.line(row) for row in range(self.height)))
            def getch(self): raise AssertionError('Use decoded input events in this controller test')

        with tempfile.TemporaryDirectory() as directory, \
                contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
                contextlib.closing(BodyStore(connection)) as bodies, contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(dashboard.time, 'time', return_value=NOW))
            stack.enter_context(mock.patch.object(dashboard.time, 'monotonic', return_value=100))
            dashboard.cache_items(connection, 'reddit', [post('Target'), post('Other author', author='/u/other')])
            dashboard.cache_items(connection, 'other', [post(f'Unrelated {index}', author='/u/other') for index in range(30)])
            flags = connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()
            with contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                original = store._count_values
                def count(restriction='', arguments=()):
                    queries.append(restriction)
                    targeted = len([value for value in queries if value])
                    if restriction and ((failure == 'before' and targeted == 1) or
                                        (failure == 'after' and targeted == 2)):
                        raise sqlite3.OperationalError('PRIVATE_COUNT_DETAILS')
                    return original(restriction, arguments)
                stack.enter_context(mock.patch.object(store, '_count_values', side_effect=count))
                stack.enter_context(mock.patch.object(dashboard, 'BackgroundWorker', IdleWorker))
                stack.enter_context(mock.patch.object(dashboard.InputReader, 'read', side_effect=lambda *args: next(keys)))
                stack.enter_context(mock.patch.object(dashboard, 'InlineImage'))
                stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
                stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
                for name in ('ACS_HLINE', 'ACS_VLINE'):
                    stack.enter_context(mock.patch.object(curses, name, 0, create=True))
                for source in sources:
                    source['_items'] = store.rows(source_id=source['id'], raw=True)
                    source['_display_items'] = store.rows(source_id=source['id'])
                sources.append({'id': '__health__', 'title': 'Health', 'type': 'combined', 'view': 'health', '_items': []})
                dashboard._run_ui(InputWindow(), sources, connection, 'Generated author counts', bodies, store)
                self.assertEqual(store.counts(), original())
                self.assertEqual(author_mutes.read(connection, sources[0]), ())
                # Leaving the opening item performs the existing automatic read action;
                # author controls themselves must not mark/save/hide any other row.
                target_id = dashboard.item_id('reddit', post('Target'))
                expected_flags = [(source, identity, 1 if source == 'reddit' and identity == target_id else read, saved, hidden)
                                  for source, identity, read, saved, hidden in flags]
                self.assertEqual(connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall(), expected_flags)
                self.assertTrue(all(worker.closed for worker in workers))
                rendered = '\n'.join(captures)
                self.assertIn('Unmute u/repeat', rendered)
                self.assertIn('Other author_OWN_END', rendered)
                self.assertNotIn('PRIVATE_COUNT_DETAILS', rendered)
                self.assertNotIn('Author filter not saved', rendered)
        dashboard.clear_content_caches()
        return queries

    def test_actual_input_loop_mute_undo_and_reader_navigation_reuse_warm_badges(self):
        self.assertEqual(self.exercise().count(''), 1)

    def test_failed_before_scope_count_still_commits_rule_and_recovers_full_counts(self):
        self.assertEqual(self.exercise('before').count(''), 2)

    def test_failed_after_scope_count_does_not_misreport_or_reapply_committed_rule(self):
        self.assertEqual(self.exercise('after').count(''), 2)


if __name__ == '__main__':
    unittest.main()
