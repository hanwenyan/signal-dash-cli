"""Explicit investment headlines use local metadata rules, never event inference."""
from contextlib import closing
import curses
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
import financial_signals
from item_store import BodyReference, BodyStore, item_body
import source_groups
from test_dashboard import GridWindow, TerminalHarness


HEADLINES = (
    'Anthropic invests $100 million to train 10,000 engineers and tackle the enterprise AI talent gap',
    'OpenAI takes an ownership stake in Thrive Holdings to accelerate enterprise AI adoption',
    'Anthropic invests $100 million into the Claude Partner Network',
)
NEGATIVE = (
    'How enterprises can measure the return on AI investments',
    'How to manage AI investments in the agentic era', 'ChatGPT for Financial Services',
    'A model serves 100 million tokens', 'Lab invests in engineering skills',
    'Lab invested effort in optimizing $3 API calls', 'Lab invests 3 requests and API costs 4€',
    'Lab invests 3b2€', 'Lab invests 3..2B€', 'Lab invests 3n€',
    'Lab invests 3.€', 'Lab invests ,3€', 'stake in a technical discussion',
    'equity stakeholder guide', 'ownership stakex', 'xownership stake',
    'No event\0Lab invests $3B', 'No event\0ownership stake',
)


class InvestmentRuleTests(unittest.TestCase):
    def test_explicit_cash_and_stake_phrases_match_without_generic_investment_words(self):
        positive = [*HEADLINES, 'Company takes an equity stake in Example', 'Company invested £20 million']
        positive += ['Lab ' + verb + ' ' + value for verb in ('invests', 'invested')
                     for symbol in '$€£¥' for amount in ('3', '1.7B', '1,700,000', '9.2bn')
                     for value in (symbol + amount, amount + symbol)]
        sql = 'SELECT ' + financial_signals.sql_match('?1')
        with closing(sqlite3.connect(':memory:')) as connection:
            for expected, titles in (('investment', positive), ('', NEGATIVE)):
                for title in titles:
                    with self.subTest(title=title):
                        self.assertEqual(financial_signals.headline_match(title), expected)
                        self.assertEqual(connection.execute(sql, (title.casefold(),)).fetchone()[0], expected)

    def test_existing_categories_keep_priority_when_headlines_have_multiple_matches(self):
        for title, expected in (('New funding: company invests $2B', 'funding'),
                                ('Annual results: company takes equity stake', 'earnings'),
                                ('Company acquisition: ownership stake', 'acquisition')):
            with self.subTest(title=title), closing(sqlite3.connect(':memory:')) as connection:
                self.assertEqual(financial_signals.headline_match(title), expected)
                self.assertEqual(connection.execute('SELECT ' + financial_signals.sql_match('?1'),
                                                    (title.casefold(),)).fetchone()[0], expected)

    def test_sql_python_parity_for_case_unicode_quotes_nul_and_mixed_events(self):
        randomizer = random.Random(1516)
        tokens = ('invests', 'invested', 'investment', 'ownership', 'stake', 'equity', 'stakes',
                  'funding', 'raises', 'earnings', 'acquisition', '3B€', '$3B', 'bar', '\0', '\n', '日本語', '"', "'")
        titles = [*HEADLINES, *NEGATIVE, 'invests 3B€\0ignored', 'API costs €3; company invested 4B€']
        titles += [' '.join(randomizer.choices(tokens, k=12)) for _ in range(250)]
        with closing(sqlite3.connect(':memory:')) as connection:
            sql = 'SELECT ' + financial_signals.sql_match('?1')
            for title in titles:
                for value in (title, title.upper(), '[' + title + ']'):
                    with self.subTest(value=value):
                        self.assertEqual(connection.execute(sql, (value.casefold(),)).fetchone()[0],
                                         financial_signals.headline_match(value))


class InvestmentQueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': 'lab', 'title': 'AI lab', 'type': 'rss', 'group': 'AI labs & APIs',
                         'exclude_title_terms': '["noise"]'},
                        {'id': 'peer', 'title': 'Peer', 'type': 'rss', 'group': 'AI labs & APIs'},
                        {'id': 'revision', 'title': 'Revision', 'type': 'rss', 'group': 'AI labs & APIs'},
                        {'id': 'finance', 'title': 'Investor', 'type': 'rss', 'group': 'Business & finance'},
                        {'id': 'expert', 'title': 'Expert', 'type': 'rss', 'group': 'Workflows & ideas'}]
        for identity, titles in (('lab', (HEADLINES[0], HEADLINES[1], NEGATIVE[0], 'Noise ownership stake', 'Technical update')),
                                 ('peer', (HEADLINES[0],)), ('finance', ('Investor calendar',)), ('expert', (HEADLINES[0],))):
            dashboard.cache_items(self.connection, identity,
                                  [{'title': title, 'url': 'https://fixture.invalid/shared' if title == HEADLINES[0]
                                    else 'https://fixture.invalid/' + identity + '/' + str(index),
                                    'body': 'OWN_' + identity + '_' + str(index) + '_END; investment in body only'}
                                   for index, title in enumerate(titles)])
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)

    def originals(self):
        return self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()

    def oracle(self):
        physical = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
        for source in physical:
            dashboard.apply_source_filters(source)
        return dashboard.view_items('finance-updates', physical)

    def test_scope_duplicate_members_own_bodies_and_flag_deltas_are_preserved(self):
        before = self.originals()
        rows = list(self.store.rows(view='finance-updates'))
        self.assertEqual([row['title'] for row in rows], [row['title'] for row in self.oracle()])
        self.assertEqual(len(rows), 3)
        item = next(row for row in rows if row['title'] == HEADLINES[0])
        self.assertEqual(item['_finance_match'], 'investment')
        self.assertEqual({member['_source_id'] for member in item['_group_items']}, {'lab', 'peer'})
        self.assertEqual(self.originals(), before)
        self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(source_id='lab')))
        self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(view='ai-updates')))
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)
        self.assertEqual(item_body(item), 'OWN_lab_0_END; investment in body only')
        for flag, value, count in (('saved', True, 3), ('hidden', True, 2), ('hidden', False, 3),
                                    ('read', True, 2), ('read', False, 3)):
            with self.subTest(flag=flag, value=value):
                previous = self.store.flag_snapshot(item)
                dashboard.set_item_flag(self.connection, 'virtual', item, flag, value)
                self.store.flags_changed(previous, flag=flag)
                self.assertEqual(len(self.store.rows(view='finance-updates')), count)
                self.assertEqual(self.store.counts(), self.store._count_values())
                self.assertEqual([row['title'] for row in self.store.rows(view='finance-updates')],
                                 [row['title'] for row in self.oracle()])
        self.assertEqual(self.connection.execute("SELECT read,saved,hidden FROM items WHERE source_id='expert'").fetchone(), (0, 0, 0))
        self.store.set_include_filtered(True)
        self.assertEqual(len(self.store.rows(view='finance-updates')), 4)

    def test_native_counts_are_metadata_only_and_warm_badges_issue_no_sql(self):
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ and table == 'items' and column in {'data', 'summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            self.assertEqual(self.store.counts()[1]['finance-updates'], (3, 3))
            self.assertEqual(len(statements), 1)
            statements.clear()
            for _ in range(100):
                self.assertEqual(len(self.store.rows(view='finance-updates')), 3)
                self.store.counts()
            self.assertFalse(statements)
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_same_identity_refresh_updates_membership_and_keeps_saved_state(self):
        def prepared(title):
            return dashboard.prepare_cache_items('revision', [{'title': title, 'url': 'https://fixture.invalid/revision',
                '_kind': 'feed', '_announcement_id': 'stable', 'body': 'OWN_REVISION_END'}])
        dashboard.cache_items(self.connection, 'revision', prepared(NEGATIVE[0]))
        item = dashboard.cached_items(self.connection, 'revision')[0]
        dashboard.set_item_flag(self.connection, 'revision', item, 'saved', True)
        self.store.invalidate()
        identity = item['_item_id']
        for title, count in ((HEADLINES[0], 4), (NEGATIVE[0], 3)):
            incoming = prepared(title)
            snapshot = self.store.source_snapshot('revision', incoming)
            dashboard.cache_items(self.connection, 'revision', incoming)
            self.store.source_changed(snapshot)
            self.assertEqual(len(self.store.rows(view='finance-updates')), count)
            self.assertEqual(self.store.counts(), self.store._count_values())
            self.assertEqual(self.connection.execute("SELECT item_id,read,saved,hidden FROM items WHERE source_id='revision'").fetchone(),
                             (identity, 0, 1, 0))

    def test_investment_header_and_empty_copy_work_at_both_supported_widths(self):
        dashboard.add_combined_views(self.sources, self.store)
        sidebar = source_groups.Sidebar(self.sources)
        selected = sidebar.views['finance-updates']
        rows = self.sources[selected]['_items']
        for width in (96, 180):
            for empty in (False, True):
                with self.subTest(width=width, empty=empty):
                    grid = GridWindow(width, 40)
                    with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                        dashboard.draw(grid, self.sources, selected, [] if empty else rows, 0, 0, '',
                                       'items', 'post', [], sidebar=sidebar)
                    left = dashboard.pane_layout(width)[1] + 2
                    text = ' '.join(grid.line(row)[left:].strip() for row in range(40))
                    if empty:
                        self.assertIn('investment', text)
                        self.assertIn('local rules', text)
                        self.assertIn('complete-coverage guarantee', text.replace('complete- coverage', 'complete-coverage'))
                    else:
                        self.assertIn('Headline match: investment', text)
                        self.assertIn('OWN_', text)

    def test_reader_label_changes_do_not_rewrap_or_reload_another_body(self):
        layout = dashboard.ReaderLayout()
        self.addCleanup(layout.close)
        item = self.store.rows(source_id='lab')[0]
        original = layout.render(item, [], 'post', 64)
        with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body reloaded')), \
                mock.patch.object(dashboard, 'formatted_preview_lines', side_effect=AssertionError('body rewrapped')):
            matched = layout.render({**item, '_finance_match': 'investment'}, [], 'post', 64)
        self.assertIn('Headline match: investment', matched[0][0])
        self.assertEqual(matched[1:], original[1:])


class InvestmentTerminalTests(unittest.TestCase):
    def test_owned_curses_keyboard_reads_both_categories_and_closes_workers(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-investment-') as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="lab"\ntitle="AI lab"\ntype="rss"\n'
                              'url="https://fixture.invalid/lab"\ngroup="AI labs & APIs"\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'lab', [{'title': title, 'body': 'INVESTMENT_BODY_' + str(index)}
                                                        for index, title in enumerate(HEADLINES[:2])])
            bootstrap = '''
import dashboard,json
from test_finance_investment import HEADLINES
workers,seen=[],[]
initialize,draw,schedule=dashboard.BackgroundWorker.__init__,dashboard.draw,dashboard.RefreshSchedule
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def defer(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    if args[1][args[2]].get('view')=='finance-updates' and args[3]:
        index=HEADLINES.index(args[3][args[4]]['title'])
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        if ('INVESTMENT_BODY_'+str(index)).encode() in cells and b'Headline match: investment' in cells and index not in seen:
            seen.append(index)
            print('INVESTMENT_READY_'+str(index),flush=True)
    return result
dashboard.BackgroundWorker.__init__=init
dashboard.RefreshSchedule=defer
dashboard.draw=frame
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('INVESTMENT_CLOSED_'+json.dumps(seen),flush=True)
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('__finance-updates__')
                terminal.read_until(b'INVESTMENT_READY_0')
                terminal.write(b's\x1b[Cj')
                terminal.read_until(b'INVESTMENT_READY_1')
                terminal.write(b'q')
                terminal.read_until(b'INVESTMENT_CLOSED_')
                self.assertEqual(terminal.wait(), 0)
                self.assertIn(b'[0, 1]', terminal.output)
                self.assertNotIn(b'ResourceWarning', terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT position,read,saved,hidden FROM items ORDER BY position').fetchall(),
                                 [(0, 1, 1, 0), (1, 0, 0, 0)])


if __name__ == '__main__':
    unittest.main()
