#!/usr/bin/env python3
"""Finite offline Today page/draw probe with independent full-window parity.

Generated archives only; no private config/cache, accounts, network or media.
Counts/file caches are warm and decoded pages are reset before draw samples.
No native Ghostty latency, RSS or sustained-session claims.
"""
import argparse
import contextlib
import curses
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest import mock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--counts',type=int,nargs='+',default=[5000,15000])
    parser.add_argument('--sources',type=int,default=28)
    parser.add_argument('--repetitions',type=int,default=3)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    if (not 2 <= args.sources <= 100 or not 1 <= args.repetitions <= 10 or
            any(not max(100,args.sources) <= count <= 50000 for count in args.counts)):
        parser.error('use 2..100 sources, 1..10 repetitions and 100..50000 records, at least the source count')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be inside the system temporary directory')
    repo = args.repo.resolve()
    sys.path.insert(0,str(repo))
    import dashboard
    from benchmarks.queue_counts import archive_digest, seed, NOW
    from item_store import BodyStore, item_body
    from test_dashboard import GridWindow

    def fixture(count):
        with tempfile.TemporaryDirectory(prefix='signal-dash-today-pages-') as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory)/'fixture.sqlite3')) as connection, \
             contextlib.closing(BodyStore(connection)) as bodies:
            sources = seed(connection,count,args.sources,True)
            original,changes = archive_digest(connection),connection.total_changes
            with contextlib.closing(dashboard.make_queue_store(connection,sources,bodies)) as store, \
                 mock.patch.object(dashboard.time,'time',lambda:NOW), \
                 mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                store.tick(NOW)
                observations = []
                for include in (False,True):
                    store.set_include_filtered(include)
                    query = store.query_plan(view='today')
                    with contextlib.closing(connection.execute(query.winners+
                            ' SELECT ident,group_key,COALESCE(queue_time,0),source_rank,position '
                            'FROM winners ORDER BY '+query.order,query.arguments)) as cursor:
                        expected = cursor.fetchall()
                    cases = [('first',{},expected[:64])]
                    if len(expected)>64:
                        cases += [('forward',{'after':expected[63]},expected[64:128]),
                                  ('reverse',{'before':expected[64]},expected[:64][::-1])]
                    middle = len(expected)//2
                    cases.append(('deep-offset',{'offset':middle},expected[middle:middle+64]))
                    measurements = []
                    with mock.patch.object(BodyStore,'_load',side_effect=AssertionError('key query read a body')):
                        for name,options,selected in cases:
                            sql,parameters = query.key_page(64,**options)
                            samples = []
                            try:
                                for iteration in range(args.repetitions+1):
                                    deadline = time.monotonic()+5
                                    connection.set_progress_handler(lambda:int(time.monotonic()>=deadline),10000)
                                    started = time.perf_counter()
                                    with contextlib.closing(connection.execute(sql,parameters)) as cursor:
                                        actual = cursor.fetchall()
                                    elapsed = (time.perf_counter()-started)*1000
                                    assert actual==selected,(count,include,name)
                                    if iteration:
                                        samples.append(elapsed)
                            finally:
                                connection.set_progress_handler(None,0)
                            with contextlib.closing(connection.execute('EXPLAIN QUERY PLAN '+sql,parameters)) as cursor:
                                plan = [row[-1] for row in cursor]
                            measurements.append({'page':name,'median_ms':statistics.median(samples),'max_ms':max(samples),
                                'keys_sha256':hashlib.sha256(repr(actual).encode()).hexdigest(),
                                'index_steps':[step for step in plan if 'USING INDEX' in step],
                                'materializes_eligible':any('MATERIALIZE eligible' in step for step in plan)})
                    rows = store.rows(view='today')
                    rendered_sources = [{'id':'__today__','title':'Today','type':'combined','view':'today','_items':rows},
                        *({**source,'_items':store.rows(source_id=source['id'])} for source in sources)]
                    reader,window = dashboard.ReaderLayout(),GridWindow(180,40)
                    samples,signatures = [],[]
                    try:
                        for iteration in range(args.repetitions+1):
                            store.invalidate()
                            store.counts()
                            started = time.perf_counter()
                            dashboard.draw(window,rendered_sources,0,rows,0,0,'Generated Today page fixture',
                                'items','post',[],include_filtered=include,reader_layout=reader)
                            elapsed = (time.perf_counter()-started)*1000
                            signatures.append(hashlib.sha256(repr(window.cells).encode()).hexdigest())
                            if iteration:
                                samples.append(elapsed)
                            if expected:
                                selected=rows[0]
                                with contextlib.closing(connection.execute('SELECT rowid,data FROM items WHERE source_id=? AND item_id=?',
                                        (selected['_source_id'],selected['_item_id']))) as cursor:
                                    identity,payload=cursor.fetchone()
                                assert identity==expected[0][0]
                                assert item_body(selected)==json.loads(payload)['body']
                        assert len(set(signatures))==1
                        assert store.counts()==store._count_values()
                        stats=store.cache_stats()
                        assert stats['entries']<=stats['max_entries'] and stats['estimated_bytes']<=stats['max_bytes']
                        assert stats['anchors']<=stats['entries']
                    finally:
                        reader.clear()
                    observations.append({'include_filtered':include,'groups':len(expected),'key_pages':measurements,
                        'draw_median_ms':statistics.median(samples),'draw_max_ms':max(samples),
                        'cells_sha256':signatures[0],'counts_sha256':hashlib.sha256(repr(store.counts()).encode()).hexdigest(),
                        'page_cache':stats,'own_body':'matches original JSON'})
                try:
                    with contextlib.closing(connection.execute("SELECT SUM(pgsize) FROM dbstat WHERE name='items_today_order'")) as cursor:
                        index_bytes=cursor.fetchone()[0] or 0
                except dashboard.sqlite3.OperationalError:
                    index_bytes=None
            assert connection.total_changes==changes and archive_digest(connection)==original
            return {'records':count,'sources':args.sources,'rich_filters':True,'today_index_bytes':index_bytes,
                    'observations':observations,'archive_sha256':original,'archive_and_flags_unchanged':True}

    with mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('Today probe must stay offline')):
        fixtures=[fixture(count) for count in args.counts]
    dashboard.clear_content_caches()
    report={'python':sys.version.split()[0],'sqlite':dashboard.sqlite3.sqlite_version,'fixtures':fixtures,
        'scope':'Finite warm generated file archives; reset decoded pages; independent full-window key oracle, '
                'own-body/full-badge parity and emulated draw. No private data, network, native latency, RSS or long-session proof.'}
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'python':report['python'],'scope':report['scope'],'fixtures':[
        {**{key:value for key,value in row.items() if key!='observations'},'observations':[
            {'include_filtered':case['include_filtered'],'draw_median_ms':case['draw_median_ms'],
             'page_medians_ms':{page['page']:page['median_ms'] for page in case['key_pages']}}
            for case in row['observations']]} for row in fixtures]},indent=2))


if __name__=='__main__':
    main()
