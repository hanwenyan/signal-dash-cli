"""Actual curses inputs during held body preparation; no private/live sources."""
import contextlib
import fcntl
import json
import os
import signal
import struct
from pathlib import Path
import tempfile
import time
import unittest

import dashboard
from test_dashboard import TerminalHarness


def reader_probe(mode='navigate', width=180):
    if mode not in {'navigate', 'complete', 'quit', 'retry', 'minimize'} or width not in (96, 180):
        raise ValueError('unknown owned reader scenario')
    with tempfile.TemporaryDirectory(prefix='signal-dash-async-reader-ui-') as directory:
        root = Path(directory)
        fixture, cache, held = root/'posts.json', root/'cache.sqlite3', root/'held'
        big = '<p>OWN_BIG_FIRST</p>' + '<p>Complete long article paragraph.</p>'*14000 + '<p>OWN_BIG_END</p>'
        fixture.write_text(json.dumps([
            {'title': 'ARTICLE_A', 'body': 'OWN_A_BODY'},
            {'title': 'ARTICLE_B', 'body': big},
            {'title': 'ARTICLE_C', 'body': 'OWN_C_BODY'},
        ]))
        bootstrap = f'''
import curses, fcntl, json, struct, sys, threading, time
from pathlib import Path
import dashboard, reader_work
fcntl.ioctl(1, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',40,{width},0,0))
release, workers = threading.Event(), []
stats = {{'cancelled':0,'pending_draws':0,'navigation_ms':None,'body_visible':False,'preparations':0}}
original_text, original_read, original_draw = dashboard.reader_body_text, dashboard.InputReader.read, dashboard.draw
original_init = dashboard.BackgroundWorker.__init__
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs)
    workers.append(self)
def text(value, check):
    Path({str(held)!r}).write_text('owned formatting gate entered')
    stats['preparations']+=1
    if {mode!r}=='retry':
        if stats['preparations']==1:
            raise RuntimeError('PRIVATE_BODY_FAILURE_DETAILS')
        return original_text(value,check)
    deadline=time.monotonic()+5
    try:
        while not release.wait(.01):
            check()
            if time.monotonic()>deadline:
                raise AssertionError('owned body gate expired')
        check()
        return original_text(value,check)
    except reader_work.ReaderCancelled:
        stats['cancelled']+=1
        raise
def read(self,*args,**kwargs):
    key=original_read(self,*args,**kwargs)
    if key==ord('!'):
        release.set()
        return -1
    if key==curses.KEY_DOWN:
        stats['started']=time.perf_counter()
    return key
seen=set()
def draw(*args,**kwargs):
    result=original_draw(*args,**kwargs)
    layout=args[13]
    title=args[3][args[4]]['title'] if args[3] else ''
    marker=None
    if title=='ARTICLE_B' and layout.pending:
        stats['pending_draws']+=1
        stats.setdefault('first_pending_ms',(time.perf_counter()-stats['started'])*1000)
        marker='ASYNC_PENDING'
    elif title=='ARTICLE_B' and not layout.pending and layout.readable:
        cells='\\n'.join(args[0].instr(row,0,{width}-1).decode('utf-8','replace') for row in range(40))
        stats['body_visible']='OWN_BIG_FIRST' in cells
        marker='ASYNC_COMPLETE'
    elif title=='ARTICLE_B' and not layout.pending and not layout.readable:
        marker='ASYNC_ERROR'
    elif title=='ARTICLE_C':
        stats['navigation_ms']=(time.perf_counter()-stats['started'])*1000
        marker='ASYNC_NEXT_OWN_BODY'
    if marker and marker not in seen:
        seen.add(marker)
        print(marker,flush=True)
    return result
dashboard.reader_body_text, dashboard.InputReader.read, dashboard.draw = text,read,draw
dashboard.BackgroundWorker.__init__=init
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
if {mode!r}=='retry':
    # A real full JSON refresh legitimately replaces body references. This
    # scenario keeps real initial loading, then verifies an unchanged response.
    original_refresh=dashboard.refresh_prepared_source
    def refresh(source,*args,**kwargs):
        if not stats['preparations']:
            return original_refresh(source,*args,**kwargs)
        return dashboard.SourceRefresh(None,attempt_key=dashboard.source_request_key(source))
    dashboard.refresh_prepared_source=refresh
try:
    dashboard.main()
finally:
    release.set()
    for worker in workers:
        for thread in worker.threads:
            thread.join(2)
    stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
    print('ASYNC_READER_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap, '<async-reader-ui-probe>', 'exec')
        with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_A_BODY')
            terminal.write(b'\t\x1b[B')
            terminal.read_until(b'ASYNC_ERROR' if mode=='retry' else b'ASYNC_PENDING')
            deadline = time.monotonic()+1
            while not held.exists() and time.monotonic()<deadline:
                time.sleep(.002)
            assert held.exists(), 'owned formatting gate was not reached'
            if mode == 'minimize':
                fcntl.ioctl(terminal.master, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',dashboard.MIN_ROWS-1,80,0,0))
                os.kill(terminal.process.pid, signal.SIGWINCH)
                terminal.read_until(b'Resize to at least')
            if mode in {'complete', 'retry'}:
                terminal.write(b'r' if mode=='retry' else b'!')
                terminal.read_until(b'ASYNC_COMPLETE')
            if mode != 'quit':
                terminal.write(b'\x1b[B')
                terminal.read_until(b'ASYNC_NEXT_OWN_BODY')
                if mode == 'minimize':
                    fcntl.ioctl(terminal.master, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',40,width,0,0))
                    os.kill(terminal.process.pid, signal.SIGWINCH)
                terminal.read_until(b'OWN_C_BODY')
            started = time.perf_counter()
            terminal.write(b'q')
            try:
                terminal.read_until(b'ASYNC_READER_METRICS=')
                assert terminal.wait() == 0, 'owned reader failed on quit'
            except AssertionError as error:
                raise AssertionError(f'{error}; owned exit={terminal.process.poll()}; '
                                     f'fixture tail={bytes(terminal.output[-2000:])!r}') from error
            quit_ms = (time.perf_counter()-started)*1000
            assert b'ResourceWarning' not in terminal.output
            stats = json.loads(terminal.output.split(b'ASYNC_READER_METRICS=',1)[1].splitlines()[0])
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            rows = connection.execute('SELECT data,read FROM items ORDER BY position').fetchall()
            flags = {json.loads(data)['title']: read for data, read in rows}
            assert json.loads(rows[1][0])['body'] == big
        return {'mode': mode, 'width': width, 'body_chars': len(big), 'flags': flags, 'quit_ms': quit_ms,
                'scope': 'Held owned body preparation, real curses cells and raw keys; not native Ghostty paint.', **stats}


@unittest.skipUnless(os.name == 'posix', 'requires owned curses PTY')
class AsyncReaderTerminalTests(unittest.TestCase):
    def test_navigation_and_quit_during_preparation_do_not_mark_loading_article_read(self):
        for width in (96, 180):
            for mode in ('navigate', 'quit', 'minimize'):
                with self.subTest(width=width, mode=mode):
                    result = reader_probe(mode, width)
                    self.assertEqual(result['flags'], {'ARTICLE_A': 1, 'ARTICLE_B': 0, 'ARTICLE_C': 0})
                    self.assertTrue(result['workers_closed'])
                    self.assertEqual(result['cancelled'], 1)

    def test_idle_completion_redraws_full_body_then_normal_read_on_leave_still_works(self):
        for width in (96, 180):
            with self.subTest(width=width):
                result = reader_probe('complete', width)
                self.assertEqual(result['flags'], {'ARTICLE_A': 1, 'ARTICLE_B': 1, 'ARTICLE_C': 0})
                self.assertTrue(result['body_visible'])
                self.assertTrue(result['workers_closed'])
                self.assertEqual(result['cancelled'], 0)

    def test_refresh_key_retries_a_failed_body_even_when_the_source_snapshot_is_unchanged(self):
        result=reader_probe('retry',96)
        self.assertEqual(result['preparations'],2)
        self.assertTrue(result['body_visible'])
        self.assertEqual(result['flags'],{'ARTICLE_A':1,'ARTICLE_B':1,'ARTICLE_C':0})
        self.assertTrue(result['workers_closed'])


if __name__ == '__main__':
    unittest.main()
