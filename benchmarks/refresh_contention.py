"""Finite foreground refresh/draw work with real off-thread cache preparation.

Generated disposable archives only; no I/O delay injection or held worker.
Wall and calling-thread CPU timings are separate. GridWindow captures are not
native Ghostty paint. Busy threads prepare data but never touch the UI SQLite
handle. Cooperative mode serializes their CPU preparation, not network fetches.
This is a diagnostic comparison, not a machine-specific latency gate.
RSS pressure uses the actual refresh parser/digest/preparation path. Reader
pressure continuously prepares a 1 MiB article using the installed reader
policy, not ordinary user cadence; cleanup cancels unfinished reader work.
"""
import argparse
import contextlib
import curses
import hashlib
import html
import json
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time
from unittest import mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import item_cache
import dashboard
from benchmarks.queue_counts import NOW,seed
from benchmarks.reader_cpu import body_text
import reader_work
from item_store import BodyStore
from test_dashboard import GridWindow


class MeasuredConnection(dashboard.sqlite3.Connection):
    """Count Python DB-API calls, not extra SQL-to-Python trace callbacks."""
    probe_active=None
    def execute(self,*args,**kwargs):
        if self.probe_active:
            key=self.probe_active,'execute'
            self.probe_calls[key]=self.probe_calls.get(key,0)+1
        return super().execute(*args,**kwargs)
    def executemany(self,*args,**kwargs):
        if self.probe_active:
            key=self.probe_active,'executemany'
            self.probe_calls[key]=self.probe_calls.get(key,0)+1
        return super().executemany(*args,**kwargs)


@contextlib.contextmanager
def measured_cache(path):
    original=dashboard.sqlite3.connect
    def connect(*args,**kwargs):
        kwargs.setdefault('factory',MeasuredConnection)
        return original(*args,**kwargs)
    with mock.patch.object(dashboard.sqlite3,'connect',connect):
        connection=dashboard.open_cache(path)
    connection.probe_calls={}
    with contextlib.closing(connection):
        yield connection


def digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()


def pressure_items(number=0,count=625,large=True):
    article=('A full background article paragraph. '*15000)[:524288]
    return [{'title':f'Pressure {number} {i}','url':f'https://fixture.invalid/pressure/{number}/{i}',
             'body':f'<p>PRESSURE_{number}_{i} '+(article if large and i<3 else 'A complete article. '*200)+'</p>'}
            for i in range(count)]


def rss_pressure_payload(items):
    """Complete generated source input, rather than already-parsed records."""
    return ('<rss><channel>' + ''.join(
        '<item><title>' + html.escape(item['title']) + '</title><link>' + html.escape(item['url'])
        + '</link><description>' + html.escape(item['body']) + '</description></item>' for item in items)
        + '</channel></rss>').encode()


def preparation_cost(repetitions=5):
    if type(repetitions) is not int or not 1<=repetitions<=10:
        raise ValueError('preparation cost repetitions 1..10')
    reports=[]
    try:
        for name,data in (('small',pressure_items(count=20,large=False)),('bulk',pressure_items())):
            hashes=[]
            for cooperative in (False,True):
                samples=[]
                for _ in range(repetitions):
                    dashboard.clear_content_caches()
                    wall,cpu=time.perf_counter(),time.thread_time()
                    prepared=dashboard.prepare_cache_items('pressure-0',data,cooperative=cooperative)
                    samples.append({'wall_ms':(time.perf_counter()-wall)*1000,
                                    'thread_cpu_ms':(time.thread_time()-cpu)*1000})
                    complete=hashlib.sha256()
                    for row in prepared.rows:
                        complete.update(row.data.encode())
                        complete.update(repr((row.identity,row.summary,row.projection,row.review_digest)).encode())
                    hashes.append(complete.hexdigest())
                reports.append({'fixture':name,'records':len(data),'cooperative':cooperative,'samples':samples,
                                'summary':{field:statistics.median(row[field] for row in samples)
                                           for field in ('wall_ms','thread_cpu_ms')},'complete_sha256':hashes[-1]})
            assert len(set(hashes))==1,'preparation policy changed complete rows'
    finally:
        dashboard.clear_content_caches()
    return reports


def legacy_write(connection,prepared,start,now):
    """Original ordered executemany, diagnostic oracle only."""
    connection.executemany(dashboard.ITEM_UPSERT_SQL,(
        (prepared.source_id,row.identity,start+position,row.data,now,row.summary,prepared.summary_version,
         *row.projection,row.review_digest,row.review_digest,row.review_digest)
        for position,row in enumerate(prepared.rows)
    )).close()


def probe(count=5000,source_count=8,repetitions=5,busy=0,switch_ms=None,legacy=False,capture=False,attribute_pages=False,cooperative=False,parse_pressure=False,reader_pressure=None):
    if (any(type(value) is not int for value in (count,source_count,repetitions,busy)) or
            not source_count<=count<=15000 or not 3<=source_count<=40 or
            not 1<=repetitions<=10 or busy not in (0,1,3)):
        raise ValueError('records source-count..15000, sources 3..40, repetitions 1..10, busy 0/1/3')
    if switch_ms is not None and not .1<=switch_ms<=5:
        raise ValueError('switch-ms must be in 0.1..5')
    if parse_pressure and not cooperative:
        raise ValueError('parse pressure requires the current cooperative worker policy')
    if reader_pressure is not None and (reader_pressure not in ('token','hyphens','paragraph') or busy>1 or parse_pressure):
        raise ValueError('reader pressure requires one supported reader and no RSS pressure')
    with tempfile.TemporaryDirectory(prefix='signal-dash-refresh-contention-') as directory, \
         measured_cache(Path(directory)/'cache.sqlite3') as connection, \
         contextlib.closing(BodyStore(connection)) as bodies,contextlib.ExitStack() as stack:
        if legacy:
            stack.enter_context(mock.patch.object(item_cache,'upsert_prepared_items',legacy_write))
        stack.callback(dashboard.clear_content_caches)
        stack.enter_context(mock.patch.object(dashboard.time,'time',lambda:NOW))
        stack.enter_context(mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True))
        original_switch=sys.getswitchinterval()
        if switch_ms is not None:
            sys.setswitchinterval(switch_ms/1000)
            stack.callback(sys.setswitchinterval,original_switch)
        sources=seed(connection,count,source_count,True)
        with connection:
            connection.execute('UPDATE items SET read=(position%4=0),saved=(position%7=0),hidden=(position%29=0)')
        physical=tuple(sources)
        identity=physical[0]['id']
        originals=[json.loads(row[0]) for row in connection.execute('SELECT data FROM items WHERE source_id=? ORDER BY position',(identity,))]
        flag_hash=digest(connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall())
        with contextlib.closing(dashboard.make_queue_store(connection,sources,bodies)) as store:
            page_parts=[]
            if attribute_pages:
                def attributed(name,function):
                    def wrapped(*args,**kwargs):
                        if connection.probe_active!='draw':
                            return function(*args,**kwargs)
                        wall,cpu=time.perf_counter(),time.thread_time()
                        try:return function(*args,**kwargs)
                        finally:
                            page_parts.append({'part':name,'wall_ms':(time.perf_counter()-wall)*1000,
                                               'thread_cpu_ms':(time.thread_time()-cpu)*1000})
                    return wrapped
                for name in ('load_keys','page_cost'):
                    stack.enter_context(mock.patch.object(store,name,attributed(name,getattr(store,name))))
            store.tick(NOW);expected=store.counts()
            for source in physical:
                source['_items']=store.rows(source_id=source['id'],raw=True)
                source['_display_items']=store.rows(source_id=source['id'])
            dashboard.add_combined_views(sources,store)
            selected=next(i for i,source in enumerate(sources) if source.get('view')=='today')
            rows=sources[selected]['_items']
            layout=stack.enter_context(contextlib.closing(dashboard.ReaderLayout()))
            window=GridWindow(180,40)
            def draw():
                return dashboard.draw(window,sources,selected,rows,0,0,'Generated refresh comparison','items','post',[],reader_layout=layout)
            draw()
            prepared=[dashboard.prepare_cache_items(identity,[{**item,'body':f'<p>VERSION_{generation}_{index}_OWN_END</p>'}
                      for index,item in enumerate(originals)]) for generation in range(repetitions)]
            stop=threading.Event()
            ready=[threading.Event() for _ in range(busy)]
            work=[0]*busy
            failures=[]
            reader_jobs=[None]*busy
            payloads={}
            if parse_pressure:
                for number in range(busy):
                    payloads[f'https://fixture.invalid/pressure-feed/{number}']=rss_pressure_payload(pressure_items(number))
                def fixture_fetch(url,**options):
                    if url not in payloads:
                        raise AssertionError('network forbidden')
                    return payloads[url]
                stack.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=fixture_fetch))
            def pressure(number):
                source_id=f'pressure-{number}'
                data=None if parse_pressure or reader_pressure else pressure_items(number)
                source={'id':source_id,'title':source_id,'type':'rss',
                        'url':f'https://fixture.invalid/pressure-feed/{number}'}
                if reader_pressure:
                    reader_jobs[number]=reader_work.BodyJob(width=106,body='<p>READER_OWN_START</p><p>'+
                        body_text(reader_pressure,1024*1024)+'</p><p>READER_OWN_END</p>')
                ready[number].set()
                try:
                    while not stop.is_set():
                        if reader_pressure:
                            outcome=reader_work.prepare(reader_jobs[number],dashboard.reader_body_text)
                            if outcome is None:
                                break
                            assert outcome.readable,'reader pressure became unreadable'
                        elif parse_pressure:
                            dashboard.refresh_prepared_source(source)
                        elif cooperative:
                            dashboard.prepare_source_items(source_id,data)
                        else:
                            dashboard.prepare_cache_items(source_id,data)
                        work[number]+=1
                except Exception as error:
                    failures.append(type(error).__name__)
            threads=[threading.Thread(target=pressure,args=(i,),daemon=True) for i in range(busy)]
            for thread in threads:thread.start()
            timings=[]
            def measure(name,function,*args,**kwargs):
                connection.probe_active=name
                wall,cpu=time.perf_counter(),time.thread_time()
                try:return function(*args,**kwargs)
                finally:
                    timings[-1][name]={'wall_ms':(time.perf_counter()-wall)*1000,
                                      'thread_cpu_ms':(time.thread_time()-cpu)*1000}
                    connection.probe_active=None
            frames=[]
            started=time.perf_counter()
            try:
                assert all(event.wait(3) for event in ready),'background preparation did not start'
                for update in prepared:
                    timings.append({})
                    before=store.cache_stats()
                    snapshot=measure('before',store.source_snapshot,identity,update)
                    measure('commit',dashboard.cache_items,connection,identity,update,30)
                    measure('after',store.source_changed,snapshot)
                    measure('draw',draw)
                    after=store.cache_stats()
                    timings[-1]['page_queries']=after['page_queries']-before['page_queries']
                    timings[-1]['decoded_rows']=after['decoded_rows']-before['decoded_rows']
                    timings[-1]['background_preparations']=list(work)
                    assert timings[-1]['page_queries']<=1,'one-page fixture caused repeated page reads'
                    assert timings[-1]['decoded_rows']<=source_count*store.page_size,'unbounded metadata decoding'
                    frames.append(digest(window.cells))
                assert not failures,failures
            finally:
                stop.set()
                for job in reader_jobs:
                    if job is not None:job.cancelled.set()
                for thread in threads:thread.join(5)
            elapsed=time.perf_counter()-started
            assert all(not thread.is_alive() for thread in threads),'preparation worker did not close'
            assert store.counts()==expected==store._count_values(),'badge parity failed'
            assert digest(connection.execute('SELECT source_id,item_id,read,saved,hidden FROM items ORDER BY source_id,item_id').fetchall())==flag_hash
            archive=digest(connection.execute('SELECT source_id,item_id,position,data,read,saved,hidden,summary FROM items ORDER BY source_id,item_id').fetchall())
            layout.close()
        dashboard.clear_content_caches()
        return {'records':count,'sources':source_count,'busy_threads':busy,'writer':'row' if legacy else 'values',
                'cooperative':cooperative,
                'parse_pressure':parse_pressure,
                'reader_pressure':reader_pressure,
                'pressure_payload_bytes':[len(value) for value in payloads.values()],
                'switch_ms':sys.getswitchinterval()*1000,
                'elapsed_seconds':elapsed,'samples':timings,'frames':frames,
                **({'page_parts':page_parts} if attribute_pages else {}),
                **({'last_frame':{'width':180,'height':40,'cells':window.cells}} if capture else {}),
                'db_api_calls_by_operation':{f'{operation}.{method}':n for (operation,method),n in connection.probe_calls.items()},'background_preparations':work,
                'all_workers_closed':True,'full_count_parity':True,'flags_unchanged':True,'archive_sha256':archive,
                'summary':{name:{field:round(statistics.median(row[name][field] for row in timings),3)
                                 for field in ('wall_ms','thread_cpu_ms')} for name in ('before','commit','after','draw')}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--records',type=int,default=5000)
    parser.add_argument('--sources',type=int,default=8)
    parser.add_argument('--repetitions',type=int,default=5)
    parser.add_argument('--busy',type=int,nargs='+',default=[0,1,3])
    parser.add_argument('--switch-ms',type=float,help='temporary interpreter comparison; restores original on exit')
    parser.add_argument('--legacy-writer',action='store_true',help='diagnostic original executemany oracle, not a runtime setting')
    parser.add_argument('--capture',action='store_true',help='include the final generated grid for visual review; not native pixels')
    parser.add_argument('--attribute-pages',action='store_true',help='coarse cold-page part timings; adds Python timer overhead')
    parser.add_argument('--cooperative',action='store_true',help='source worker CPU fairness policy; control is unyielding')
    parser.add_argument('--parse-pressure',action='store_true',help='exercise real RSS parse/digest/preparation, not prepared inputs; requires --cooperative')
    parser.add_argument('--reader-pressure',choices=('token','hyphens','paragraph'),help='one actual 1 MiB reader formatter instead of source CPU pressure')
    parser.add_argument('--prepare-cost',action='store_true',help='separate fixed-work source preparation comparison after pressure workers stop')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if len(args.busy)>3 or any(value not in (0,1,3) for value in args.busy):parser.error('busy 0/1/3')
    if args.parse_pressure and not args.cooperative:parser.error('--parse-pressure requires --cooperative')
    if args.reader_pressure and (args.parse_pressure or any(value>1 for value in args.busy)):
        parser.error('--reader-pressure requires --busy 0 1 and no --parse-pressure')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be in the system temporary directory')
    def forbidden(*args,**kwargs):raise AssertionError('network forbidden')
    with mock.patch.object(dashboard,'fetch_url',forbidden):
        results=[probe(args.records,args.sources,args.repetitions,busy,args.switch_ms,args.legacy_writer,args.capture,args.attribute_pages,args.cooperative,args.parse_pressure,args.reader_pressure) for busy in args.busy]
    assert len({row['archive_sha256'] for row in results})==1,'pressure altered the archive'
    assert all(row['frames']==results[0]['frames'] for row in results),'pressure altered drawn content'
    report={'scope':__doc__,'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,
            'source_hashes':{name:hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                             for name in ('dashboard.py','queue_store.py','reader_work.py','rss_sources.py')},
            'probe_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'results':results}
    if args.prepare_cost:
        report['preparation_cost']=preparation_cost(args.repetitions)
    if args.output:args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'python':report['python'],'results':[{key:row[key] for key in ('busy_threads','writer','cooperative','switch_ms','elapsed_seconds','summary','background_preparations','db_api_calls_by_operation')} for row in results]},indent=2))


if __name__=='__main__':main()
