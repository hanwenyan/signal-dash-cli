"""Held read transaction versus real source import and keyboard/save in curses.

SQLite and PTY are real; feeds, input and the reader gate are controlled. This
does not measure native Ghostty latency, network/video or a long-session limit.
"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import select
import sys
import tempfile
import time

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--expected',choices=['blocking','concurrent'])
parser.add_argument('--output',type=Path)
args=parser.parse_args()
sys.path.insert(0,str(args.repo.resolve()))
import dashboard
from test_dashboard import TerminalHarness, TODAY_FIXTURE_DAY
if args.expected is None:
    args.expected='concurrent' if hasattr(dashboard,'cache_backend') and dashboard.cache_backend.wal_reset_fixed() else 'blocking'

def wait_file(path,terminal):
    deadline=time.monotonic()+3
    while not path.exists() and terminal.process.poll() is None and time.monotonic()<deadline:
        ready,_,_=select.select([terminal.master],[],[],.005)
        if ready:
            try:
                terminal.output.extend(os.read(terminal.master,65536))
            except OSError:
                break
    assert path.exists(),f'gate missing: {path.name}; {bytes(terminal.output[-600:])!r}'

with tempfile.TemporaryDirectory(prefix='signal-dash-held-reader-') as directory:
    root=Path(directory)
    config,cache=root/'sources.toml',root/'cache.sqlite3'
    config.write_text('[[sources]]\nid="feed"\ntitle="Feed"\ntype="rss"\nurl="https://fixture.invalid/feed"\n')
    old=[{'source':'Feed','title':'Cached '+key,'url':'https://fixture.invalid/'+key,
          'body':'OLD_BODY_'+key+'_END','_kind':'feed','published':TODAY_FIXTURE_DAY} for key in 'AB']
    with contextlib.closing(dashboard.open_cache(cache)) as connection:
        dashboard.cache_items(connection,'feed',old,retain_days=30)
        journal=connection.execute('PRAGMA journal_mode').fetchone()[0]
    bootstrap=f'''import contextlib,dashboard,item_cache,json,sqlite3,threading,time
from pathlib import Path
root=Path({str(root)!r})
def reader():
    uri=(root/'cache.sqlite3').as_uri()+'?mode=ro'
    with contextlib.closing(sqlite3.connect(uri,uri=True,timeout=.05)) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('BEGIN')
        before=connection.execute('SELECT data FROM items ORDER BY item_id').fetchall()
        (root/'reader-started').write_text('started')
        deadline=time.monotonic()+8
        while not (root/'reader-release').exists() and time.monotonic()<deadline: time.sleep(.005)
        assert (root/'reader-release').exists(),'controlled reader gate timed out'
        assert connection.execute('SELECT data FROM items ORDER BY item_id').fetchall()==before,'read snapshot changed'
        connection.rollback()
    (root/'reader-closed').write_text('closed')
def fetch(*args,**kwargs):
    thread=threading.Thread(target=reader,daemon=True)
    thread.start()
    deadline=time.monotonic()+8
    while not (root/'fetch-release').exists() and time.monotonic()<deadline: time.sleep(.005)
    assert (root/'fetch-release').exists(),'controlled fetch gate timed out'
    rows = ''.join('<item><title>Cached '+key+'</title><link>https://fixture.invalid/'+key+
                   '</link><pubDate>'+{TODAY_FIXTURE_DAY!r}+'</pubDate><description>NEW_BODY_'+key+'_END</description></item>'
                   for key in 'AB')
    return ('<rss><channel>'+rows+'</channel></rss>').encode()
original=dashboard.cache_items
def commit(connection,*args,**kwargs):
    (root/'write-entered').write_text({journal!r})
    original(connection,*args,**kwargs)
    if isinstance(connection,sqlite3.Connection): (root/'write-done').write_text('done')
if hasattr(dashboard,'ui_writes'):
    from cache_writer import SerialWrites
    published=SerialWrites._publish
    def publish(self,result):
        value=result.value
        if (result.outcome=='committed' and isinstance(value,dashboard.cache_jobs.Receipt)
            and (value.effect.kind=='refresh' and not value.effect.error or
                 any(part.kind=='refresh' and not part.error for part in value.effect.refreshes))):
            (root/'write-done').write_text('committed')
        return published(self,result)
    SerialWrites._publish=publish
dashboard.fetch_url=fetch
item_cache.cache_items=commit
dashboard.main()
'''
    with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
        terminal.read_until(b'OLD_BODY_A_END')
        wait_file(root/'reader-started',terminal)
        (root/'fetch-release').write_text('release')
        wait_file(root/'write-entered',terminal)
        started=time.perf_counter()
        terminal.write(b'\tjs')
        try:
            terminal.read_until(b'NEW_BODY_B_END',timeout=.25)
            responded_before_release=True
        except AssertionError:
            responded_before_release=False
        response_ms=(time.perf_counter()-started)*1000
        completed_before_release=(root/'write-done').exists()
        if args.expected=='concurrent':
            assert responded_before_release and completed_before_release,bytes(terminal.output[-1200:])
            terminal.read_until(b'Saved.')
        else:
            assert not responded_before_release and not completed_before_release
        (root/'reader-release').write_text('release')
        wait_file(root/'reader-closed',terminal)
        terminal.read_until(b'NEW_BODY_B_END')
        terminal.read_until(b'Saved.')
        terminal.write(b'q')
        assert terminal.wait()==0 and b'Traceback' not in terminal.output,bytes(terminal.output[-1200:])
    with contextlib.closing(dashboard.open_cache(cache)) as connection:
        rows=connection.execute('SELECT data,read,saved FROM items ORDER BY item_id').fetchall()
        assert len(rows)==2
        bodies={json.loads(row[0])['body'] for row in rows}
        assert bodies=={'NEW_BODY_A_END','NEW_BODY_B_END'}
        saved=connection.execute("SELECT saved FROM items WHERE json_extract(data,'$.title')='Cached B'").fetchone()[0]
        assert saved==1
    report={'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,
            'journal':(root/'write-entered').read_text(),
            'input_responded_before_reader_release':responded_before_release,
            'source_committed_before_reader_release':completed_before_release,
            'controlled_input_observation_ms':response_ms,
            'held_reader_kept_original_snapshot':True,'complete_new_bodies_and_saved_flag':True,
            'normal_quit_without_traceback':True,
            'scope':'Real disposable SQLite/curses PTY with a controlled held reader and fake RSS. '
                    'Not native Ghostty/network/media latency or a long-session resource limit.'}
dashboard.clear_content_caches()
if args.output:
    args.output.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report),flush=True)

