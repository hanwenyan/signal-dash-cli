"""Funding currency formats stay native, metadata-only and scope safe."""
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest import mock

import dashboard
import financial_signals
from item_store import BodyStore
from test_dashboard import TerminalHarness


MISTRAL = (
    'Mistral raises €3B to make sovereign, open-weight AI the technology frontier',
    'Mistral raises 1.7B€ to accelerate technological progress with AI',
)
NEGATIVE = (
    'Lab raises the bar', 'Lab raises 2 API limits and charges 3€',
    'Lab raised API prices by £3', 'Lab appraises 3B€', 'Lab raises 3bad€',
    'Lab raises 3n€', 'Lab raises 3b2€', 'Lab raises 3..2B€',
    'Lab raises 3.€', 'Lab raises ,3€', 'Lab raises 3 without a currency',
    'API costs €3; Lab raises 3 without a currency',
    'No event\0Lab raises 9B€', 'Lab secures a high score',
    'Lab secures 2 spots and a service charges 3£',
)


class AmountRuleTests(unittest.TestCase):
    def test_saved_mistral_formats_are_funding_in_python_and_native_sql(self):
        sql = 'SELECT ' + financial_signals.sql_match('?1')
        with closing(sqlite3.connect(':memory:')) as connection:
            for title in MISTRAL:
                with self.subTest(title=title):
                    self.assertEqual(financial_signals.headline_match(title), 'funding')
                    self.assertEqual(connection.execute(sql, (title.casefold(),)).fetchone()[0], 'funding')

    def test_prefix_and_suffix_currency_formats_do_not_depend_on_a_publisher(self):
        sql = 'SELECT ' + financial_signals.sql_match('?1')
        with closing(sqlite3.connect(':memory:')) as connection:
            for verb in ('raises', 'raised', 'secures'):
                for currency in '$€£¥':
                    for amount in ('3', '1.7B', '1,700,000', '9.2bn'):
                        for value in (currency + amount, amount + currency):
                            title = 'Another lab ' + verb + ' ' + value
                            with self.subTest(title=title):
                                self.assertEqual(financial_signals.headline_match(title), 'funding')
                                self.assertEqual(connection.execute(sql, (title.casefold(),)).fetchone()[0], 'funding')

    def test_unrelated_currency_and_technical_numbers_do_not_become_funding(self):
        sql = 'SELECT ' + financial_signals.sql_match('?1')
        with closing(sqlite3.connect(':memory:')) as connection:
            for title in NEGATIVE:
                with self.subTest(title=title):
                    self.assertEqual(financial_signals.headline_match(title), '')
                    self.assertEqual(connection.execute(sql, (title.casefold(),)).fetchone()[0], '')

    def test_sql_python_parity_with_multiple_events_unicode_punctuation_and_hidden_suffixes(self):
        sql = 'SELECT ' + financial_signals.sql_match('?1')
        titles = [*MISTRAL, *NEGATIVE,
                  'Technical work raises the bar; company raises 3B€',
                  'API costs €3; company raises 3B€', '(raises 3B€)',
                  'raises 3B€next', 'raises 3b€\nfor all',
                  'raises 3€\0No event', 'No event\0raises 9B€',
                  'raises 3€ \\ " quotes', 'raises 3€; secures 9bn¥',
                  'Lab raises 3,1.7B€', 'Lab raises 3,B€',
                  'Acquisition for 3B€', 'Annual results: 3B€']
        randomizer = random.Random(1510)
        tokens = ('raises', 'raised', 'appraises', 'secures', 'API', 'bar', '3B€',
                  '€3B', '3', '9,200£', 'bad€', 'x', '\0', '\n', "quote'", '"')
        titles.extend(' '.join(randomizer.choices(tokens, k=10)) for _ in range(240))
        with closing(sqlite3.connect(':memory:')) as connection:
            for title in titles:
                for value in (title, title.upper(), '[' + title + ']'):
                    with self.subTest(title=value):
                        self.assertEqual(connection.execute(sql, (value.casefold(),)).fetchone()[0],
                                         financial_signals.headline_match(value))


class AmountQueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id': 'lab', 'title': 'Lab', 'type': 'rss', 'group': 'AI labs & APIs'},
            {'id': 'finance', 'title': 'Investor', 'type': 'rss', 'group': 'Business & finance'},
            {'id': 'expert', 'title': 'Expert', 'type': 'rss', 'group': 'Workflows & ideas'},
        ]
        for source, titles in (('lab', (*MISTRAL, NEGATIVE[1])),
                               ('finance', ('Investor calendar',)),
                               ('expert', (MISTRAL[0],))):
            dashboard.cache_items(self.connection, source,
                                  [{'title': title, 'body': 'OWN_BODY_' + str(index)}
                                   for index, title in enumerate(titles)])
        self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies)
        self.addCleanup(self.store.close)

    def originals(self):
        return self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()

    def test_both_publisher_formats_appear_without_regrouping_or_mutating_items(self):
        before = self.originals()
        rows = list(self.store.rows(view='finance-updates'))
        self.assertEqual({row['title'] for row in rows}, {*MISTRAL, 'Investor calendar'})
        self.assertTrue(all(row.get('_finance_match') == 'funding' for row in rows if row['title'] in MISTRAL))
        self.assertEqual(len(self.store.rows(view='ai-updates')), 3)
        self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(source_id='lab')))
        self.assertEqual(len(self.store.rows(source_id='expert')), 1)
        physical = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
        self.assertEqual({row['title'] for row in dashboard.view_items('finance-updates', physical)},
                         {row['title'] for row in rows})
        self.assertEqual(self.originals(), before)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_native_badges_are_body_free_and_warm_reads_do_no_sql(self):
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
            self.assertEqual(statements, [])
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)
        self.assertEqual(self.bodies.cache_stats()['misses'], 0)

    def test_saved_hidden_and_read_deltas_keep_native_and_list_memberships_equal(self):
        row = next(row for row in self.store.rows(view='finance-updates') if row['title'] == MISTRAL[1])
        for flag, value, expected in (('saved', True, 3), ('hidden', True, 2),
                                      ('hidden', False, 3), ('read', True, 2), ('read', False, 3)):
            with self.subTest(flag=flag, value=value):
                before = self.store.flag_snapshot(row)
                dashboard.set_item_flag(self.connection, 'virtual', row, flag, value)
                self.store.flags_changed(before, flag=flag)
                self.assertEqual(len(self.store.rows(view='finance-updates')), expected)
                self.assertEqual(self.store.counts(), self.store._count_values())
                physical = [{**source, '_items': dashboard.cached_items(self.connection, source['id'])} for source in self.sources]
                self.assertEqual({item['_item_id'] for item in self.store.rows(view='finance-updates')},
                                 {item['_item_id'] for item in dashboard.view_items('finance-updates', physical)})
        expert = self.connection.execute("SELECT read,saved,hidden FROM items WHERE source_id='expert'").fetchone()
        self.assertEqual(expert, (0, 0, 0))


class AmountTerminalTests(unittest.TestCase):
    def test_owned_curses_shows_both_currency_labels_and_preserves_save_auto_read(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-finance-amount-') as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text('[[sources]]\nid="lab"\ntitle="Lab"\ntype="rss"\n'
                              'url="https://fixture.invalid/lab"\ngroup="AI labs & APIs"\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection, 'lab',
                                      [{'title': title, 'body': 'AMOUNT_BODY_' + str(index)}
                                       for index, title in enumerate(MISTRAL)])
            bootstrap = '''
import dashboard,json
from test_finance_amounts import MISTRAL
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
    source=args[1][args[2]]
    if source.get('view')=='finance-updates' and args[3]:
        item=args[3][args[4]]
        index=MISTRAL.index(item['title'])
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        if ('AMOUNT_BODY_'+str(index)).encode() in cells and b'Headline match: funding' in cells and index not in seen:
            seen.append(index)
            print('AMOUNT_READY_'+str(index),flush=True)
    return result
dashboard.BackgroundWorker.__init__=init
dashboard.draw=frame
dashboard.RefreshSchedule=defer
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('AMOUNT_CLOSED_'+json.dumps(seen),flush=True)
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('__finance-updates__')
                terminal.read_until(b'AMOUNT_READY_0')
                terminal.write(b's\x1b[Cj')
                terminal.read_until(b'AMOUNT_READY_1')
                terminal.write(b'q')
                terminal.read_until(b'AMOUNT_CLOSED_')
                self.assertEqual(terminal.wait(), 0)
                self.assertIn(b'[0, 1]', terminal.output)
                self.assertNotIn(b'ResourceWarning', terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT position,read,saved,hidden FROM items ORDER BY position').fetchall(),
                                 [(0, 1, 1, 0), (1, 0, 0, 0)])


if __name__ == '__main__':
    unittest.main()
