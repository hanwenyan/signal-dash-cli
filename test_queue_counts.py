"""Queue badges must use one metadata projection without changing semantics."""

import contextlib
import unittest
from unittest import mock

import item_cache
import dashboard
import queue_store
from item_store import BodyStore


class QueueCountTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.connection.close)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'a', 'title': 'A', 'type': 'rss', 'exclude_title_terms': '["meme", "a%b_", "STRASSE"]',
             'exclude_authors': '["u/noise"]', 'exclude_categories': '["résumé"]'},
            {'id': 'b', 'title': 'B', 'type': 'rss', 'exclude_authors': '["u/noise"]'},
            {'id': 'mail', 'title': 'Mail', 'type': 'gmail'},
            {'id': 'local', 'title': 'Local', 'type': 'local'},
            {'id': 'empty', 'title': 'Empty', 'type': 'rss'},
        ]
        self.now = 1791676800

    def seed(self, identity, items):
        dashboard.cache_items(self.connection, identity, items, retain_days=30)

    def store(self, sources=None):
        store = dashboard.make_queue_store(self.connection, self.sources if sources is None else sources, self.bodies)
        self.addCleanup(store.close)
        store.tick(self.now)
        return store

    def oracle(self, include=False, story=None):
        sources = [{**source, '_items': dashboard.cached_items(self.connection, source['id'], body_store=self.bodies)}
                   for source in self.sources]
        physical = {}
        for source in sources:
            if story is not None:
                source['_items'] = [item for item in source['_items'] if dashboard.story_url(item) == story]
            dashboard.apply_source_filters(source)
            items = source['_items']
            if items:
                visible = dashboard.deduplicate_items(dashboard.search_items(items, '', include))
                physical[source['id']] = (len(items), len(visible), sum(item.get('_read') != '1' for item in visible),
                                          int(source['_filtered_count']))
        combined = {}
        views = list(dashboard.VIRTUAL_VIEWS)
        views.extend((view, label) for view, label, _ in dashboard.source_groups.topics(sources))
        views.extend(dashboard.source_groups.update_views(sources))
        for view, _ in views:
            if view != 'health':
                items = dashboard.view_items(view, sources, now=self.now, include_filtered=include)
                combined[view] = len(items), sum(item.get('_read') != '1' for item in items)
        return physical, combined

    def seed_mixed(self):
        for source in self.sources[:-1]:
            self.seed(source['id'], [
                {'title': title, 'source': source['title'], 'url': url, 'body': f"OWN_{source['id']}_{index}_END",
                 'published': date, 'author': author, 'categories': categories,
                 'image': 'https://fixture.invalid/pic.png' if index % 4 == 0 else '',
                 'video': 'https://fixture.invalid/video' if index % 7 == 0 else ''}
                for index, (title, url, date, author, categories) in enumerate([
                    ('Plain', 'https://fixture.invalid/shared', '2026-10-11T00:00:00Z', '', '[]'),
                    ('Meme', '', '', '', '[]'),
                    ('a%b_', 'https://fixture.invalid/saved', 'invalid', '', '[]'),
                    ('Straße', '', '1960-01-01T00:00:00Z', '', '[]'),
                    ('Author', '', '2026-10-10T23:00:00Z', '/u/Noise', '[]'),
                    ('Category', '', '2026-10-09T00:00:00Z', '', '["RÉSUMÉ"]'),
                    ('Within-source copy', 'https://fixture.invalid/shared?utm_source=test', '', '', '[]'),
                    ('Future', '', '2027-01-01T00:00:00Z', '', '{"not":"a list"}'),
                    ('Different author', '', '', '/u/Noise2', '["résumé elsewhere"]'),
                    ('No date', '', '', '', 'not JSON'),
                ])])
        self.seed('removed', [{'title': 'Removed source', 'body': 'REMOVED'}])
        with self.connection:
            self.connection.execute('UPDATE items SET read=(position%3=0), saved=(position%4=2), hidden=(position=8)')

    def test_full_recount_uses_one_statement_and_never_reads_original_content(self):
        self.seed_mixed()
        store = self.store()
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        def authorize(action, first, second, *_):
            if action == dashboard.sqlite3.SQLITE_READ and first == 'items' and second in {'data', 'summary'}:
                return dashboard.sqlite3.SQLITE_DENY
            return dashboard.sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        self.addCleanup(self.connection.set_authorizer, None)
        before = self.connection.total_changes
        store.counts()
        self.assertEqual(len(statements), 1)
        self.assertIn('eligible AS MATERIALIZED (SELECT source_id, group_key', statements[0])
        self.assertEqual(self.connection.total_changes, before)
        self.assertEqual(store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_literal_filters_run_once_per_candidate_not_once_per_badge(self):
        self.seed('a', [{'title': f'Plain {index}', 'body': f'OWN_{index}'} for index in range(20)])
        store = self.store()
        expected = self.oracle()
        calls = []
        def instrument(haystack, needle):
            calls.append((haystack, needle))
            return haystack.find(needle) + 1
        self.connection.create_function('counted_instr', 2, instrument)
        previous = queue_store.filter_expression
        def counted(settings):
            expression, arguments = previous(settings)
            return expression.replace('instr(', 'counted_instr('), arguments
        with mock.patch.object(queue_store, 'filter_expression', side_effect=counted):
            self.assertEqual(store.counts(), expected)
        self.assertEqual(len(calls), 20 * 3)

    def test_all_badges_match_list_oracle_with_partial_flags_dates_media_and_filter_exceptions(self):
        self.seed_mixed()
        store = self.store()
        for include in (False, True):
            with self.subTest(include=include):
                store.set_include_filtered(include)
                self.assertEqual(store.counts(), self.oracle(include))
                self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def seed_badge_matrix(self):
        groups = ('AI labs & APIs', 'Business & finance', "Reader's ? 日本語", '')
        dates = ('2026-10-11T00:00:00Z', '2026-10-10', '2026-10-09T23:59:59Z', '')
        for index, source in enumerate(self.sources[:-1]):
            source['group'] = groups[index]
            self.seed(source['id'], [
                {'title': ('Meme ' if mask & 1 else 'Post ') + str(mask),
                 'url': f'https://fixture.invalid/matrix/{mask % 5}' if mask % 7 else '',
                 'published': dates[(mask + index) % len(dates)], 'body': f'OWN_{index}_{mask}',
                 'image': 'https://fixture.invalid/pic.png' if mask % 3 == 0 else ''}
                for mask in range(32)])
        with self.connection:
            self.connection.execute('UPDATE items SET read=((position & 2) != 0), '
                                    'saved=((position & 4) != 0), hidden=((position & 8) != 0)')

    def test_compact_counts_preserve_cross_view_duplicate_flags_and_day_precision(self):
        self.seed_badge_matrix()
        store = self.store()
        for include in (False, True):
            store.set_include_filtered(include)
            for advance in (0, 1, 86400):
                with self.subTest(include=include, advance=advance):
                    self.now += advance
                    store.tick(self.now)
                    store.invalidate()
                    self.assertEqual(store.counts(), self.oracle(include))
        self.assertEqual(store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_compact_counts_and_targeted_flag_deltas_preserve_topic_and_update_badges(self):
        self.seed_badge_matrix()
        store = self.store()
        item = store.rows(source_id='a', raw=True)[0]
        for include in (False, True):
            store.set_include_filtered(include)
            store.counts()
            for flag in ('saved', 'read', 'hidden'):
                for value in (True, False):
                    with self.subTest(include=include, flag=flag, value=value):
                        snapshot = store.flag_snapshot(item)
                        dashboard.set_item_flag(self.connection, 'a', item, flag, value)
                        store.flags_changed(snapshot, flag=flag)
                        self.assertEqual(store.counts(), self.oracle(include))

    def test_compact_counts_preserve_scoped_source_refresh_badges(self):
        self.seed_badge_matrix()
        store = self.store()
        for include in (False, True):
            store.set_include_filtered(include)
            store.counts()
            for source_id in ('a', 'b', 'mail', 'local'):
                with self.subTest(include=include, source=source_id):
                    self.refresh_with_delta(store, source_id, [
                        {'title': 'Meme refreshed', 'body': 'OWN_REFRESH_END',
                         'url': 'https://fixture.invalid/matrix/1', 'published': '2026-10-10'},
                        {'title': 'New dated post', 'body': 'OWN_NEW_END',
                         'url': 'https://fixture.invalid/new', 'published': '2026-10-11T00:00:00Z'}],
                        history=source_id not in {'mail', 'local'})
                    self.assertEqual(store.counts(), self.oracle(include))

    def test_two_read_members_never_become_an_unread_story(self):
        self.sources[0]['group'] = 'AI labs & APIs'
        self.seed('a', [{'title': f'Copy {index}', 'body': f'OWN_{index}',
                         'url': 'https://fixture.invalid/read-only', 'published': '2026-10-11'}
                        for index in range(2)])
        with self.connection:
            self.connection.execute('UPDATE items SET read = 1')
        actual = self.store().counts()
        self.assertEqual(actual, self.oracle())
        self.assertEqual(actual[0]['a'], (2, 1, 0, 0))
        self.assertEqual(actual[1]['topic:ai labs & apis'], (1, 0))
        self.assertEqual(actual[1]['ai-updates'], (0, 0))

    def test_count_fence_retains_only_compact_membership_metadata(self):
        self.seed_badge_matrix()
        store = self.store()
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            store.counts()
        finally:
            self.connection.set_trace_callback(None)
        self.assertEqual(len(statements), 1)
        prefix = statements[0].split(', physical AS (', 1)[0]
        with contextlib.closing(self.connection.execute(prefix + ' SELECT * FROM eligible')) as cursor:
            self.assertEqual([column[0] for column in cursor.description], [
                'source_id', 'group_key', 'read', 'saved', 'excluded', 'recent', 'queue_media', 'is_mail', 'topic', 'finance_match', 'model_match'])
            for row in cursor:
                self.assertIn(row[4], (0, 1))
                self.assertIn(row[5], (0, 1))
                self.assertIn(row[9], (0, 1))
                self.assertIn(row[10], (0, 1))

    def test_nonbinary_legacy_saved_value_keeps_the_existing_filter_semantics(self):
        self.seed('a', [{'title': 'Meme', 'body': 'OWN_FILTERED_END', 'published': '2026-10-11'}])
        with self.connection:
            self.connection.execute('UPDATE items SET saved = 2')
        store = self.store()
        self.assertEqual(store.counts()[0]['a'], (1, 0, 0, 0))
        self.assertEqual(store.counts()[1]['today'], (0, 0))
        store.set_include_filtered(True)
        self.assertEqual(store.counts()[0]['a'], (1, 1, 1, 0))

    def test_targeted_story_recount_matches_oracle_and_preserves_indexed_scope(self):
        self.seed_mixed()
        store = self.store()
        story = dashboard.story_url({'url': 'https://fixture.invalid/shared'})
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        for include in (False, True):
            store.set_include_filtered(include)
            statements.clear()
            actual = store._count_values(' AND i.queue_story = ?', (story,))
            self.assertEqual(len(statements), 1)
            self.assertEqual(actual, self.oracle(include, story))
            statement = statements[0]
            self.assertLess(statement.index('AND i.queue_story ='), statement.index('eligible AS MATERIALIZED'))
            with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN ' + statement)) as cursor:
                self.assertTrue(any('items_queue_story' in row[-1] for row in cursor))

    def test_incremental_flags_publish_identical_badges_without_decoding_other_rows(self):
        self.seed_mixed()
        store = self.store()
        item = store.rows(source_id='a', raw=True)[1]
        for include in (False, True):
            store.set_include_filtered(include)
            store.counts()
            for flag, value in [('saved', True), ('read', True), ('read', False), ('saved', False), ('hidden', True), ('hidden', False)]:
                with self.subTest(include=include, flag=flag, value=value):
                    decoded = store.cache_stats()['decoded_rows']
                    snapshot = store.flag_snapshot(item)
                    dashboard.set_item_flag(self.connection, 'a', item, flag, value)
                    store.flags_changed(snapshot)
                    self.assertEqual(store.counts(), self.oracle(include))
                    self.assertEqual(store.cache_stats()['decoded_rows'], decoded)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_cached_counts_do_no_work_and_include_filtered_change_recounts_once(self):
        self.seed_mixed()
        store = self.store()
        before = store.counts()
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        self.assertIs(store.counts(), before)
        self.assertEqual(statements, [])
        store.set_include_filtered(True)
        after = store.counts()
        self.assertEqual(len(statements), 1)
        self.assertEqual(after, self.oracle(True))

    def test_empty_or_unconfigured_archives_keep_zero_virtual_counts(self):
        self.seed('removed', [{'title': 'Removed', 'body': 'ORIGINAL'}])
        expected = {}, {view: (0, 0) for view, _ in dashboard.VIRTUAL_VIEWS if view != 'health'}
        self.assertEqual(self.store().counts(), expected)
        self.assertEqual(self.store([]).counts(), expected)

    def test_interrupted_recount_can_retry_without_corrupting_flags_or_cache(self):
        self.seed_mixed()
        store = self.store()
        original = self.connection.execute('SELECT source_id,item_id,read,saved,hidden,data FROM items ORDER BY source_id,item_id').fetchall()
        self.connection.set_progress_handler(lambda: 1, 1)
        try:
            with self.assertRaisesRegex(dashboard.sqlite3.OperationalError, 'interrupted'):
                store.counts()
        finally:
            self.connection.set_progress_handler(None, 0)
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(self.connection.execute('SELECT source_id,item_id,read,saved,hidden,data FROM items ORDER BY source_id,item_id').fetchall(), original)

    def test_source_dispatch_keeps_bound_values_rule_priority_and_repeated_policy_semantics(self):
        self.seed('a', [{'title': 'Meme a%b_', 'author': '/u/Noise', 'body': 'ORIGINAL'}])
        settings = (
            queue_store.SourcePolicy('a', 0, False, False, (), ('u/noise',), ()),
            queue_store.SourcePolicy("other' ?", 1, False, False, ('meme',), (), ()),
            queue_store.SourcePolicy('a', 2, False, False, ('meme', 'a%b_'), (), ('résumé',)),
        )
        expression, arguments = queue_store.filter_expression(settings)
        self.assertEqual(arguments.count('a'), 1)
        self.assertNotIn("other' ?", expression)
        with contextlib.closing(self.connection.execute('SELECT ' + expression + ' FROM items i WHERE i.source_id = ?', arguments + ('a',))) as cursor:
            self.assertEqual(cursor.fetchone()[0], "Author matches 'u/noise'")

    def refresh_with_delta(self, store, source_id, items, *, history=True, retain_unread=True):
        prepared = dashboard.prepare_cache_items(source_id, items)
        snapshot = store.source_snapshot(source_id, prepared)
        dashboard.cache_items(self.connection, source_id, prepared, 30 if history else 0,
                              retain_unread=retain_unread)
        store.source_changed(snapshot)
        return snapshot

    def test_source_delta_matches_full_oracle_for_filters_flags_media_dates_and_duplicates(self):
        self.seed_mixed()
        store = self.store()
        for include in (False, True):
            store.set_include_filtered(include)
            store.counts()
            for identity in ('a', 'b', 'mail', 'local', 'empty'):
                with self.subTest(include=include, source=identity):
                    snapshot = self.refresh_with_delta(store, identity, [
                        {'title': 'Meme new', 'url': 'https://fixture.invalid/shared',
                         'body': 'OWN_FRESH_SHARED_END', 'published': '2026-10-11T00:00:00Z'},
                        {'title': 'Fresh media', 'url': 'https://fixture.invalid/saved',
                         'body': 'OWN_FRESH_MEDIA_END', 'image': 'https://fixture.invalid/fresh.png',
                         'published': '2026-10-09T00:00:00Z'},
                        {'title': 'Unknown date', 'body': f'OWN_FRESH_{identity}_END'}],
                        history=identity not in {'mail', 'local'})
                    self.assertIsNotNone(snapshot)
                    self.assertEqual(store.counts(), self.oracle(include))
        self.assertEqual(store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_removed_old_links_and_incoming_duplicate_links_recount_other_sources(self):
        self.seed('mail', [{'title': 'Old mail', 'url': 'https://fixture.invalid/old', 'body': 'OWN_OLD'}])
        self.seed('b', [{'title': 'Old sibling', 'url': 'https://fixture.invalid/old', 'body': 'OWN_OLD_SIBLING'},
                        {'title': 'Incoming sibling', 'url': 'https://fixture.invalid/new', 'body': 'OWN_NEW_SIBLING'}])
        with self.connection:
            self.connection.execute("UPDATE items SET read=1 WHERE source_id='mail' OR queue_story LIKE '%/new'")
        store = self.store()
        store.counts()
        snapshot = self.refresh_with_delta(store, 'mail', [
            {'title': 'New mail', 'url': 'https://fixture.invalid/new', 'body': 'OWN_NEW_MAIL'}], history=False)
        self.assertIn('https://fixture.invalid/old', snapshot.arguments[1])
        self.assertIn('https://fixture.invalid/new', snapshot.arguments[1])
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(store.counts()[1]['unread'], (2, 2))
        self.refresh_with_delta(store, 'mail', [], history=False)
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(store.counts()[1]['unread'], (1, 1))

    def test_source_delta_covers_expired_and_cap_pruning_but_preserves_protected_rows(self):
        for index in range(12):
            self.seed('a', [{'title': f'Old {index}', 'url': f'https://fixture.invalid/old/{index}',
                            'body': f'OWN_OLD_{index}_END'}])
        self.seed('b', [{'title': 'Sibling', 'url': 'https://fixture.invalid/old/0', 'body': 'OWN_SIBLING'}])
        with self.connection:
            self.connection.execute("UPDATE items SET read=1,updated_at=0 WHERE source_id='a'")
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='a' AND queue_story LIKE '%/0'")
            self.connection.execute("UPDATE items SET hidden=1 WHERE source_id='a' AND queue_story LIKE '%/1'")
        store = self.store()
        store.counts()
        self.refresh_with_delta(store, 'a', [{'title': 'Fresh', 'body': 'OWN_FRESH_COMPLETE_END'}])
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE source_id='a'").fetchone(), (3,))
        with self.connection:
            self.connection.execute("UPDATE items SET updated_at=? WHERE source_id='a'", (dashboard.time.time(),))
        store.invalidate()
        store.counts()
        with mock.patch.object(item_cache, 'MAX_RSS_HISTORY_ITEMS', 2):
            self.refresh_with_delta(store, 'a', [{'title': f'Read {index}', 'body': f'OWN_READ_{index}'}
                                               for index in range(5)], retain_unread=False)
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM items WHERE source_id='a'").fetchone(), (4,))

    def test_source_delta_uses_indexes_and_never_decodes_unrelated_rows_or_bodies(self):
        self.seed('a', [{'title': 'A', 'url': 'https://fixture.invalid/a', 'body': 'OWN_A_END'}])
        self.seed('b', [{'title': f'Unrelated {index}', 'url': f'https://fixture.invalid/b/{index}',
                        'body': f'UNRELATED_PRIVATE_BODY_{index}'} for index in range(80)])
        store = self.store()
        store.counts()
        prepared = dashboard.prepare_cache_items('a', [{'title': 'Fresh', 'body': 'OWN_FRESH_END'}])
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        def authorize(action, first, second, *_):
            if action == dashboard.sqlite3.SQLITE_READ and first == 'items' and second in {'data', 'summary'}:
                return dashboard.sqlite3.SQLITE_DENY
            return dashboard.sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            snapshot = store.source_snapshot('a', prepared)
        finally:
            self.connection.set_authorizer(None)
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        statements.clear()
        self.connection.set_authorizer(authorize)
        try:
            store.source_changed(snapshot)
            store.counts()
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(len(statements), 1)
        statement = statements[0]
        self.assertIn('i.rowid IN (SELECT rowid', statement)
        with contextlib.closing(self.connection.execute('EXPLAIN QUERY PLAN ' + statement)) as cursor:
            details = [row[-1] for row in cursor]
        self.assertTrue(any('items_source_position' in detail for detail in details))
        self.assertTrue(any('items_queue_story' in detail for detail in details))
        self.assertNotIn('UNRELATED_PRIVATE_BODY', repr(snapshot))
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_cold_or_unprepared_source_delta_falls_back_without_extra_queries(self):
        self.seed_mixed()
        store = self.store()
        prepared = dashboard.prepare_cache_items('a', [{'title': 'Fresh', 'body': 'OWN_FRESH_END'}])
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        self.assertIsNone(store.source_snapshot('a', prepared))
        self.assertEqual(statements, [])
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        store.source_changed(None)
        self.assertEqual(store.counts(), self.oracle())
        self.assertIsNone(store.source_snapshot('a', [{'title': 'Unprepared'}]))
        self.assertIsNone(store.source_snapshot('wrong', prepared))
        self.assertIsNone(store.source_snapshot('a', prepared.__class__('a', prepared.rows, prepared.newest_at,
                                                                     prepared.summary_version, 999)))

    def test_source_delta_invalidated_by_flag_or_clock_change_uses_full_recount(self):
        self.seed_mixed()
        store = self.store()
        prepared = dashboard.prepare_cache_items('a', [{'title': 'Fresh', 'body': 'OWN_FRESH_END'}])
        store.counts()
        for cause in ('flag', 'clock'):
            with self.subTest(cause=cause):
                snapshot = store.source_snapshot('a', prepared)
                if cause == 'flag':
                    item = store.rows(source_id='a', raw=True)[0]
                    flags = store.flag_snapshot(item)
                    dashboard.set_item_flag(self.connection, 'a', item, 'saved', True)
                    store.flags_changed(flags)
                else:
                    self.now += 24 * 3600
                    store.tick(self.now)
                dashboard.cache_items(self.connection, 'a', prepared, 30)
                store.source_changed(snapshot)
                self.assertEqual(store.counts(), self.oracle())

    def test_interrupted_source_recount_drops_stale_counts_and_recovers_without_rewrite(self):
        self.seed_mixed()
        store = self.store()
        store.counts()
        prepared = dashboard.prepare_cache_items('a', [{'title': 'Fresh', 'body': 'OWN_COMPLETE_FRESH_END'}])
        snapshot = store.source_snapshot('a', prepared)
        generation = store.content_generation
        dashboard.cache_items(self.connection, 'a', prepared, 30)
        changes = self.connection.total_changes
        self.connection.set_progress_handler(lambda: 1, 1)
        try:
            with self.assertRaisesRegex(dashboard.sqlite3.OperationalError, 'interrupted'):
                store.source_changed(snapshot)
        finally:
            self.connection.set_progress_handler(None, 0)
        self.assertIsNone(store._counts)
        self.assertGreater(store.content_generation, generation)
        self.assertEqual(store.counts(), self.oracle())
        self.assertEqual(self.connection.total_changes, changes)

    def test_source_count_delta_preserves_body_and_media_invalidation(self):
        self.seed('a', [{'title': 'Old', 'url': 'https://fixture.invalid/same', 'body': 'OWN_OLD_END'}])
        store = self.store()
        old = store.rows(source_id='a')[0]
        self.assertEqual(dashboard.item_body(old), 'OWN_OLD_END')
        generation = store.content_generation
        store.counts()
        self.refresh_with_delta(store, 'a', [{'title': 'New', 'url': 'https://fixture.invalid/same',
                                            'body': 'OWN_NEW_END', 'image': 'https://fixture.invalid/new.png'}])
        current = store.rows(source_id='a')[0]
        self.assertEqual(current['title'], 'New')
        self.assertEqual(dashboard.item_body(current), 'OWN_NEW_END')
        self.assertEqual(current['image'], 'https://fixture.invalid/new.png')
        self.assertEqual(store.content_generation, generation + 1)
        self.assertEqual(store.counts(), self.oracle())

    def test_source_link_keys_are_bound_even_with_quotes_and_non_ascii(self):
        identity = "a' ? 日本語"
        self.sources[0]['id'] = identity
        self.seed(identity, [{'title': 'Old', 'url': "https://fixture.invalid/a'quote", 'body': 'OWN_OLD_END'}])
        self.seed('b', [{'title': f'Neighbor {index}', 'body': f'OWN_NEIGHBOR_{index}'} for index in range(3)])
        store = self.store()
        store.counts()
        snapshot = self.refresh_with_delta(store, identity, [
            {'title': 'New', 'url': 'https://fixture.invalid/新しい', 'body': 'OWN_NEW_END'}], history=False)
        self.assertEqual(snapshot.arguments[0], identity)
        self.assertNotIn(identity, snapshot.restriction)
        self.assertEqual(store.counts(), self.oracle())

    def test_hiding_the_last_source_member_removes_zero_physical_counts(self):
        self.seed('a', [{'title': 'Only', 'body': 'OWN_ONLY_END'}])
        store = self.store()
        item = store.rows(source_id='a')[0]
        snapshot = store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'a', item, 'hidden', True)
        store.flags_changed(snapshot)
        self.assertEqual(store.counts(), self.oracle())
        self.assertNotIn('a', store.counts()[0])

    def test_dominant_source_or_large_incoming_snapshot_uses_single_full_recount(self):
        self.seed('a', [{'title': f'A {index}', 'body': f'OWN_A_{index}'} for index in range(8)])
        self.seed('b', [{'title': 'B', 'body': 'OWN_B'}])
        store = self.store()
        store.counts()
        statements = []
        self.connection.set_trace_callback(statements.append)
        self.addCleanup(self.connection.set_trace_callback, None)
        small = dashboard.prepare_cache_items('a', [{'title': 'New', 'body': 'OWN_NEW'}])
        self.assertIsNone(store.source_snapshot('a', small))
        self.assertEqual(statements, [])
        large = dashboard.prepare_cache_items('b', [{'title': f'New {index}', 'body': f'OWN_NEW_{index}'}
                                                   for index in range(8)])
        self.assertIsNone(store.source_snapshot('b', large))
        self.assertEqual(statements, [])
        dashboard.cache_items(self.connection, 'b', large, 30)
        store.source_changed(None)
        statements.clear()
        store.counts()
        self.assertEqual(len(statements), 1)
        self.assertEqual(store.counts(), self.oracle())


if __name__ == '__main__':
    unittest.main()
