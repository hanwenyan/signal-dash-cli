"""Source organization must not merge configuration, flags, or story bodies."""
import contextlib
import curses
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import queue_store
import queue_search
import source_groups
from item_store import BodyStore, item_body
from test_dashboard import GridWindow

NOW = 1791676800
SHARED = 'https://fixture.invalid/shared'


def physical_sources():
    return [
        {'id': 'a', 'title': 'News A', 'type': 'rss', 'url': 'https://fixture.invalid/a', 'group': 'Daily brief'},
        {'id': 'b', 'title': 'News B', 'type': 'rss', 'url': 'https://fixture.invalid/b', 'group': 'Daily brief'},
        {'id': 'c', 'title': 'Finance C', 'type': 'rss', 'url': 'https://fixture.invalid/c', 'group': 'Business & finance'},
        {'id': 'reddit', 'title': 'r/accelerate', 'type': 'rss', 'url': 'https://fixture.invalid/reddit', 'group': ''},
    ]


def post(title, url='', published='2026-10-11T00:00:00Z', **values):
    return {'title': title, 'url': url, 'published': published, 'body': title + '_OWN_END', **values}


class SourceGroupTests(unittest.TestCase):
    def test_catalog_inherits_only_group_for_matching_request_identity(self):
        catalog = physical_sources()
        configured = [{key: value for key, value in row.items() if key != 'group'} for row in catalog]
        configured[0].update(title='My renamed feed', refresh_minutes='60', exclude_title_terms='["noise"]')
        original = [row.copy() for row in configured]
        source_groups.assign_groups(configured, catalog)
        for before, after, reference in zip(original, configured, catalog):
            self.assertEqual({key: value for key, value in after.items() if key != 'group'}, before)
            self.assertEqual(after['group'], reference['group'])
        self.assertEqual(catalog, physical_sources())

    def test_identity_override_never_inherits_an_unrelated_topic(self):
        catalog = physical_sources()
        for field in ('type', 'url', 'provider', 'author', 'cik', 'forms', 'limit'):
            with self.subTest(field=field):
                source = {key: value for key, value in catalog[0].items() if key != 'group'}
                source[field] = 'changed'
                source_groups.assign_groups([source], catalog)
                self.assertEqual(source['group'], 'Other feeds')

    def test_explicit_group_or_empty_group_takes_precedence(self):
        sources = physical_sources()
        sources[0]['group'], sources[1]['group'] = '', '  My   reading  '
        source_groups.assign_groups(sources, physical_sources())
        self.assertEqual(sources[0]['group'], '')
        self.assertEqual(sources[1]['group'], 'My reading')

    def test_unknown_feeds_sec_and_personal_defaults(self):
        sources = [{'id': kind, 'type': kind} for kind in ('rss', 'json', 'sec', 'gmail', 'local')]
        source_groups.assign_groups(sources)
        self.assertEqual([row['group'] for row in sources], ['Other feeds', 'Other feeds', 'Business & finance', '', ''])

    def test_group_validation_rejects_bad_types_lengths_and_terminal_controls(self):
        for invalid in (None, False, 1, [], {}, 'a' * 65, 'News\nLabs', 'News\tLabs', 'News\x1b[2J', 'News\x7f', 'News\u0085Labs', 'News\u202eLabs'):
            with self.subTest(value=invalid):
                with self.assertRaisesRegex(ValueError, 'source group'):
                    source_groups.validate_group(invalid)

    def test_case_and_spacing_equivalence_does_not_duplicate_topics(self):
        sources = physical_sources()
        sources[1]['group'] = ' daily    BRIEF '
        source_groups.assign_groups(sources)
        self.assertEqual(source_groups.topics(sources), [('topic:daily brief', 'Daily brief', ('a', 'b')),
                         ('topic:business & finance', 'Business & finance', ('c',))])

    def test_public_groups_use_approved_order_with_closed_reddit_feed_paused(self):
        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        self.assertEqual([label for _, label, _ in source_groups.topics(sources)],
                         [label for label in source_groups.DEFAULT_TOPICS if label not in {'Other feeds', 'Reddit'}])
        reddit = next(row for row in sources if row['id'] == 'accelerate')
        self.assertEqual(reddit['group'], 'Reddit')  # Setting paused = false restores its own collection.
        self.assertTrue(source_groups.paused(reddit))
        members = [identity for _, _, identities in source_groups.topics(sources) for identity in identities]
        self.assertEqual(len(members), len(set(members)))
        self.assertEqual(set(members), {source['id'] for source in sources if source['group']})

    def test_scope_labels_distinguish_time_filters_and_source_collections(self):
        self.assertEqual(source_groups.scope_label({'view': 'today'}), '24H')
        self.assertEqual(source_groups.scope_label({'view': 'topic:daily brief'}), 'ALL DATES')
        self.assertEqual(source_groups.scope_label({'view': 'unread'}), 'INCLUDED SOURCES')
        self.assertEqual(source_groups.scope_label({'view': 'health'}), '')
        self.assertEqual(source_groups.scope_label({'type': 'rss'}), '')

    def test_load_sources_validates_group_before_converting_values_to_strings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixture.toml'
            path.write_text('[[sources]]\nid="a"\ntype="rss"\nurl="https://fixture.invalid/feed"\ngroup=false\n')
            with self.assertRaisesRegex(ValueError, 'source group'):
                dashboard.load_sources(path)
            path.write_text('[[sources]]\nid="a"\ntype="rss"\nurl="https://fixture.invalid/feed"\ngroup=""\n')
            self.assertEqual(dashboard.load_sources(path)[0]['group'], '')

    def sidebar(self, personal=False):
        sources = physical_sources()
        if personal:
            sources += [{'id': 'gmail', 'title': 'Inbox', 'type': 'gmail', 'group': ''},
                        {'id': 'newsletter', 'title': 'Newsletter', 'type': 'gmail', 'group': 'Daily brief'},
                        {'id': 'local', 'title': 'Local media', 'type': 'local', 'group': ''}]
        dashboard.add_combined_views(sources)
        return source_groups.Sidebar(sources)

    def test_collapsed_tree_separates_views_collections_and_utilities(self):
        sidebar = self.sidebar()
        self.assertEqual([row.label for row in sidebar.rows()], ['READING', 'Today', 'Brief', 'Unread', 'Saved', 'AI updates', 'Finance updates', '',
                         'COLLECTIONS', 'Daily brief', 'Business & finance', 'r/accelerate', '',
                         'TOOLS', 'Media', 'Source health'])
        self.assertNotIn('Mail', [row.label for row in sidebar.rows()])

    def test_expansion_exposes_individual_sources_once_without_changing_feed(self):
        sidebar = self.sidebar(personal=True)
        daily = sidebar.views['topic:daily brief']
        self.assertEqual(sidebar.toggle(daily, daily), daily)
        sidebar.expanded.update(sidebar.children)
        indices = [row.index for row in sidebar.rows() if row.index is not None]
        self.assertEqual(len(indices), len(set(indices)))
        self.assertEqual(set(indices), set(range(len(sidebar.sources))))
        self.assertEqual(sidebar.children[sidebar.views['mail']], (sidebar.indices['gmail'],))

    def test_arrows_wheel_home_end_skip_headers_and_hidden_children(self):
        sidebar = self.sidebar()
        today, saved, daily = sidebar.views['today'], sidebar.views['saved'], sidebar.views['topic:daily brief']
        ai_updates, finance_updates = sidebar.views['ai-updates'], sidebar.views['finance-updates']
        self.assertEqual(sidebar.move(today, 1), sidebar.views['brief'])
        self.assertEqual(sidebar.move(today, 3), saved)
        self.assertEqual(sidebar.move(saved, 1), ai_updates)
        self.assertEqual(sidebar.move(ai_updates, 1), finance_updates)
        self.assertEqual(sidebar.move(finance_updates, 1), daily)
        self.assertEqual(sidebar.move(today, -999), today)
        self.assertEqual(sidebar.edge(last=True), sidebar.views['health'])
        sidebar.toggle(daily, daily)
        self.assertEqual(sidebar.move(daily, 1), sidebar.indices['a'])
        self.assertEqual(sidebar.move(daily, 2), sidebar.indices['b'])
        self.assertEqual(sidebar.move(daily, 3), sidebar.views['topic:business & finance'])

    def test_collapsing_selected_child_selects_parent_and_reveal_restores_it(self):
        sidebar = self.sidebar()
        daily, child = sidebar.views['topic:daily brief'], sidebar.indices['b']
        sidebar.reveal(child)
        self.assertIn(daily, sidebar.expanded)
        self.assertEqual(sidebar.toggle(daily, child), daily)
        self.assertNotIn(daily, sidebar.expanded)
        sidebar.reveal(child)
        self.assertTrue(any(row.index == child for row in sidebar.window(child, 12)))

    def test_disclosure_of_another_group_does_not_move_selection(self):
        sidebar = self.sidebar()
        daily, finance = sidebar.views['topic:daily brief'], sidebar.views['topic:business & finance']
        self.assertEqual(sidebar.toggle(finance, daily), daily)
        self.assertEqual(sidebar.toggle(finance, daily), daily)

    def test_refresh_targets_are_member_sources_not_the_entire_dashboard(self):
        sidebar = self.sidebar(personal=True)
        self.assertEqual([row['id'] for row in source_groups.refresh_members(sidebar.sources[sidebar.views['topic:daily brief']], sidebar.sources)],
                         ['a', 'b', 'newsletter'])
        self.assertEqual([row['id'] for row in source_groups.refresh_members(sidebar.sources[sidebar.views['mail']], sidebar.sources)],
                         ['gmail', 'newsletter'])
        self.assertEqual(source_groups.refresh_members(sidebar.sources[sidebar.indices['a']], sidebar.sources), [sidebar.sources[sidebar.indices['a']]])

    def test_virtual_ids_never_shadow_a_configured_source(self):
        sources = physical_sources()
        sources[0]['id'] = '__topic:daily brief__'
        sources[1]['id'] = '__today__'
        dashboard.add_combined_views(sources)
        self.assertEqual(len(sources), len({row['id'] for row in sources}))


class TopicQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.connection = dashboard.open_cache(Path(self.directory.name) / 'fixture.sqlite3')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = physical_sources()
        self.sources[0]['exclude_title_terms'] = '["noise"]'
        dashboard.cache_items(self.connection, 'a', [post('Shared A', SHARED), post('Older A', published='2026-10-07'),
                                                   post('Noise A'), post('Saved noise A')])
        dashboard.cache_items(self.connection, 'b', [post('Shared B', SHARED), post('Newest B', published='2026-10-11T01:00:00Z')])
        dashboard.cache_items(self.connection, 'c', [post('Outside C', SHARED, published='2026-10-11T02:00:00Z')])
        with self.connection:
            self.connection.execute("UPDATE items SET saved=1 WHERE source_id='a' AND position=3")
        with mock.patch.object(queue_store.time, 'time', return_value=NOW):
            self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        dashboard.add_combined_views(self.sources, self.store)
        self.daily = self.store.rows(view='topic:daily brief')
        self.finance = self.store.rows(view='topic:business & finance')

    def change(self, row, flag='read', value=True):
        snapshot = self.store.flag_snapshot(row)
        dashboard.set_item_flag(self.connection, 'ignored-virtual-id', row, flag, value)
        self.store.flags_changed(snapshot, flag=flag)

    def oracle(self):
        physical = [{**row, '_items': dashboard.cached_items(self.connection, row['id'], body_store=self.bodies)}
                    for row in self.sources if row['type'] != 'combined']
        for row in physical:
            dashboard.apply_source_filters(row)
        for view, _, _ in source_groups.topics(physical):
            expected = dashboard.view_items(view, physical, now=NOW, include_filtered=self.store.include_filtered)
            actual = self.store.rows(view=view)
            self.assertEqual([row['title'] for row in actual], [row['title'] for row in expected])
            self.assertEqual((len(actual), actual.unread_count), (len(expected), sum(row['_read'] != '1' for row in expected)))
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_topic_order_dedup_filters_and_badges_match_list_oracle(self):
        self.oracle()
        self.assertEqual([row['title'] for row in self.daily], ['Newest B', 'Shared A', 'Saved noise A', 'Older A'])
        self.assertEqual(len(self.daily), 4)
        self.assertEqual(self.daily.unread_count, 4)
        self.assertEqual(sum(self.store.rows(source_id=identity).unread_count for identity in ('a', 'b')), 5)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_read_topic_only_changes_eligible_members_not_outside_duplicate(self):
        row = self.daily[1]
        finance = self.finance[0]
        self.assertEqual([member['_source_id'] for member in row['_group_items']], ['a', 'b'])
        self.change(row)
        self.assertIs(self.daily[1], row)
        self.assertEqual(row['_read'], '1')
        self.assertEqual(finance['_read'], '0')
        self.assertEqual(self.daily.unread_count, 3)
        self.assertEqual(self.finance.unread_count, 1)
        self.assertEqual(item_body(row), 'Shared A_OWN_END')
        self.assertEqual(item_body(finance), 'Outside C_OWN_END')
        self.oracle()

    def test_save_hide_and_unread_changes_preserve_group_counts(self):
        for flag, value in [('read', True), ('read', False), ('saved', True), ('saved', False), ('hidden', True)]:
            with self.subTest(flag=flag):
                self.change(self.daily[1], flag, value)
                self.oracle()

    def test_partial_read_keeps_badge_unread_and_each_body_its_own(self):
        self.change(self.store.rows(source_id='a', raw=True)[0])
        row = self.daily[1]
        self.assertEqual(row['_read'], '0')
        self.assertEqual([member['_read'] for member in row['_group_items']], ['1', '0'])
        self.assertEqual(item_body(row), 'Shared A_OWN_END')
        self.oracle()

    def test_filtered_saved_exception_toggle_is_identical_in_topics(self):
        self.assertNotIn('Noise A', [row['title'] for row in self.daily])
        self.store.set_include_filtered(True)
        self.assertIn('Noise A', [row['title'] for row in self.daily])
        self.oracle()
        self.store.set_include_filtered(False)
        self.oracle()

    def test_source_refresh_deltas_keep_all_topic_counts_and_complete_own_body(self):
        self.store.counts()
        prepared = dashboard.prepare_cache_items('b', [post('Updated B', SHARED), post('Fresh B', published='2026-10-11T03:00:00Z')])
        snapshot = self.store.source_snapshot('b', prepared)
        self.assertIsNotNone(snapshot)
        dashboard.cache_items(self.connection, 'b', prepared, 0)
        self.store.source_changed(snapshot)
        self.oracle()
        self.assertEqual(item_body(self.daily[0]), 'Fresh B_OWN_END')

    def test_clock_change_leaves_topic_pages_and_flags_warm(self):
        row, token = self.daily[0], self.daily.token
        self.store.tick(NOW + 10 * 86400)
        self.assertEqual(self.daily.token, token)
        self.assertIs(self.daily[0], row)
        self.oracle()

    def test_selected_item_restore_uses_topic_membership_and_does_not_decode_other_bodies(self):
        previous = self.daily[1]
        self.assertEqual(self.daily.find_index(previous), 1)
        self.assertIsNone(self.finance.find_index(self.daily[0]))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_counts_read_metadata_only_and_cached_badges_do_no_sql(self):
        def authorize(action, table, field, *_):
            return dashboard.sqlite3.SQLITE_DENY if action == dashboard.sqlite3.SQLITE_READ and table == 'items' and field in {'data', 'summary'} else dashboard.sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            expected = self.store.counts()
            self.assertEqual(expected[1]['topic:daily brief'], (4, 4))
            statements = []
            self.connection.set_trace_callback(statements.append)
            self.assertIs(self.store.counts(), expected)
            self.assertEqual(statements, [])
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)

    def test_group_names_and_source_ids_are_bound_values_not_sql(self):
        for source in self.sources:
            if source.get('type') != 'combined':
                source['group'] = "a' ?, ) --"
        self.store.settings = queue_store.policies(self.sources, dashboard.filter_values)
        self.store.invalidate()
        self.assertGreater(len(self.store.rows(view="topic:a' ?, ) --")), 0)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 7)

    def test_unknown_topic_and_raw_topic_fail_explicitly(self):
        with self.assertRaisesRegex(ValueError, 'unknown topic'):
            self.store.query_plan(view='topic:missing')
        with self.assertRaisesRegex(ValueError, 'individual source'):
            self.store.query_plan(view='topic:daily brief', raw=True)

    def test_topic_windows_never_exceed_existing_page_and_byte_budgets(self):
        dashboard.cache_items(self.connection, 'a', [post(f'Post {number}') for number in range(700)])
        for number in range(0, len(self.daily), 64):
            self.daily[number]
            stats = self.store.cache_stats()
            self.assertLessEqual(stats['entries'], stats['max_entries'])
            self.assertLessEqual(stats['estimated_bytes'], stats['max_bytes'])
            self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_full_body_search_is_limited_to_topic_and_preserves_matching_body(self):
        with contextlib.closing(queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)) as search:
            for query, expected in [('Newest B_OWN_END', ['Newest B']), ('Outside C_OWN_END', [])]:
                search.update(self.daily, query)
                deadline = time.monotonic() + 5
                while search.pending and time.monotonic() < deadline:
                    search.update(self.daily, query)
                    time.sleep(0.005)
                self.assertFalse(search.pending)
                self.assertFalse(search.error)
                self.assertEqual([row['title'] for row in search.items], expected)
                if expected:
                    self.assertEqual(item_body(search.items[0]), 'Newest B_OWN_END')


if __name__ == '__main__':
    unittest.main()
