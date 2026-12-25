"""Cross-feed Finance is explainable, metadata-only and flag/scope safe."""
import contextlib
import curses
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import financial_signals
from item_store import BodyReference, BodyStore, item_body
import queue_search
import source_groups
from test_dashboard import GridWindow, TerminalHarness


FINANCE = 'finance-updates'
NOW = 1791936000
POSITIVE = {
    'Lab announces new funding': 'funding',
    'Lab closes a fundraise': 'funding',
    'Lab completes fundraising': 'funding',
    'Lab secures financing for next stage': 'funding',
    'Lab raises $2 billion': 'funding',
    'Lab raised $500M at a new valuation': 'funding',
    'Lab secures $75 million': 'funding',
    'Quarterly earnings announcement': 'earnings',
    'Lab reports financial results': 'earnings',
    'Lab quarterly results': 'earnings',
    'Lab annual results': 'earnings',
    'Lab acquisition of another company': 'acquisition',
    'Company acquisitions': 'acquisition',
    'Lab acquires Example': 'acquisition',
    'Lab to acquire Example': 'acquisition',
    'Lab acquired by Example': 'acquisition',
}
NEGATIVE = (
    '', 'Lab launches new model', 'Lessons and learnings from training',
    'Lab raises the bar', 'Lab raised API prices by $2', 'Model secures a high score',
    'Investor fundingless demonstration', 'An earningsless title', 'API pricing update',
    'How models acquire new skills', 'Training after data acquisition',
    'Knowledge acquisition for agents', 'Skill acquisition via training',
    'Skills acquisition paper', 'Language acquisition research', 'Image acquisition API',
    'Signal acquisition hardware', 'Customer acquisition guide', 'Talent acquisition roles',
)


def post(title, *, identity='', url='', published='2026-10-14T00:00:00Z', **values):
    return {'title': title, 'body': f'<p>OWN_{identity or title}_END</p>', 'published': published,
            'url': url, **values}


class HeadlineRuleTests(unittest.TestCase):
    def test_concrete_positive_and_common_false_positive_headlines(self):
        for title, expected in (*POSITIVE.items(), *((title, '') for title in NEGATIVE)):
            with self.subTest(title=title):
                self.assertEqual(financial_signals.headline_match(title), expected)

    def test_native_sql_and_python_rules_agree_on_boundaries_case_punctuation_and_generated_titles(self):
        sql = 'WITH headlines(title) AS (VALUES (?)) SELECT ' + financial_signals.sql_match('title') + ' FROM headlines'
        titles = [*POSITIVE, *NEGATIVE, 'EARNINGS', 'Financial results\nfor the year',
                  'funding & acquisition', "Company's earnings", '🔥 acquisition',
                  'Funding\x00earnings', 'ＦＵＮＤＩＮＧ', 'earnings_supplement', 'prefunding', 'funding2']
        randomizer = random.Random(15)
        words = ('earnings', 'learnings', 'funding', 're', 'acquisition', 'data', 'raises', '$2B', 'bar')
        titles.extend(' '.join(randomizer.choices(words, k=8)) for _ in range(160))
        with contextlib.closing(sqlite3.connect(':memory:')) as connection:
            for title in titles:
                for text in (title, title.upper(), '[' + title + ']', 'prefix' + title + 'suffix'):
                    with self.subTest(title=text):
                        actual = connection.execute(sql, (text.casefold(),)).fetchone()[0]
                        self.assertEqual(actual, financial_signals.headline_match(text))

    def test_matches_are_explainable_categories_not_importance_or_event_truth(self):
        self.assertEqual(financial_signals.headline_match('Discussion of funding and earnings'), 'funding')
        self.assertEqual(financial_signals.headline_match('No acquisition planned'), 'acquisition')
        self.assertEqual(financial_signals.headline_match('How to get funding for research'), 'funding')


class FinanceQueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'ai', 'title': 'AI lab', 'type': 'rss', 'group': 'AI labs & APIs',
             'exclude_title_terms': '["noise"]'},
            {'id': 'ai2', 'title': 'Other lab', 'type': 'rss', 'group': 'AI labs & APIs'},
            {'id': 'finance', 'title': 'Finance', 'type': 'rss', 'group': 'Business & finance'},
            {'id': 'expert', 'title': 'Workflows', 'type': 'rss', 'group': 'Workflows & ideas'},
            {'id': 'reddit', 'title': 'Reddit', 'type': 'rss', 'group': ''},
            {'id': 'mail', 'title': 'Gmail', 'type': 'gmail', 'group': ''},
            {'id': 'local', 'title': 'Local', 'type': 'local', 'group': ''},
        ]
        self.rows = {
            'ai': [post('Lab raises $2 billion', identity='funding', url='https://fixture.invalid/funding'),
                   post('Lab reports earnings', identity='earnings', published=''),
                   post('Lab acquires Example', identity='acquisition', published='2026-09-01'),
                   post('Lab launches a new model', identity='model'),
                   post('Skill acquisition paper', identity='skills'),
                   post('Noise funding announcement', identity='noise'),
                   post('Lab announces financing', identity='body-only')],
            'ai2': [post('Lab funding round', identity='copy', url='https://fixture.invalid/funding')],
            'finance': [post('Investor day schedule', identity='investor')],
            'expert': [post('Workflow funding', identity='workflow')],
            'reddit': [post('A funding meme', identity='meme')],
            'mail': [post('Funding email', identity='mail')],
            'local': [post('Earnings video', identity='local')],
        }
        # Body-only mentions must not be used as the headline's signal.
        self.rows['ai'][-1].update(title='Lab technical update', body='<p>Funding and earnings in the body only</p>')
        for source in self.sources:
            dashboard.cache_items(self.connection, source['id'], self.rows[source['id']], retain_days=60)
        self.before = self.originals()
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)
        self.store.tick(NOW)

    def originals(self):
        return self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()

    def change(self, item, flag, value):
        before = self.store.flag_snapshot(item)
        dashboard.set_item_flag(self.connection, 'virtual', item, flag, value)
        self.store.flags_changed(before, flag=flag)

    def oracle(self):
        sources = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
        for source in sources:
            dashboard.apply_source_filters(source)
        return dashboard.view_items(FINANCE, sources, now=NOW, include_filtered=self.store.include_filtered)

    def test_finance_adds_only_labeled_ai_headlines_and_keeps_old_undated_and_original_rows(self):
        rows = list(self.store.rows(view=FINANCE))
        self.assertEqual([row['title'] for row in rows], [row['title'] for row in self.oracle()])
        self.assertEqual({row['title'] for row in rows},
                         {'Lab raises $2 billion', 'Lab reports earnings', 'Lab acquires Example', 'Investor day schedule'})
        self.assertEqual({row.get('_finance_match', '') for row in rows}, {'', 'funding', 'earnings', 'acquisition'})
        self.assertEqual(self.store.counts()[1][FINANCE], (4, 4))
        self.assertEqual(self.store.counts()[1]['topic:business & finance'], (1, 1))
        self.assertEqual(len(self.store.rows(view='ai-updates')), 6)
        self.assertEqual(self.originals(), self.before)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_native_counts_one_statement_metadata_only_and_badges_stay_warm(self):
        statements = []
        self.connection.set_trace_callback(statements.append)
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        try:
            self.assertEqual(self.store.counts()[1][FINANCE], (4, 4))
            self.assertEqual(len(statements), 1)
            statements.clear()
            for _ in range(50):
                self.assertEqual(len(self.store.rows(view=FINANCE)), 4)
                self.assertEqual(self.store.rows(view=FINANCE).unread_count, 4)
            self.assertEqual(statements, [])
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)
        self.assertEqual(self.store.cache_stats()['decoded_rows'], 0)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_labels_are_view_local_and_complete_original_bodies_are_lazy(self):
        matched = next(row for row in self.store.rows(view=FINANCE) if row.get('_finance_match') == 'funding')
        for view in ('ai-updates', 'today', 'unread', 'topic:ai labs & apis'):
            self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(view=view)))
        source = self.store.rows(source_id='ai')[0]
        self.assertNotIn('_finance_match', source)
        self.assertEqual(source['_item_id'], matched['_item_id'])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(item_body(matched), '<p>OWN_funding_END</p>')
        self.assertEqual(self.originals(), self.before)

    def test_list_path_does_not_annotate_or_reassign_original_sources(self):
        sources = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
        for source in sources:
            dashboard.apply_source_filters(source)
        before = repr(sources)
        rows = dashboard.view_items(FINANCE, sources, now=NOW)
        self.assertTrue(any(row.get('_finance_match') for row in rows))
        self.assertEqual(repr(sources), before)
        self.assertFalse(any(row.get('_finance_match') for row in dashboard.view_items('unread', sources, now=NOW)))

    def test_source_filters_saved_exceptions_hide_and_read_apply_to_both_scopes(self):
        self.store.set_include_filtered(True)
        noise = next(row for row in self.store.rows(view=FINANCE) if row['title'].startswith('Noise'))
        self.assertEqual(noise['_finance_match'], 'funding')
        self.store.set_include_filtered(False)
        self.assertEqual(len(self.store.rows(view=FINANCE)), 4)
        self.change(noise, 'saved', True)
        self.assertEqual(len(self.store.rows(view=FINANCE)), 5)
        self.change(noise, 'read', True)
        self.assertEqual(len(self.store.rows(view=FINANCE)), 4)
        self.change(noise, 'read', False)
        self.change(noise, 'hidden', True)
        self.assertEqual(len(self.store.rows(view=FINANCE)), 4)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertEqual([row['title'] for row in self.store.rows(view=FINANCE)], [row['title'] for row in self.oracle()])

    def test_duplicate_flags_touch_only_eligible_members_not_unmatched_or_other_groups(self):
        url = 'https://fixture.invalid/new-duplicate'
        dashboard.cache_items(self.connection, 'ai2', [post('Another funding round', url=url)], retain_days=60)
        dashboard.cache_items(self.connection, 'finance', [post('Investor copy', url=url)], retain_days=60)
        dashboard.cache_items(self.connection, 'reddit', [post('Reddit copy', url=url)], retain_days=60)
        dashboard.cache_items(self.connection, 'ai', [post('Unmatched duplicate', url=url)], retain_days=60)
        self.store.invalidate()
        item = next(row for row in self.store.rows(view=FINANCE) if row.get('url') == url)
        self.assertEqual({member['_source_id'] for member in item['_group_items']}, {'ai2', 'finance'})
        self.change(item, 'read', True)
        self.assertNotIn(url, [row.get('url') for row in self.store.rows(view=FINANCE)])
        for source in ('ai', 'reddit'):
            row = next(row for row in self.store.rows(source_id=source) if row.get('url') == url)
            self.assertEqual(row['_read'], '0')
        self.assertEqual(self.store.counts(), self.store._count_values())

    def test_source_refresh_crosses_match_boundary_without_recounting_unrelated_stories(self):
        self.store.counts()
        replacement = [post('New earnings', identity='new', url='https://fixture.invalid/new',
                            _kind='feed', _announcement_id='stable')]
        prepared = dashboard.prepare_cache_items('ai2', replacement)
        before = self.store.source_snapshot('ai2', prepared)
        self.assertIsNotNone(before)
        dashboard.cache_items(self.connection, 'ai2', prepared, retain_days=60)
        self.store.source_changed(before)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertIn('New earnings', [row['title'] for row in self.store.rows(view=FINANCE)])
        # Same identity/title changes classification; no schema migration needed.
        prepared = dashboard.prepare_cache_items('ai2', [post('Technical update', url='https://fixture.invalid/new',
                                                            _kind='feed', _announcement_id='stable')])
        before = self.store.source_snapshot('ai2', prepared)
        dashboard.cache_items(self.connection, 'ai2', prepared, retain_days=60)
        self.store.source_changed(before)
        self.assertEqual(self.store.counts(), self.store._count_values())
        self.assertNotIn('Technical update', [row['title'] for row in self.store.rows(view=FINANCE)])
        self.assertNotIn('New earnings', [row['title'] for row in self.store.rows(view=FINANCE)])
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_ai_only_configuration_exposes_finance_and_refreshes_ai_without_other_sources(self):
        sources = [dict(source) for source in self.sources if source['id'] in {'ai', 'reddit', 'mail'}]
        store = dashboard.make_queue_store(self.connection, sources, self.bodies)
        self.addCleanup(store.close)
        dashboard.add_combined_views(sources, store)
        finance = next(source for source in sources if source.get('view') == FINANCE)
        self.assertEqual({row['id'] for row in source_groups.refresh_members(finance, sources)}, {'ai'})
        self.assertEqual(len(finance['_items']), 3)
        self.assertNotIn('topic:business & finance', store.counts()[1])

    def test_scoped_complete_body_search_keeps_label_and_drops_read_match(self):
        with tempfile.TemporaryDirectory() as directory:
            # Search workers require a disk-backed, separately owned connection.
            path = Path(directory) / 'fixture.sqlite3'
            with contextlib.closing(dashboard.open_cache(path)) as connection, \
                 contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection, self.sources, bodies)) as store:
                for source in self.sources:
                    dashboard.cache_items(connection, source['id'], self.rows[source['id']], retain_days=60)
                search = queue_search.QueueSearch(extract_text=dashboard.search_body_text,
                                                 deduplicate=dashboard.deduplicate_items, worker_factory=dashboard.BackgroundWorker)
                self.addCleanup(search.close)
                rows = store.rows(view=FINANCE)
                search.update(rows, 'OWN_funding_END')
                deadline = time.monotonic() + 4
                while search.pending and time.monotonic() < deadline:
                    search.update(rows, 'OWN_funding_END')
                    time.sleep(.005)
                self.assertFalse(search.pending)
                self.assertFalse(search.error)
                self.assertEqual(len(search.items), 1)
                item = search.items[0]
                self.assertEqual(item['_finance_match'], 'funding')
                self.assertEqual(item_body(item), '<p>OWN_funding_END</p>')
                before = store.flag_snapshot(item)
                dashboard.set_item_flag(connection, 'virtual', item, 'read', True)
                store.flags_changed(before, flag='read')
                search.flags_changed(item, 'read', True)
                self.assertEqual(len(search.items), 0)
                search.close()

    def test_reader_label_changes_do_not_rewrap_or_move_images_or_reuse_another_body(self):
        layout = dashboard.ReaderLayout()
        self.addCleanup(layout.close)
        item = self.store.rows(source_id='ai')[0]
        original = layout.render(item, [], 'post', 64)
        marked = {**item, '_finance_match': 'funding'}
        with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body reloaded')), \
             mock.patch.object(dashboard, 'formatted_preview_lines', side_effect=AssertionError('body rewrapped')):
            matched = layout.render(marked, [], 'post', 64)
            restored = layout.render(item, [], 'post', 64)
        self.assertIn('Headline match: funding', matched[0][0])
        long_source = {**marked, 'source': 'AI lab + Other AI lab + A long original publisher name'}
        self.assertTrue(layout.render(long_source, [], 'post', 42)[0][0].startswith('Headline match: funding'))
        self.assertEqual(matched[1:], original[1:])
        self.assertEqual(restored, original)
        self.assertEqual(dashboard.preview_image_row(marked, 64), dashboard.preview_image_row(item, 64))

    def test_narrow_and_wide_empty_state_discloses_cross_feed_rules_and_limits(self):
        with self.connection:
            self.connection.execute('UPDATE items SET read=1')
        self.store.invalidate()
        dashboard.add_combined_views(self.sources, self.store)
        sidebar = source_groups.Sidebar(self.sources)
        selected = sidebar.views[FINANCE]
        for width, height in ((96, 40), (180, 40)):
            grid = GridWindow(width, height)
            with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(grid, self.sources, selected, self.sources[selected]['_items'], 0, 0, '',
                               'items', 'post', [], sidebar=sidebar)
            left = dashboard.pane_layout(width)[1] + 2
            text = ' '.join(grid.line(row)[left:].strip() for row in range(height))
            self.assertIn('No unread cached updates', text)
            self.assertIn('local rules', text)
            self.assertIn('complete-coverage guarantee', text.replace('complete- coverage', 'complete-coverage'))


class FinanceTerminalTests(unittest.TestCase):
    def test_owned_curses_cross_feed_navigation_auto_read_and_worker_cleanup(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-finance-') as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nunread_days=0\nid="lab"\ntitle="AI lab"\ntype="rss"\n'
                              'url="https://fixture.invalid/lab"\ngroup="AI labs & APIs"\n')
            rows = [post('Lab raises $2 billion', identity='FIRST'),
                    post('Lab reports earnings', identity='SECOND'),
                    post('Skill acquisition research', identity='EXCLUDED')]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'lab', rows, retain_days=60)
            bootstrap = '''
import json
import dashboard
workers,seen=[],[]
initialize,draw,schedule=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.RefreshSchedule
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def deferred(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    source=args[1][args[2]]
    if source.get('view')=='finance-updates' and args[3]:
        item=args[3][args[4]]
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        label=item.get('_finance_match','')
        marker={'funding':b'OWN_FIRST_END','earnings':b'OWN_SECOND_END'}.get(label,b'MISSING')
        if marker in cells and ('Headline match: '+label).encode() in cells and label not in seen:
            seen.append(label)
            print('FINANCE_READY_'+label,flush=True)
    return result
dashboard.BackgroundWorker.__init__=init
dashboard.draw=frame
dashboard.RefreshSchedule=deferred
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('FINANCE_CLOSED_'+json.dumps(seen),flush=True)
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('__finance-updates__')
                terminal.read_until(b'FINANCE_READY_funding')
                terminal.write(b'\x1b[Cj')
                terminal.read_until(b'FINANCE_READY_earnings')
                terminal.write(b'q')
                terminal.read_until(b'FINANCE_CLOSED_')
                self.assertEqual(terminal.wait(), 0)
                self.assertIn(b'["funding", "earnings"]', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                flags = connection.execute('SELECT position,read,saved,hidden FROM items ORDER BY position').fetchall()
            self.assertEqual(flags, [(0, 1, 0, 0), (1, 0, 0, 0), (2, 0, 0, 0)])


if __name__ == '__main__':
    unittest.main()
