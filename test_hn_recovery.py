"""Recover the configured HNRSS window without weakening filters or flags."""
import contextlib
from datetime import datetime,timezone
from email.utils import format_datetime
import html
import io
import json
import os
from pathlib import Path
import select
import ssl
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
from urllib.parse import parse_qs,urlsplit

import dashboard
import hn_recovery
import source_transport
from test_http_cache import requests,response,headers
from test_dashboard import TerminalHarness
from test_refresh_budget import LimitedWorker


SOURCE={'id':'hacker-news','title':'Hacker News','type':'rss',
        'url':'https://hnrss.org/frontpage?points=150&count=10'}


def hit(identity='12345',title='Useful model &amp; tools',*,stamp=None,points=150,**values):
    stamp=int(time.time())-60 if stamp is None else stamp
    return {'objectID':identity,'title':title,'url':'https://fixture.invalid/story/'+identity,
            'author':'fixture-author','points':points,'num_comments':25,
            'created_at_i':stamp,'created_at':datetime.fromtimestamp(stamp,timezone.utc).isoformat().replace('+00:00','Z'),
            'story_text':None,'_tags':['story','front_page'],**values}


def payload(*hits,count=10,**values):
    return json.dumps({'hits':list(hits),'page':0,'hitsPerPage':count,'nbHits':len(hits),**values}).encode()


class HnRecoveryTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_timeout_recovers_a_filtered_frontpage_without_article_or_media_requests(self):
        with requests(TimeoutError('fixture read timed out'),response(payload(hit()))) as opener:
            update=dashboard.refresh_source(dict(SOURCE))
        self.assertEqual(opener.open.call_count,2)
        self.assertTrue(opener.open.call_args_list[1].args[0].full_url.startswith('https://hn.algolia.com/api/v1/search_by_date?'))
        self.assertEqual(update.items[0]['title'],'Useful model & tools')
        self.assertEqual(update.items[0]['url'],'https://fixture.invalid/story/12345')
        self.assertIn('150',update.items[0]['body'])
        self.assertEqual((update.request_key,update.etag,update.last_modified),('','',''))

    def test_healthy_rss_and_matching_304_stay_one_request(self):
        rss=b'<rss><channel><item><title>Primary</title><link>https://fixture.invalid/primary</link></item></channel></rss>'
        with requests(response(rss,url=SOURCE['url'],ETag='"primary"')) as opener:
            update=dashboard.refresh_source(SOURCE)
        self.assertEqual(opener.open.call_count,1)
        state={'request_key':update.request_key,'etag':update.etag,'cache_available':'1','content_at':str(time.time())}
        with requests(urllib.error.HTTPError(SOURCE['url'],304,'',headers(ETag='"primary"'),io.BytesIO())) as opener:
            unchanged=dashboard.refresh_source(SOURCE,state)
        self.assertEqual(opener.open.call_count,1)
        self.assertIsNone(unchanged.items)

    def test_supported_server_failures_and_wrapped_timeout_recover_once(self):
        failures=[urllib.error.HTTPError(SOURCE['url'],code,'',{},io.BytesIO(b'PRIVATE_ERROR')) for code in (500,502,503,504)]
        failures.append(urllib.error.URLError(TimeoutError('PRIVATE_TIMEOUT')))
        for error in failures:
            with self.subTest(error=type(error).__name__,code=getattr(error,'code',None)), \
                 requests(error,response(payload(hit()))) as opener:
                update=dashboard.refresh_source(SOURCE)
                self.assertEqual(opener.open.call_count,2)
                self.assertTrue(update.feed_digest)
            if isinstance(error,urllib.error.HTTPError):
                self.assertTrue(error.closed)

    def test_auth_rate_limit_tls_cancellation_and_unknown_failures_are_not_retried(self):
        failures=[urllib.error.HTTPError(SOURCE['url'],code,'',{},None) for code in (401,403,404,408,429)]
        failures.extend((urllib.error.URLError(ssl.SSLCertVerificationError('cert verification')),
                         source_transport.SourceCancelled('closed'),RuntimeError('untyped timeout'),
                         urllib.error.URLError('unknown network error')))
        for error in failures:
            with self.subTest(error=type(error).__name__,code=getattr(error,'code',None)),requests(error) as opener:
                with self.assertRaises(type(error)):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(opener.open.call_count,1)

    def test_invalid_primary_feed_is_not_masked_by_recovery(self):
        with requests(response(b'<html>bad primary body</html>')) as opener:
            with self.assertRaises(ValueError):
                dashboard.refresh_source(SOURCE)
            self.assertEqual(opener.open.call_count,1)

    def test_conditional_headers_do_not_cross_origins_and_force_only_carries_cache_control(self):
        state={'request_key':dashboard.source_request_key(SOURCE),'etag':'"rss-only"',
               'last_modified':'Wed, 14 Oct 2026 12:00:00 GMT','cache_available':'1','content_at':str(time.time())}
        for force in (False,True):
            with self.subTest(force=force),requests(TimeoutError(),response(payload(hit()),ETag='"api-only"')) as opener:
                update=dashboard.refresh_source(SOURCE,state,force=force)
                primary,alternate=[call.args[0] for call in opener.open.call_args_list]
                self.assertEqual(primary.get_header('If-none-match'),None if force else '"rss-only"')
                self.assertIsNone(alternate.get_header('If-none-match'))
                self.assertIsNone(alternate.get_header('If-modified-since'))
                self.assertEqual(alternate.get_header('Cache-control'),'no-cache' if force else None)
                self.assertEqual((update.request_key,update.etag,update.last_modified),('','',''))

    def test_304_revalidation_retry_never_adds_a_third_recovery_request(self):
        state={'request_key':dashboard.source_request_key(SOURCE),'etag':'"old"',
               'cache_available':'1','content_at':str(time.time())}
        changed=urllib.error.HTTPError(SOURCE['url'],304,'',headers(ETag='"different"'),io.BytesIO())
        with requests(changed,TimeoutError(),response(payload(hit()))) as opener:
            with self.assertRaises(TimeoutError):
                dashboard.refresh_source(SOURCE,state)
            self.assertEqual(opener.open.call_count,2)

    def test_recovery_failure_or_unconditional_304_never_retries_again(self):
        for alternate in (TimeoutError(),urllib.error.HTTPError(hn_recovery.ENDPOINT,304,'',{},io.BytesIO()),
                          response(b'not json'),response(payload(hit(points=149)))):
            with self.subTest(kind=type(alternate).__name__),requests(TimeoutError(),alternate) as opener:
                with self.assertRaises((TimeoutError,ValueError)):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(opener.open.call_count,2)

    def test_closing_after_primary_timeout_prevents_any_later_helper_launch(self):
        with contextlib.closing(source_transport.SourceTransport()) as owner,owner.activate():
            original=owner.processes.run
            def timeout(*args,**kwargs):
                if owner.processes._closed.is_set():
                    return original(*args,**kwargs)
                owner.close()
                raise TimeoutError('owned primary timeout')
            with mock.patch.object(owner.processes,'run',side_effect=timeout) as run, \
                 mock.patch('image_previews.subprocess.Popen') as launch:
                with self.assertRaises(source_transport.SourceCancelled):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(run.call_count,2)
                launch.assert_not_called()

    def test_unknown_custom_scope_and_other_sources_never_use_hn_recovery(self):
        for url in ('https://hnrss.org/frontpage?points=150&q=AI','https://hnrss.org/newest?points=150',
                    'https://other.invalid/frontpage?points=150','https://hnrss.org/frontpage?count=101'):
            with self.subTest(url=url),requests(TimeoutError()) as opener:
                with self.assertRaises(TimeoutError):
                    dashboard.refresh_source({**SOURCE,'url':url})
                self.assertEqual(opener.open.call_count,1)

    def test_unchanged_recovery_reuses_snapshot_and_force_reimports_the_complete_window(self):
        data=payload(hit())
        with requests(TimeoutError(),response(data)):
            first=dashboard.refresh_source(SOURCE)
        state={'cache_available':'1','date_available':'1','feed_digest':first.feed_digest}
        with requests(TimeoutError(),response(data)):
            second=dashboard.refresh_source(SOURCE,state)
        self.assertIsNone(second.items)
        with requests(TimeoutError(),response(data)):
            forced=dashboard.refresh_source(SOURCE,state,force=True)
        self.assertEqual(forced.items,first.items)
        self.assertEqual(forced.feed_digest,first.feed_digest)

    def test_only_recognized_hnrss_request_keys_change(self):
        current=dashboard.source_request_key(SOURCE)
        with mock.patch.object(hn_recovery,'options',return_value=None):
            self.assertNotEqual(dashboard.source_request_key(SOURCE),current)
        for url in ('https://example.invalid/feed','https://hnrss.org/frontpage?q=AI'):
            row={**SOURCE,'url':url}
            before=dashboard.source_request_key(row)
            with mock.patch.object(hn_recovery,'VERSION','another'):
                self.assertEqual(dashboard.source_request_key(row),before)

    def test_legacy_identity_flags_and_selection_survive_recovery_without_schema_changes(self):
        raw=[hit(str(index),title=f'Own story {index}',stamp=int(time.time())-60-index) for index in range(3)]
        legacy=[{'title':row['title'],'url':row['url'],'body':'LEGACY_BODY','_kind':'feed','source':SOURCE['title'],
                 'published':format_datetime(datetime.fromtimestamp(row['created_at_i'],timezone.utc)),'video':''} for row in raw]
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection,SOURCE['id'],legacy)
            for flag,index in (('read',0),('saved',0),('hidden',2)):
                dashboard.set_item_flag(connection,SOURCE['id'],legacy[index],flag,True)
            before=connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall()
            schema=connection.execute('PRAGMA table_info(items)').fetchall()
            with requests(TimeoutError(),response(payload(*raw))):
                update=dashboard.refresh_source(SOURCE)
            dashboard.commit_source_refresh(connection,SOURCE,update)
            self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden FROM items ORDER BY item_id').fetchall(),before)
            self.assertEqual(connection.execute('PRAGMA table_info(items)').fetchall(),schema)
            stored=dashboard.cached_items(connection,SOURCE['id'])
            self.assertEqual(dashboard.selected_item_index(stored,{**legacy[1],'_source_id':SOURCE['id'],
                                                                 '_item_id':dashboard.item_id(SOURCE['id'],legacy[1])}),1)
            last_good=connection.execute('SELECT * FROM items').fetchall()
            for data in (b'bad JSON',payload(hit(points=149)),payload(hit(),nbHits=10)):
                with requests(TimeoutError(),response(data)),self.assertRaises(ValueError):
                    dashboard.refresh_source(SOURCE)
                self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),last_good)


class HnContractTests(unittest.TestCase):
    def test_only_canonical_known_options_qualify(self):
        self.assertEqual(hn_recovery.options(SOURCE['url']),hn_recovery.Frontpage(points=150,count=10))
        self.assertEqual(hn_recovery.options('https://hnrss.org/frontpage'),hn_recovery.Frontpage())
        self.assertEqual(hn_recovery.options('https://hnrss.org/frontpage?points=0&comments=25&count=100&link=comments'),
                         hn_recovery.Frontpage(points=0,comments=25,count=100,link='comments'))
        for url in ('http://hnrss.org/frontpage','https://hnrss.org:443/frontpage','https://hnrss.org.evil.invalid/frontpage',
                    'https://user:secret@hnrss.org/frontpage','https://hnrss.org/frontpage#part',
                    'https://hnrss.org/frontpage?count=0','https://hnrss.org/frontpage?count=101',
                    'https://hnrss.org/frontpage?count=10&count=20','https://hnrss.org/frontpage?count=١٠',
                    'https://hnrss.org/frontpage?points=-1','https://hnrss.org/frontpage?points=150.0',
                    'https://hnrss.org/frontpage?points=','https://hnrss.org/frontpage?q=AI',
                    'https://hnrss.org/frontpage?description=0','https://hnrss.org/frontpage?link=other',
                    'https://hnrss.org/\nfrontpage','https://hnrss.org/frontpage?count=10&'):
            with self.subTest(url=url):
                self.assertIsNone(hn_recovery.options(url))

    def test_query_matches_inclusive_thresholds_and_exact_seven_day_guard(self):
        spec=hn_recovery.Frontpage(points=150,comments=25,count=10)
        query=parse_qs(urlsplit(hn_recovery.api_url(spec,2000000)).query)
        self.assertEqual(query,{'tags':['front_page'],'hitsPerPage':['10'],
                               'numericFilters':['points>=150,num_comments>=25,created_at_i>=1395200']})
        good=hit(stamp=1395200,points=150,num_comments=25)
        self.assertEqual(len(hn_recovery.parse(payload(good),spec,2000000)),1)
        for changed in (hit(stamp=1395199),hit(stamp=1395200,points=149),hit(stamp=1395200,num_comments=24)):
            with self.subTest(changed=changed),self.assertRaises(ValueError):
                hn_recovery.parse(payload(changed),spec,2000000)

    def test_complete_selfpost_and_discussion_link_survive_without_media_or_article_fetching(self):
        text='<p>OWN_BEGIN &amp; context</p>'+'<p>Complete context.</p>'*10000+'<p>OWN_END</p>'
        record=hit(story_text=text,url=None)
        row=hn_recovery.parse(payload(record),hn_recovery.options(SOURCE['url']),time.time())[0]
        self.assertTrue(row['body'].startswith(html.unescape(text)))
        self.assertIn('OWN_END',row['body'])
        self.assertEqual(row['url'],'https://news.ycombinator.com/item?id=12345')
        self.assertEqual(row['author'],'fixture-author')
        self.assertEqual(row['title'],'Useful model & tools')
        spec=hn_recovery.Frontpage(points=150,count=10,link='comments')
        self.assertEqual(hn_recovery.parse(payload(hit()),spec,time.time())[0]['url'],row['url'])

    def test_malformed_or_partial_windows_are_rejected_not_silently_sliced(self):
        record=hit()
        for data in (b'null',b'[]',b'{}',payload(record,page=1),payload(record,hitsPerPage=20),
                     payload(record,nbHits=10),payload(record,nbHits=True),payload(record,record),
                     payload(record,hit('second',stamp=record['created_at_i']+1))):
            with self.subTest(data=data[:100]),self.assertRaises(ValueError):
                hn_recovery.parse(data,hn_recovery.options(SOURCE['url']),time.time())
        self.assertEqual(hn_recovery.parse(payload(),hn_recovery.options(SOURCE['url']),time.time()),[])
        with self.assertRaisesRegex(ValueError,'8 MiB'):
            hn_recovery.parse(b' '*(hn_recovery.MAX_BYTES+1),hn_recovery.options(SOURCE['url']),time.time())

    def test_malformed_scope_dates_and_unsafe_links_do_not_publish_partial_stories(self):
        for change in ({'points':149},{'points':True},{'num_comments':-1},{'_tags':['story']},
                       {'objectID':'../../bad'},{'created_at':'not a day'},{'created_at':'2026-10-15'},
                       {'created_at_i':0},{'author':[]},{'story_text':5},{'url':'file:///private/secret'},
                       {'url':'https://user:secret@fixture.invalid/story'},{'url':'https://fixture.invalid:bad/story'},
                       {'url':'javascript:alert(1)'},{'url':'/relative'},{'title':''}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                hn_recovery.parse(payload(hit(**change)),hn_recovery.options(SOURCE['url']),time.time())


class HnHostBudgetTests(unittest.TestCase):
    def test_both_primary_and_recovery_hosts_keep_the_existing_two_job_budget(self):
        rows=[dict(SOURCE),{**SOURCE,'id':'primary-other','url':'https://hnrss.org/frontpage?q=other'},
              {**SOURCE,'id':'primary-third','url':'https://hnrss.org/frontpage?q=third'},
              {**SOURCE,'id':'api-one','url':'https://hn.algolia.com/one'},
              {**SOURCE,'id':'api-two','url':'https://hn.algolia.com/two'},
              {**SOURCE,'id':'unrelated','url':'https://other.invalid/feed'}]
        schedule,worker=dashboard.RefreshSchedule(rows,now=0),LimitedWorker(3)
        for pair in (('primary-other','primary-third'),('api-one','api-two')):
            worker.pending={('refresh',identity) for identity in pair}
            self.assertTrue(schedule.host_full(worker,rows[0]))
            self.assertFalse(schedule.host_full(worker,rows[-1]))
        worker.pending={('refresh','primary-other'),('refresh','api-one')}
        self.assertFalse(schedule.host_full(worker,rows[0]),'one slot on each host is still free')
        worker.pending={('refresh',SOURCE['id']),('refresh','primary-other')}
        self.assertTrue(schedule.host_full(worker,rows[2]))
        worker.pending={('refresh',SOURCE['id']),('refresh','api-one')}
        self.assertTrue(schedule.host_full(worker,rows[4]))


class HnControllerTests(unittest.TestCase):
    def test_owned_timeout_recovery_keeps_navigation_own_bodies_selection_and_flags(self):
        now=int(time.time())
        raw=[hit(str(index),title=f'Own story {index}',stamp=now-60-index,story_text=f'<p>NEW_BODY_{index}_END</p>')
             for index in range(4)]
        legacy=[{'title':row['title'],'url':row['url'],'body':f'OLD_BODY_{index}_END','_kind':'feed',
                 'source':SOURCE['title'],'published':format_datetime(datetime.fromtimestamp(row['created_at_i'],timezone.utc)),
                 'video':''} for index,row in enumerate(raw)]
        with tempfile.TemporaryDirectory(prefix='signal-dash-hn-ui-') as directory:
            root=Path(directory)
            config,cache,held,api=root/'config.toml',root/'cache.sqlite3',root/'primary-held.json',root/'api-called'
            config.write_text('[[sources]]\nid="hacker-news"\ntitle="Hacker News"\ntype="rss"\n'
                              f'url="{SOURCE["url"]}"\ngroup="Daily brief"\n')
            source=dashboard.load_sources(config)[0]
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                key=dashboard.source_request_key(source)
                dashboard.cache_items(connection,SOURCE['id'],legacy,
                                      http_state=dashboard.SourceRefresh(legacy,key,attempt_key=key))
                for flag,index in (('read',0),('saved',0),('hidden',3)):
                    dashboard.set_item_flag(connection,SOURCE['id'],legacy[index],flag,True)
            helper=f'''
import json,os,sys,time
from pathlib import Path
packet=json.loads(sys.stdin.buffer.read())
url=packet['url']
if url=={SOURCE['url']!r}:
    Path({str(held)!r}).write_text(json.dumps({{'pid':os.getpid()}}))
    time.sleep(5)
elif url.startswith('https://hn.algolia.com/api/v1/search_by_date?'):
    assert 'If-None-Match' not in packet['headers'] and 'If-Modified-Since' not in packet['headers']
    Path({str(api)!r}).touch()
    sys.stdout.buffer.write({payload(*raw)!r})
    sys.stdout.buffer.flush()
    sys.stderr.write(json.dumps({{'status':'ok','metadata':{{}}}}))
    sys.stderr.flush()
else:
    raise AssertionError('unexpected owned request')
'''
            bootstrap=f'''
import json,sys,time
from pathlib import Path
import dashboard,source_transport
stats={{'busy_input':False,'requests':0}};workers=[]
initialize,transport,schedule,draw=dashboard.BackgroundWorker.__init__,source_transport.SourceTransport.__init__,dashboard.RefreshSchedule,dashboard.draw
def worker(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def supervised(self,*args,**kwargs):
    transport(self,timeout=.5)
def deferred(*args,**kwargs):
    result=schedule(*args,**kwargs)
    result.next_due=dict.fromkeys(result.next_due,float('inf'))
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    if args[1][args[2]].get('id')=='hacker-news' and args[3]:
        selected=args[3][args[4]]
        if selected['title']=='Own story 2':
            height,width=args[0].getmaxyx()
            cells=b'\\n'.join(args[0].instr(row,0,width-1) for row in range(height))
            if b'OLD_BODY_2_END' in cells and 'before' not in stats:
                stats['before']=selected['_item_id']
                owner=sys._getframe(1).f_locals['self'].worker._source_transport.processes
                pid=json.loads(Path({str(held)!r}).read_text())['pid']
                stats['busy_input']=any(process.pid==pid and owner._exit_status(process) is None for process in tuple(owner._active))
                print('HN_BUSY_INPUT_READY',flush=True)
            if b'NEW_BODY_2_END' in cells and 'after' not in stats:
                stats.update(after=selected['_item_id'],focus=args[7])
                print('HN_RECOVERY_READY',flush=True)
    return result
dashboard.BackgroundWorker.__init__=worker
source_transport.SourceTransport.__init__=supervised
source_transport.helper_command=lambda:[sys.executable,'-c',{helper!r}]
dashboard.RefreshSchedule=deferred
dashboard.draw=frame
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
print('HN_CONTROLLER_FINAL='+json.dumps(stats),flush=True)
'''
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'SOURCES')
                terminal.select_source(SOURCE['id'])
                terminal.write(b'\tj')
                terminal.read_until(b'OLD_BODY_1_END')
                terminal.write(b'r')
                deadline=time.monotonic()+3
                while not held.exists() and time.monotonic()<deadline:
                    ready,_,_=select.select([terminal.master],[],[],.01)
                    if ready:
                        terminal.output.extend(os.read(terminal.master,65536))
                if not held.exists():
                    terminal.write(b'q')
                    terminal.wait()
                    self.fail('owned primary helper did not start: '+terminal.output[-3000:].decode('utf-8','replace'))
                terminal.write(b'j')
                terminal.read_until(b'HN_BUSY_INPUT_READY')
                terminal.read_until(b'HN_RECOVERY_READY')
                terminal.write(b'q')
                terminal.read_until(b'HN_CONTROLLER_FINAL=')
                self.assertEqual(terminal.wait(),0)
                stats=json.loads(terminal.output.split(b'HN_CONTROLLER_FINAL=',1)[1].splitlines()[0])
                self.assertNotIn(b'ResourceWarning',terminal.output)
                self.assertNotIn(b'Traceback',terminal.output)
            self.assertTrue(stats['busy_input'],stats)
            self.assertEqual(stats['before'],stats['after'])
            self.assertEqual(stats['focus'],'items')
            self.assertTrue(stats['workers_closed'])
            self.assertTrue(api.exists())
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                flags={row[0]:row[1:] for row in connection.execute('SELECT item_id,read,saved,hidden FROM items')}
                self.assertEqual(len(flags),4)
                self.assertEqual(flags[dashboard.item_id(SOURCE['id'],legacy[0])],(1,1,0))
                self.assertEqual(flags[dashboard.item_id(SOURCE['id'],legacy[1])],(1,0,0))
                self.assertEqual(flags[dashboard.item_id(SOURCE['id'],legacy[3])],(0,0,1))


if __name__=='__main__':
    unittest.main()
