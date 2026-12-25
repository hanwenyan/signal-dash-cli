"""Two official Cohere indexes form one bounded, atomic source snapshot."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
import io
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error

import dashboard
import feed_sources
import lab_sources
import source_transport
from test_dashboard import TerminalHarness
from test_http_cache import headers,requests,response
from test_lab_sources import cohere_browse,cohere_record,flight,source

PRODUCTS='https://cohere.com/blog/tag/product-launch'
ROOT=lab_sources.LAB_URLS['cohere-blog']

def products(*records):
    return flight({**cohere_browse(*records),'regionId':'blog-category-browse'})

def base():
    return flight(cohere_browse(cohere_record('old',title='ROOT_NOTICE',subtitle='ROOT_OWN_END')))

def extra():
    return products(cohere_record('new',title='MODEL_NOTICE',date='2026-10-10',subtitle='MODEL_OWN_END'))

def replies(root=None,companion=None):
    return (response(base() if root is None else root,url=ROOT,ETag='"root"'),
            response(extra() if companion is None else companion,url=PRODUCTS,ETag='"products"'))


class CohereProductsTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_loader_merges_both_metadata_indexes_and_does_not_follow_articles(self):
        calls=[]
        def fetch(url):
            calls.append(url)
            return {ROOT:base(),PRODUCTS:extra()}[url]
        rows=feed_sources.load_index('cohere-blog',fetch)
        self.assertEqual(calls,[ROOT,PRODUCTS])
        self.assertEqual([row['title'] for row in rows],['MODEL_NOTICE','ROOT_NOTICE'])
        self.assertIn('MODEL_OWN_END',rows[0]['body'])
        self.assertNotIn('ROOT_OWN_END',rows[0]['body'])
        self.assertIn('ROOT_OWN_END',rows[1]['body'])
        self.assertEqual({row['_announcement_id'] for row in rows},{'cohere-blog:new','cohere-blog:old'})

    def test_overlap_is_exact_and_conflicting_ids_or_permalinks_fail_atomically(self):
        record=cohere_record('old',title='ROOT_NOTICE',subtitle='ROOT_OWN_END')
        for companion,count in ((products(record),1),(products(record,cohere_record('new')),2)):
            with self.subTest(count=count):
                rows=feed_sources.load_index('cohere-blog',lambda url:base() if url==ROOT else companion)
                self.assertEqual(len(rows),count)
                self.assertEqual(next(row for row in rows if row['_announcement_id']=='cohere-blog:old'),
                                 feed_sources.parse_index('cohere-blog',base())[0])
        for changed in ({**record,'title':'CONFLICT'}, {**record,'_id':'other'}):
            with self.subTest(changed=changed),self.assertRaisesRegex(ValueError,'conflicting'):
                feed_sources.load_index('cohere-blog',lambda url:base() if url==ROOT else products(changed))

    def test_companion_schema_byte_and_malformed_tail_guards_precede_output_limit(self):
        bad=[b'x'*(feed_sources.MAX_INDEX_BYTES+1),b'\xff',b'<html>Challenge</html>',
             flight(cohere_browse(cohere_record('new'))),
             products(cohere_record('valid'),cohere_record('bad',date='unknown'))]
        for companion in bad:
            with self.subTest(size=len(companion)),self.assertRaises((ValueError,UnicodeDecodeError)):
                feed_sources.load_index('cohere-blog',lambda url:base() if url==ROOT else companion)
        with mock.patch.object(feed_sources,'MAX_INDEX_ITEMS',1),self.assertRaisesRegex(ValueError,'keeping cached content'):
            feed_sources.load_index('cohere-blog',lambda url:base() if url==ROOT else bad[-1])

    def test_merged_result_keeps_the_existing_hundred_notice_bound(self):
        start=datetime(2026,10,1,tzinfo=timezone.utc)
        records=[cohere_record('post-'+str(index),date=(start+timedelta(minutes=index)).isoformat()) for index in range(160)]
        root=flight(cohere_browse(*records[:80]))
        companion=products(*records[80:])
        rows=feed_sources.load_index('cohere-blog',lambda url:root if url==ROOT else companion)
        self.assertEqual(len(rows),100)
        self.assertEqual([row['_announcement_id'] for row in rows],
                         ['cohere-blog:post-'+str(index) for index in reversed(range(60,160))])

    def test_root_only_validators_cannot_skip_changes_in_the_companion(self):
        current=source('cohere-blog')
        state={'request_key':dashboard.source_request_key(current),'etag':'"legacy-root"',
               'last_modified':'Sat, 10 Oct 2026 12:00:00 GMT','content_at':str(time.time()),
               'cache_available':'1','date_available':'1'}
        with requests(*replies()) as opener:
            first=dashboard.refresh_source(current,state)
        self.assertEqual(len(first.items),2)
        self.assertEqual((first.request_key,first.etag,first.last_modified),('','',''))
        self.assertTrue(first.feed_digest)
        self.assertEqual(opener.open.call_count,2)
        for call in opener.open.call_args_list:
            self.assertIsNone(call.args[0].get_header('If-none-match'))
            self.assertIsNone(call.args[0].get_header('If-modified-since'))
        changed=products(cohere_record('new',title='NEW_MODEL_REVISION',date='2026-10-10'))
        state.update(feed_digest=first.feed_digest)
        with requests(*replies(companion=changed)):
            second=dashboard.refresh_source(current,state)
        self.assertIsNotNone(second.items)
        self.assertNotEqual(first.feed_digest,second.feed_digest)
        with requests(*replies()) as opener:
            unchanged=dashboard.refresh_source(current,state)
        self.assertIsNone(unchanged.items)
        self.assertEqual(opener.open.call_count,2)

    def test_manual_refresh_applies_no_cache_to_both_bounded_requests(self):
        with requests(*replies()) as opener:
            dashboard.refresh_source(source('cohere-blog'),force=True)
        self.assertEqual([call.args[0].full_url for call in opener.open.call_args_list],[ROOT,PRODUCTS])
        for call in opener.open.call_args_list:
            self.assertEqual(call.args[0].get_header('Cache-control'),'no-cache')
            self.assertIsNone(call.args[0].get_header('If-none-match'))

    def test_an_unconditional_304_on_either_index_fails_without_retrying(self):
        for second in (False,True):
            error=urllib.error.HTTPError(PRODUCTS if second else ROOT,304,'Not modified',headers(),io.BytesIO())
            body=error.fp
            outcomes=(response(base(),url=ROOT),error) if second else (error,)
            with self.subTest(second=second),requests(*outcomes) as opener,self.assertRaisesRegex(ValueError,'304'):
                dashboard.refresh_source(source('cohere-blog'))
            self.assertEqual(opener.open.call_count,2 if second else 1)
            self.assertTrue(body.closed)

    def test_failed_companion_keeps_committed_bodies_flags_and_http_state(self):
        current=source('cohere-blog')
        with closing(dashboard.open_cache(':memory:')) as connection:
            initial=feed_sources.parse_index('cohere-blog',base())
            dashboard.cache_items(connection,current['id'],initial,
                http_state=dashboard.SourceRefresh(initial,'old-root-key','"old"'))
            row=dashboard.cached_items(connection,current['id'])[0]
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,current['id'],row,flag,True)
            original=connection.execute('SELECT * FROM items').fetchall()
            good=connection.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone()
            with requests(*replies(companion=b'<html>Challenge</html>')), \
                 mock.patch.object(dashboard,'collection_due',return_value=True):
                report=dashboard.refresh_once(connection,[current],timeout_seconds=2)
            self.assertEqual((report['updated'],report['failed']),(0,1))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),original)
            self.assertEqual(connection.execute('SELECT request_key,etag,last_modified,content_at FROM source_state').fetchone(),good)

    def test_successful_merge_keeps_existing_id_body_and_read_save_hide_state(self):
        current=source('cohere-blog')
        initial=[{**row,'source':current['title']} for row in feed_sources.parse_index('cohere-blog',base())]
        with closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,current['id'],initial)
            row=dashboard.cached_items(connection,current['id'])[0]
            identity=row['_item_id']
            for flag in ('read','saved','hidden'):
                dashboard.set_item_flag(connection,current['id'],row,flag,True)
            original=connection.execute('SELECT item_id,data,read,saved,hidden FROM items WHERE item_id=?',(identity,)).fetchone()
            with requests(*replies()):
                update=dashboard.refresh_source(current)
            dashboard.commit_source_refresh(connection,current,update)
            self.assertEqual(connection.execute('SELECT item_id,data,read,saved,hidden FROM items WHERE item_id=?',(identity,)).fetchone(),original)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0],2)
            added=next(row for row in dashboard.cached_items(connection,current['id']) if row['title']=='MODEL_NOTICE')
            self.assertEqual((added['_read'],added['_saved'],added['_hidden']),('0','0','0'))
            self.assertIn('MODEL_OWN_END',added['body'])

    def test_companion_work_uses_the_existing_cancellable_source_worker(self):
        entered=threading.Event()
        calls=[]
        def fetch(url,**options):
            calls.append(url)
            if url==ROOT:
                return base()
            self.assertEqual(url,PRODUCTS)
            owner=source_transport.current()
            self.assertIsNotNone(owner)
            entered.set()
            while True:
                owner.check()
                time.sleep(.001)
        worker=dashboard.BackgroundWorker(concurrency=1,max_pending=1)
        try:
            with mock.patch.object(dashboard,'fetch_url',side_effect=fetch):
                self.assertTrue(worker.submit(('source','cohere'),dashboard.refresh_prepared_source,source('cohere-blog')))
                self.assertTrue(entered.wait(2),'companion fetch did not start')
                worker.close()
                for thread in worker.threads:
                    thread.join(2)
            self.assertTrue(all(not thread.is_alive() for thread in worker.threads))
            self.assertEqual(calls,[ROOT,PRODUCTS])
            self.assertFalse(worker.pending)
            self.assertEqual(worker.poll(),[])
        finally:
            worker.close()
            for thread in worker.threads:
                thread.join(2)

    def test_only_cohere_request_identity_changes_with_the_composite_version(self):
        candidates=[source(provider) for provider in lab_sources.LAB_URLS]
        after=[dashboard.source_request_key(candidate) for candidate in candidates]
        old={key:value for key,value in feed_sources.INDEX_ARCHIVE_VERSIONS.items() if key!='cohere-blog'}
        with mock.patch.object(feed_sources,'INDEX_ARCHIVE_VERSIONS',old):
            before=[dashboard.source_request_key(candidate) for candidate in candidates]
        self.assertEqual([a!=b for a,b in zip(after,before)],
                         [candidate['provider']=='cohere-blog' for candidate in candidates])

    def test_owned_curses_reads_the_new_companion_body_and_preserves_save_auto_read(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-cohere-products-') as directory:
            root=Path(directory)
            config,cache=root/'config.toml',root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="cohere"\ntitle="COHERE_FIXTURE"\n'
                              'type="index"\nprovider="cohere-blog"\ngroup="AI labs & APIs"\nunread_days=0\n')
            bootstrap='''
import dashboard,json
from test_cohere_products import ROOT,PRODUCTS,base,extra
workers,seen=[],[]
initialize,draw=dashboard.BackgroundWorker.__init__,dashboard.draw
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def fetch(url,**options):
    assert url in (ROOT,PRODUCTS),'unexpected request'
    return base() if url==ROOT else extra()
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    source=args[1][args[2]]
    if source['id']=='cohere' and args[3]:
        item=args[3][args[4]]
        mark='MODEL' if item['title']=='MODEL_NOTICE' else 'ROOT'
        height,width=args[0].getmaxyx()
        cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
        if (mark+'_OWN_END').encode() in cells and mark not in seen:
            seen.append(mark)
            print('PRODUCT_READY_'+mark,flush=True)
    return result
dashboard.fetch_url=fetch
dashboard.BackgroundWorker.__init__=init
dashboard.draw=frame
dashboard.main()
for worker in workers:
    for thread in worker.threads:thread.join(2)
assert all(worker.closed for worker in workers)
assert not any(thread.is_alive() for worker in workers for thread in worker.threads)
print('PRODUCT_CLOSED_'+json.dumps(seen),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source('cohere')
                terminal.read_until(b'PRODUCT_READY_MODEL')
                terminal.write(b's\x1b[Cj')
                terminal.read_until(b'PRODUCT_READY_ROOT')
                terminal.write(b'q')
                terminal.read_until(b'PRODUCT_CLOSED_')
                self.assertEqual(terminal.wait(),0)
                self.assertIn(b'["MODEL", "ROOT"]',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)
            with closing(dashboard.open_cache(cache)) as connection:
                states={json.loads(data)['title']:(read,saved,hidden) for data,read,saved,hidden in
                        connection.execute('SELECT data,read,saved,hidden FROM items')}
            self.assertEqual(states,{'MODEL_NOTICE':(1,1,0),'ROOT_NOTICE':(0,0,0)})


if __name__=='__main__':
    unittest.main()
