"""Generated first-open comparison through real curses; never native paint.

The synchronous control uses the same current formatter with async disabled.
No user data, providers, image/video transfer or long-session leak evidence.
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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import reader_work
from test_dashboard import GridWindow, TerminalHarness


def open_probe(strategy, width):
    with tempfile.TemporaryDirectory(prefix='signal-dash-first-open-') as directory:
        root = Path(directory)
        fixture, cache = root/'posts.json', root/'cache.sqlite3'
        body = '<p>OWN_BIG_FIRST</p>' + '<p>Complete long article paragraph.</p>'*14000 + '<p>OWN_BIG_END</p>'
        fixture.write_text(json.dumps([{'title': 'ARTICLE_A', 'body': 'OWN_SMALL_A'},
                                       {'title': 'ARTICLE_B', 'body': body}]))
        bootstrap = f'''
import curses, fcntl, hashlib, json, struct, time
import dashboard
fcntl.ioctl(1, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',40,{width},0,0))
if {strategy!r}=='sync':
    original=dashboard.ReaderLayout
    class ControlReader(original):
        def __init__(self,**kwargs):
            super().__init__()
    dashboard.ReaderLayout=ControlReader
workers,stats=[],{{}}
original_init,original_read,original_draw=dashboard.BackgroundWorker.__init__,dashboard.InputReader.read,dashboard.draw
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
def read(self,*args,**kwargs):
    key=original_read(self,*args,**kwargs)
    if key==curses.KEY_DOWN:
        stats['started']=time.perf_counter()
    return key
def draw(*args,**kwargs):
    result=original_draw(*args,**kwargs)
    if args[3] and args[3][args[4]]['title']=='ARTICLE_B':
        layout=args[13]
        elapsed=(time.perf_counter()-stats['started'])*1000
        if 'header_ms' not in stats:
            stats['header_ms'],stats['first_draw_pending']=elapsed,layout.pending
            print('FIRST_OPEN_HEADER_READY',flush=True)
        if not layout.pending and 'body_ms' not in stats:
            stats['body_ms']=elapsed
            stats['complete_layout_sha256']=hashlib.sha256(repr(layout.lines).encode()).hexdigest()
            cells='\\n'.join(args[0].instr(row,0,{width}-1).decode('utf-8','replace') for row in range(40))
            stats['own_body_visible']='OWN_BIG_FIRST' in cells
            print('FIRST_OPEN_BODY_READY',flush=True)
    return result
dashboard.BackgroundWorker.__init__,dashboard.InputReader.read,dashboard.draw=init,read,draw
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
print('FIRST_OPEN_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap, '<first-open-probe>', 'exec')
        with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_SMALL_A')
            terminal.write(b'\t\x1b[B')
            terminal.read_until(b'FIRST_OPEN_HEADER_READY')
            terminal.read_until(b'FIRST_OPEN_BODY_READY')
            terminal.write(b'q')
            terminal.read_until(b'FIRST_OPEN_METRICS=')
            assert terminal.wait()==0 and b'ResourceWarning' not in terminal.output
            stats=json.loads(terminal.output.split(b'FIRST_OPEN_METRICS=',1)[1].splitlines()[0])
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            rows=connection.execute('SELECT data,read FROM items ORDER BY position').fetchall()
            assert [read for _,read in rows]==[1,0] and json.loads(rows[1][0])['body']==body
        assert stats['workers_closed'] and stats['own_body_visible']
        return {'strategy':strategy,'width':width,'body_chars':len(body),
                'selected_body_preserved':True,'expected_read_flags':[1,0],**stats}


class CaptureWorker:
    """Deterministic render-only owner; runtime probes above use real workers."""
    def __init__(self, **kwargs):
        self.requests,self.results,self.pending=[],[],set()
        self.closed=False
    def submit(self,key,function,*args,**kwargs):
        self.requests.append((key,function,args));self.pending.add(key)
        return True
    def poll(self):
        results,self.results=self.results,[]
        for result in results:
            self.pending.discard(result.key)
        return results
    def finish(self,failed=False):
        key,function,args=self.requests.pop(0)
        self.results.append(dashboard.WorkResult(key,None if failed else function(*args),
                                                'private failure details' if failed else ''))
    def close(self):
        self.closed=True;self.requests.clear();self.results.clear();self.pending.clear()


def capture(item=None):
    frames=[]
    item=item or {'title':'Complete article stays navigable while preparing','source':'Fixture',
          'body':'<p>OWN_COMPLETE_CONTEXT</p>'*1800,'image':'https://fixture.invalid/image.png',
          'url':'https://fixture.invalid/article'}
    source={'id':'fixture','title':'Fixture','type':'json','_items':[item]}
    with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
        for width,height in ((96,20),(180,20),(96,40),(180,40)):
            for state in ('loading','complete','error'):
                layout=dashboard.ReaderLayout(worker_factory=CaptureWorker)
                window=GridWindow(width,height)
                def draw(reader):
                    dashboard.draw(window,[source],0,[item],0,0,'Generated reader fixture','preview','post',[],reader_layout=reader)
                draw(layout)
                if state!='loading':
                    layout._preparation.worker.finish(failed=state=='error')
                    draw(layout)
                if state=='complete':
                    expected=GridWindow(width,height)
                    dashboard.draw(expected,[source],0,[item],0,0,'Generated reader fixture','preview','post',[],reader_layout=dashboard.ReaderLayout())
                    assert window.cells==expected.cells,'complete async output differs'
                frames.append({'width':width,'height':height,'state':state,'cells':window.cells})
                layout.close()
    dashboard.clear_content_caches()
    return frames


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=3)
    parser.add_argument('--scenarios',action='store_true',help='also exercise held navigation, completion, quit and retry')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not 1<=args.samples<=5:
        parser.error('samples 1..5')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be in the system temporary directory')
    probes=[open_probe(strategy,width) for _ in range(args.samples) for width in (96,180) for strategy in ('sync','async')]
    assert all(row['first_draw_pending']==(row['strategy']=='async') for row in probes)
    for width in (96,180):
        hashes={row['complete_layout_sha256'] for row in probes if row['width']==width}
        assert len(hashes)==1,'synchronous/asynchronous complete layouts differ'
    summaries=[{'width':width,'strategy':strategy,
        'header_median_ms':statistics.median(row['header_ms'] for row in probes if row['width']==width and row['strategy']==strategy),
        'body_median_ms':statistics.median(row['body_ms'] for row in probes if row['width']==width and row['strategy']==strategy)}
        for width in (96,180) for strategy in ('sync','async')]
    report={'scope':__doc__,'python':sys.version.split()[0],
            'source_hashes':{name:hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                             for name in ('dashboard.py','reader_work.py','item_store.py')},
            'samples':probes,'summaries':summaries,'frames':capture()}
    if args.scenarios:
        from test_reader_async_ui import reader_probe
        report['held_scenarios']=[reader_probe(mode,width) for width in (96,180) for mode in ('navigate','complete','quit','minimize')]
        report['held_scenarios'].append(reader_probe('retry',96))
        for row in report['held_scenarios']:
            assert row['flags']=={'ARTICLE_A':1,'ARTICLE_B':int(row['mode'] in {'complete','retry'}),'ARTICLE_C':0}
            assert row['workers_closed']
            assert row['cancelled']==int(row['mode'] in {'navigate','quit','minimize'})
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({key:value for key,value in report.items() if key not in {'frames','samples'}},indent=2))


if __name__=='__main__':
    main()
