"""Quit during actual source-media CPU work in owned curses, not native paint.

Generated cache/config only; no network or private data. The control disables
only worker-media cancellation. No held parser/gate or timing CI threshold.
UI return and final worker settlement are measured separately; only inputs
proven to arrive during the instrumented parse support concurrent claims.
"""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
from test_dashboard import TerminalHarness


def probe(size=524288, strategy='current'):
    if type(size) is not int or not 131072 <= size <= 1048576 or strategy not in {'control', 'current'}:
        raise ValueError('size 128 KiB..1 MiB and known strategy required')
    unit = '<table><tr><td>Complete source context</td><td>42</td></tr></table>'
    body = '<p>OWN_SOURCE_START</p>' + unit*((size+len(unit)-1)//len(unit)) + '<p>OWN_SOURCE_END</p>'
    with tempfile.TemporaryDirectory(prefix='signal-dash-source-cpu-') as directory:
        root = Path(directory)
        cache, config, marker = root/'cache.sqlite3', root/'fixture.toml', root/'started'
        source = root/'source.json'
        source.write_text(json.dumps([{'title':'Large','body':body,'url':'https://fixture.invalid/large'}]))
        config.write_text('[[sources]]\nid="fixture"\ntitle="Fixture"\ntype="rss"\nurl="https://fixture.invalid/feed"\n')
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            dashboard.cache_items(connection, 'fixture', [{'title': 'Small', 'body': 'OWN_SMALL_BODY',
                'url': 'https://fixture.invalid/small'}])
            with connection:
                connection.execute('UPDATE source_state SET refreshed_at=1,checked_at=1')
        bootstrap = f'''
import json, threading, time
from pathlib import Path
import item_content, dashboard, source_transport
stats, workers = {{'cancelled':False}}, []
original_init = dashboard.BackgroundWorker.__init__
original_feed = dashboard.MediaExtractor.feed
original_start = dashboard.MediaExtractor.handle_starttag
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
def feed(self,value):
    if type(self) is not dashboard.MediaExtractor or len(value)<32768 or 'work_started_ns' in stats:
        return original_feed(self,value)
    stats['work_started_ns']=time.monotonic_ns()
    stats['work_thread']=threading.get_ident()
    stats['parse_identity']=id(self)
    stats['observed_tags']=0
    cpu=time.thread_time()
    try:
        return original_feed(self,value)
    except source_transport.SourceCancelled:
        stats['cancelled']=True
        raise
    finally:
        stats['work_finished_ns']=time.monotonic_ns()
        stats['parse_thread_cpu_ms']=(time.thread_time()-cpu)*1000
def start(self,tag,attrs):
    if id(self)==stats.get('parse_identity'):
        stats['observed_tags']+=1
        if stats['observed_tags']==10:
            stats['work_observed_ns']=time.monotonic_ns()
            Path({str(marker)!r}).write_text('started')
    return original_start(self,tag,attrs)
if {strategy!r}=='control':
    original_extract=dashboard.extract_html_details
    def extract(value,*,check=None,media_only=False):
        return original_extract(value,check=None if media_only else check,media_only=media_only)
    item_content.extract_html_details=extract
dashboard.BackgroundWorker.__init__=init
dashboard.MediaExtractor.feed=feed
dashboard.MediaExtractor.handle_starttag=start
source_items=json.loads(Path({str(source)!r}).read_text())
dashboard.refresh_source=lambda *args,**kwargs:dashboard.SourceRefresh(source_items)
dashboard.fetch_url=lambda *args,**kwargs:(_ for _ in ()).throw(AssertionError('network forbidden'))
try:
    dashboard.main()
finally:
    stats['ui_finished_ns']=time.monotonic_ns()
    for worker in workers:
        for thread in worker.threads:
            thread.join(3)
    stats['settled_ns']=time.monotonic_ns()
    stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
    stats['html_cache_after_settlement']=dashboard.html_details.cache_stats()
    print('SOURCE_CPU_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap, '<source-cpu-probe>', 'exec')
        with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_SMALL_BODY')
            deadline = time.monotonic()+3
            while not marker.exists() and time.monotonic()<deadline:
                time.sleep(.001)
            assert marker.exists(), 'source CPU work did not start'
            sent = time.monotonic_ns()
            terminal.write(b'q')
            terminal.read_until(b'SOURCE_CPU_METRICS=', timeout=5)
            assert terminal.wait()==0, 'owned source CPU probe failed'
            assert b'ResourceWarning' not in terminal.output
            metrics = json.loads(terminal.output.split(b'SOURCE_CPU_METRICS=', 1)[1].splitlines()[0])
        assert metrics['workers_closed'], 'owned source worker did not settle'
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            rows = [(json.loads(data), read, saved, hidden) for data, read, saved, hidden in
                    connection.execute('SELECT data,read,saved,hidden FROM items WHERE source_id=? ORDER BY item_id', ('fixture',))]
        proven = metrics['work_observed_ns'] <= sent <= metrics['work_finished_ns']
        preserved = any(row[0]['body'] == 'OWN_SMALL_BODY' for row in rows)
        assert preserved
        if proven:
            assert len(rows)==1, 'unfinished source response reached the archive'
            assert metrics['cancelled']==(strategy=='current')
        return {'strategy':strategy,'body_chars':len(body),'input_during_work':proven,
                'sent_to_ui_return_ms':(metrics['ui_finished_ns']-sent)/1e6,
                'sent_to_workers_settled_ms':(metrics['settled_ns']-sent)/1e6,
                'last_good_body_preserved':preserved,'archive_flags':[(r[1],r[2],r[3]) for r in rows],**metrics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=2)
    parser.add_argument('--sizes', type=int, nargs='+', default=[524288,1048576])
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not 1<=args.samples<=3 or not 1<=len(args.sizes)<=2 or any(not 131072<=size<=1048576 for size in args.sizes):
        parser.error('samples 1..3 and one or two sizes 128 KiB..1 MiB required')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be in system temporary directory')
    samples = [probe(size,strategy) for size in args.sizes for _ in range(args.samples) for strategy in ('control','current')]
    summaries = []
    for size in args.sizes:
        for strategy in ('control','current'):
            rows = [r for r in samples if r['strategy']==strategy and size<=r['body_chars']<size+128 and r['input_during_work']]
            summaries.append({'size':size,'strategy':strategy,'proven_samples':len(rows),
                'medians':{key:statistics.median(row[key] for row in rows) if rows else None
                           for key in ('sent_to_ui_return_ms','sent_to_workers_settled_ms','parse_thread_cpu_ms')}})
    report = {'scope':__doc__,'samples':samples,'summaries':summaries,
              'probe_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              'source_hashes':{name:hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                               for name in ('dashboard.py','source_transport.py','content_cache.py')}}
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({'summaries':summaries,'all_workers_closed':all(row['workers_closed'] for row in samples)},indent=2))


if __name__=='__main__':
    main()
