#!/usr/bin/env python3
"""Owned real-curses/cache probe from a saved public availability document.

No HTTP, private config/cache, account, model call, native app or media.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import dashboard
import modelstudio_sources
from test_dashboard import TerminalHarness


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--html',type=Path,required=True)
    parser.add_argument('--output',type=Path)
    args = parser.parse_args()
    temporary = Path(tempfile.gettempdir()).resolve()
    if not args.html.resolve().is_relative_to(temporary) or args.html.stat().st_size>modelstudio_sources.MAX_BYTES:
        parser.error('--html must be a bounded saved fixture inside the system temporary directory')
    if args.output and not args.output.resolve().is_relative_to(temporary):
        parser.error('--output must be inside the system temporary directory')
    expected = modelstudio_sources.parse_updates('modelstudio-models',args.html.read_bytes())
    if len(expected)<2:
        parser.error('the fixture must supply at least two independent availability days')
    with tempfile.TemporaryDirectory(prefix='signal-dash-availability-ui-') as directory:
        root = Path(directory)
        config,cache = root/'sources.toml',root/'cache.sqlite3'
        config.write_text('[[sources]]\nid="modelstudio-models"\ntitle="Availability fixture"\n'
                          'type="index"\nprovider="modelstudio-models"\ngroup=""\n')
        bootstrap = f'''
import dashboard,json,time,threading
from pathlib import Path
payload=Path({str(args.html.resolve())!r}).read_bytes()
workers=[]
stats={{'fetches':0,'commits':[],'frames':[]}}
initialize,commit,draw=dashboard.BackgroundWorker.__init__,dashboard.commit_source_refresh,dashboard.draw
def init(self,*args,**kwargs):
    initialize(self,*args,**kwargs)
    workers.append(self)
def fetch(url,**kwargs):
    assert url=={modelstudio_sources.URLS['modelstudio-models']!r}
    stats['fetches']+=1
    stats['available_at']=time.perf_counter()
    return payload
def accept(*args,**kwargs):
    started=time.perf_counter()
    result=commit(*args,**kwargs)
    stats['commits'].append((time.perf_counter()-started)*1000)
    return result
def frame(*args,**kwargs):
    result=draw(*args,**kwargs)
    if args[1][args[2]]['id']=='modelstudio-models' and len(args[3])=={len(expected)!r}:
        position=args[4]
        if position in (0,1) and len(stats['frames'])==position:
            window=args[0]
            height,width=window.getmaxyx()
            left=dashboard.pane_layout(width)[1]+2
            text='\\n'.join(window.instr(row,left,width-left-1).decode('utf-8','replace') for row in range(2,height-2))
            day=args[3][position]['published']
            stats['frames'].append({{'selected':position,'published':day,'own_body_day':f'Availability day: {{day}}' in text}})
            if position==0:
                stats['payload_to_first_frame_ms']=(time.perf_counter()-stats['available_at'])*1000
            print('AVAILABILITY_FRAME_'+str(position),flush=True)
    return result
dashboard.BackgroundWorker.__init__,dashboard.commit_source_refresh,dashboard.draw=init,accept,frame
dashboard.fetch_url=fetch
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats['all_workers_closed']=all(worker.closed for worker in workers)
stats['live_workers_after_close']=sum(thread.is_alive() for worker in workers for thread in worker.threads)
stats.pop('available_at',None)
print('AVAILABILITY_UI_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap,'<owned Model Studio UI bootstrap>','exec')
        with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
            terminal.read_until(b'Availability fixture')
            terminal.select_source('modelstudio-models')
            terminal.read_until(b'AVAILABILITY_FRAME_0')
            started = time.perf_counter()
            terminal.write(b'\tj')
            terminal.read_until(b'AVAILABILITY_FRAME_1')
            arrow_ms = (time.perf_counter()-started)*1000
            terminal.write(b'q')
            terminal.read_until(b'AVAILABILITY_UI_METRICS=')
            assert terminal.wait()==0,'owned reader did not exit successfully'
            stats = json.loads(terminal.output.split(b'AVAILABILITY_UI_METRICS=',1)[1].splitlines()[0])
        assert stats['fetches']==1 and len(stats['commits'])==1
        assert [row['published'] for row in stats['frames']]==[row['published'] for row in expected[:2]]
        assert all(row['own_body_day'] for row in stats['frames'])
        assert stats['all_workers_closed'] and stats['live_workers_after_close']==0
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            cached = connection.execute('SELECT COUNT(*) FROM items').fetchone()[0]
        assert cached==len(expected)
    dashboard.clear_content_caches()
    report = {'checked_at':datetime.now(timezone.utc).isoformat(),'daily_entries':len(expected),
              'stats':stats,'arrow_to_owned_frame_ack_ms':round(arrow_ms,3),
              'scope':'Saved public metadata through actual parser, prepared worker, disk-backed disposable SQLite, '
                      'paged queues, real curses cells and arrow input. No HTTP in this probe. '
                      'Not native Ghostty paint, public request latency, every row visually reviewed or a long-session leak proof.'}
    rendered = json.dumps(report,indent=2)+'\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered,end='')


if __name__=='__main__':
    main()
