"""Credit financing is funding; generic API credit is not a Finance signal."""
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
from item_store import BodyStore, item_body
from test_dashboard import TerminalHarness


CREDIT = ('New Credit Facility Enhances Financial Flexibility',
          'Lab establishes revolving credit facilities')
NEGATIVE = ('New API credits for developers', 'More flexible credits and quotas',
            'Credit card support', 'Lab expands its facilities',
            'credit facilityx', 'credit facilitiess', 'xcredit facility',
            'No event\0credit facility', 'ChatGPT for Financial Services',
            'How a bank uses AI for credit reviews')


class CreditRuleTests(unittest.TestCase):
    def test_credit_facility_financing_matches_with_boundaries_in_both_paths(self):
        sql = 'SELECT '+financial_signals.sql_match('?1')
        positive = (*CREDIT, 'credit facility', '(credit facilities)',
                    'A £2B credit facility is extended', 'CREDIT FACILITY',
                    'Credit facilities: more financing choices')
        with closing(sqlite3.connect(':memory:')) as connection:
            for expected, titles in (('funding', positive), ('', NEGATIVE)):
                for title in titles:
                    with self.subTest(title=title):
                        self.assertEqual(financial_signals.headline_match(title), expected)
                        self.assertEqual(connection.execute(sql,(title.casefold(),)).fetchone()[0], expected)

    def test_unicode_quotes_and_nul_keep_native_python_parity(self):
        randomizer = random.Random(1515)
        tokens = ('credit', 'facility', 'facilities', 'credits', 'funding', 'API',
                  'xcredit', 'facilityx', '\0', '\n', "quote'", '"', '日本語', 'résumé')
        values = [*CREDIT, *NEGATIVE, 'credit facility\0ignored',
                  *(' '.join(randomizer.choices(tokens,k=9)) for _ in range(240))]
        sql = 'SELECT '+financial_signals.sql_match('?1')
        with closing(sqlite3.connect(':memory:')) as connection:
            for title in values:
                for value in (title, title.upper(), '['+title+']'):
                    with self.subTest(value=value):
                        self.assertEqual(connection.execute(sql,(value.casefold(),)).fetchone()[0],
                                         financial_signals.headline_match(value))


class CreditQueueTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.bodies = BodyStore(self.connection)
        self.addCleanup(self.bodies.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [
            {'id':'lab','title':'Lab','type':'rss','group':'AI labs & APIs','exclude_title_terms':'["noise"]'},
            {'id':'peer','title':'Peer','type':'rss','group':'AI labs & APIs'},
            {'id':'revision','title':'Revision','type':'rss','group':'AI labs & APIs'},
            {'id':'finance','title':'Investor','type':'rss','group':'Business & finance'},
            {'id':'expert','title':'Expert','type':'rss','group':'Workflows & ideas'},
        ]
        shared = 'https://fixture.invalid/credit'
        for source, rows in (
            ('lab', [{'title':CREDIT[0],'url':shared,'body':'OWN_CREDIT_END'},
                     {'title':NEGATIVE[0],'body':'TECHNICAL_END'},
                     {'title':'Noise credit facilities','body':'FILTERED_END'}]),
            ('peer',[{'title':CREDIT[1],'url':shared,'body':'OWN_PEER_END'}]),
            ('finance',[{'title':'Investor calendar','body':'CALENDAR_END'}]),
            ('expert',[{'title':CREDIT[0],'url':shared,'body':'EXPERT_END'}])):
            dashboard.cache_items(self.connection,source,rows)
        self.store = dashboard.make_queue_store(self.connection,self.sources,self.bodies)
        self.addCleanup(self.store.close)

    def originals(self):
        return self.connection.execute('SELECT source_id,item_id,data,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall()

    def oracle(self):
        physical = [{**source,'_items':dashboard.cached_items(self.connection,source['id'])} for source in self.sources]
        for source in physical:
            dashboard.apply_source_filters(source)
        return dashboard.view_items('finance-updates',physical)

    def change(self,row,flag,value):
        before = self.store.flag_snapshot(row)
        dashboard.set_item_flag(self.connection,'virtual',row,flag,value)
        self.store.flags_changed(before,flag=flag)

    def test_scope_duplicates_flags_filters_and_lazy_own_body_are_preserved(self):
        before = self.originals()
        rows = list(self.store.rows(view='finance-updates'))
        self.assertEqual([row['title'] for row in rows],[row['title'] for row in self.oracle()])
        self.assertEqual(len(rows),2)
        item = next(row for row in rows if row['title']==CREDIT[0])
        self.assertEqual(item['_finance_match'],'funding')
        self.assertEqual({member['_source_id'] for member in item['_group_items']},{'lab','peer'})
        self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(source_id='lab')))
        self.assertFalse(any(row.get('_finance_match') for row in self.store.rows(view='ai-updates')))
        self.assertEqual(self.originals(),before)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)
        self.assertEqual(item_body(item),'OWN_CREDIT_END')
        for flag,value,expected in (('saved',True,2),('hidden',True,1),('hidden',False,2),
                                    ('read',True,1),('read',False,2)):
            with self.subTest(flag=flag,value=value):
                self.change(item,flag,value)
                self.assertEqual(len(self.store.rows(view='finance-updates')),expected)
                self.assertEqual(self.store.counts(),self.store._count_values())
                self.assertEqual([row['title'] for row in self.store.rows(view='finance-updates')],
                                 [row['title'] for row in self.oracle()])
        self.assertEqual(self.connection.execute("SELECT read,saved,hidden FROM items WHERE source_id='expert'").fetchone(),(0,0,0))
        self.store.set_include_filtered(True)
        noise = next(row for row in self.store.rows(view='finance-updates') if row['title'].startswith('Noise'))
        self.change(noise,'saved',True)
        self.store.set_include_filtered(False)
        self.assertEqual(len(self.store.rows(view='finance-updates')),3)

    def test_native_counts_are_body_free_and_warm_counts_issue_no_sql(self):
        def authorize(action,table,column,*_):
            if action==sqlite3.SQLITE_READ and table=='items' and column in {'data','summary'}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.connection.set_authorizer(authorize)
        statements = []
        self.connection.set_trace_callback(statements.append)
        try:
            self.assertEqual(self.store.counts()[1]['finance-updates'],(2,2))
            self.assertEqual(len(statements),1)
            statements.clear()
            for _ in range(100):
                self.assertEqual(len(self.store.rows(view='finance-updates')),2)
                self.store.counts()
            self.assertEqual(statements,[])
        finally:
            self.connection.set_authorizer(None)
            self.connection.set_trace_callback(None)
        self.assertEqual(self.bodies.cache_stats()['misses'],0)

    def test_same_identity_refresh_crosses_finance_boundary_without_resetting_flags(self):
        def prepared(title):
            return dashboard.prepare_cache_items('revision',[{'title':title,'body':'REVISION_END',
                'url':'https://fixture.invalid/revision','_kind':'feed','_announcement_id':'stable'}])
        dashboard.cache_items(self.connection,'revision',prepared(NEGATIVE[0]))
        self.store.invalidate()
        self.assertEqual(self.store.counts()[1]['finance-updates'],(2,2))
        identities = []
        for title,expected in ((CREDIT[0],3),(NEGATIVE[0],2)):
            incoming = prepared(title)
            before = self.store.source_snapshot('revision',incoming)
            self.assertIsNotNone(before)
            dashboard.cache_items(self.connection,'revision',incoming)
            self.store.source_changed(before)
            self.assertEqual(self.store.counts(),self.store._count_values())
            self.assertEqual(len(self.store.rows(view='finance-updates')),expected)
            identities.append(self.connection.execute("SELECT item_id,read,saved,hidden FROM items WHERE source_id='revision'").fetchone())
        self.assertEqual(identities[0],identities[1])
        self.assertEqual(self.bodies.cache_stats()['misses'],0)


class CreditTerminalTests(unittest.TestCase):
    def test_owned_curses_labels_credit_financing_and_keeps_save_auto_read(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-finance-credit-') as directory:
            root = Path(directory)
            config,cache = root/'config.toml',root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="lab"\ntitle="Lab"\ntype="rss"\n'
                              'url="https://fixture.invalid/lab"\ngroup="AI labs & APIs"\n')
            with closing(dashboard.open_cache(cache)) as connection:
                dashboard.cache_items(connection,'lab',[{'title':title,'body':'CREDIT_BODY_'+str(index)}
                                                        for index,title in enumerate(CREDIT)])
            bootstrap = '''
import dashboard,json
from test_finance_credit import CREDIT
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
        index=CREDIT.index(item['title'])
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        if ('CREDIT_BODY_'+str(index)).encode() in cells and b'Headline match: funding' in cells and index not in seen:
            seen.append(index)
            print('CREDIT_READY_'+str(index),flush=True)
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
print('CREDIT_CLOSED_'+json.dumps(seen),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('__finance-updates__')
                terminal.read_until(b'CREDIT_READY_0')
                terminal.write(b's\x1b[Cj')
                terminal.read_until(b'CREDIT_READY_1')
                terminal.write(b'q')
                terminal.read_until(b'CREDIT_CLOSED_')
                self.assertEqual(terminal.wait(),0)
                self.assertIn(b'[0, 1]',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT position,read,saved,hidden FROM items ORDER BY position').fetchall(),
                                 [(0,1,1,0),(1,0,0,0)])


if __name__=='__main__':
    unittest.main()
