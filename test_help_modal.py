"""Help owns complete input packets and keeps every command reachable."""
from collections import deque
import contextlib
import curses
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from test_dashboard import GridWindow, TerminalHarness
from test_terminal_input import Clock


class HelpWindow(GridWindow):
    def __init__(self, width=96, height=12, keys=b'', *, auto_quit=False):
        super().__init__(width,height)
        self.keys, self.frames = deque(keys), []
        self.clock, self.delay, self.reads, self.child_reads = Clock(), 0, 0, 0
        self.auto_quit = auto_quit
    def clearok(self,*args): pass
    def keypad(self,*args): pass
    def bkgd(self,*args): pass
    def timeout(self,delay): self.delay=delay
    def _read(self,child=False):
        self.reads += 1
        assert self.reads < 1000, 'help did not handle its close input'
        if child: self.child_reads += 1
        if self.keys:
            value = self.keys.popleft()
            if isinstance(value,tuple):
                value,self.height,self.width = value
                self.erase()
            if value == -1: self.clock.value += max(0,self.delay)/1000
            return value
        if self.auto_quit: return ord('?') if child else ord('q')
        self.clock.value += max(0,self.delay)/1000
        return -1
    def getch(self): return self._read()
    def refresh(self):
        self.frames.append({'size':(self.height,self.width),'origin':(0,0),'cells':tuple(tuple(row) for row in self.cells)})
    def derwin(self,height,width,top,left):
        return HelpChild(self,height,width,top,left)


class HelpChild(GridWindow):
    def __init__(self,parent,height,width,top,left):
        super().__init__(width,height)
        self.parent,self.top,self.left = parent,top,left
    def timeout(self,value): self.parent.timeout(value)
    def getch(self): return self.parent._read(child=True)
    def border(self):
        self.hline(0,0,0,self.width)
        self.hline(self.height-1,0,0,self.width)
        self.vline(0,0,0,self.height)
        self.vline(0,self.width-1,0,self.height)
    def refresh(self):
        self.parent.frames.append({'size':(self.height,self.width),'origin':(self.top,self.left),
                                   'cells':tuple(tuple(row) for row in self.cells)})


def frame_text(frame):
    return '\n'.join(''.join(character for character,_ in row) for row in frame['cells'])


class HelpInputTests(unittest.TestCase):
    def test_complete_mouse_release_does_not_close_help_or_leave_a_dashboard_shortcut(self):
        window = HelpWindow(keys=b'\x1b[<0;50;5m?q')
        dashboard.show_help(window,'kitty')
        reader = dashboard.InputReader(window,clock=window.clock)
        self.assertEqual(reader.read(0),ord('q'))
        self.assertEqual(window.child_reads,0)

    def test_short_help_can_reach_the_end_without_losing_renderer_or_commands(self):
        window = HelpWindow(keys=b'G?')
        dashboard.show_help(window,'kitty')
        self.assertIn('Current video renderer: KITTY',frame_text(window.frames[-1]))
        self.assertIn('u/d Page',frame_text(window.frames[-1]))
        self.assertIn('?/Esc Close',frame_text(window.frames[-1]))

    def test_mouse_wheel_and_arrows_scroll_help_not_its_background(self):
        for keys in (b'\x1b[<65;50;5M?', b'\x1b[B?'):
            with self.subTest(keys=keys):
                window = HelpWindow(keys=keys)
                dashboard.show_help(window,'kitty')
                self.assertGreater(len(window.frames),1)
                self.assertNotEqual(frame_text(window.frames[0]),frame_text(window.frames[-1]))
                self.assertEqual(window.child_reads,0)

    def test_all_wrapped_help_text_is_reachable_at_narrow_and_tall_sizes(self):
        for width,height in ((40,12),(96,12),(180,40)):
            with self.subTest(width=width,height=height):
                window = HelpWindow(width,height,keys=b'd'*60+b'?')
                dashboard.show_help(window,'tct')
                text = '\n'.join(frame_text(frame) for frame in window.frames)
                for marker in ('gallery','Refresh','Current video renderer: TCT'):
                    self.assertIn(marker,text)
                self.assertIn('?/Esc Close',text)
                for frame in window.frames:
                    h,w = frame['size']
                    top,left = frame['origin']
                    self.assertLessEqual(top+h,height)
                    self.assertLessEqual(left+w,width)

    def test_resize_reflows_and_clamps_the_current_page_without_losing_close_input(self):
        window = HelpWindow(180,40,keys=[ord('G'),(curses.KEY_RESIZE,12,96),ord('?'),ord('q')])
        dashboard.show_help(window,'kitty')
        frame = window.frames[-1]
        self.assertLessEqual(frame['size'][0],12)
        self.assertLessEqual(frame['size'][1],96)
        self.assertIn('?/Esc Close',frame_text(frame))
        self.assertEqual(dashboard.InputReader(window,clock=window.clock).read(0),ord('q'))

    def test_bare_escape_and_incomplete_packets_use_the_shared_parser_deadlines(self):
        for keys in ([27], [27,ord('['),ord('<'),ord('0'),ord(';'),-1,*b'50;5m?q']):
            with self.subTest(keys=keys):
                window = HelpWindow(keys=keys)
                reader = dashboard.InputReader(window,clock=window.clock)
                dashboard.show_help(window,'kitty',input_reader=reader)
                self.assertFalse(reader.sequence)
                if len(keys)>1:
                    self.assertEqual(reader.read(0),ord('q'))


class HelpControllerTests(unittest.TestCase):
    def test_modal_mouse_release_cannot_toggle_read_save_or_hide_in_the_real_controller(self):
        window = HelpWindow(96,24,keys=b'?\x1b[<0;50;5m?q',auto_quit=True)
        source = {'id':'fixture','type':'json','title':'Fixture'}
        workers=[]
        original = dashboard.BackgroundWorker
        def worker(*args,**kwargs):
            result=original(*args,**kwargs)
            workers.append(result)
            return result
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as cache,contextlib.ExitStack() as patches:
            dashboard.cache_items(cache,'fixture',[{'title':'Owned item','body':'OWN_BODY','url':'https://fixture.invalid/original'}])
            source['_items']=source['_display_items']=dashboard.cached_items(cache,'fixture')
            dashboard.load_source_state(cache,source)
            for name in ('clear_terminal_graphics','set_terminal_mouse'):
                patches.enter_context(mock.patch.object(dashboard,name))
            patches.enter_context(mock.patch.object(dashboard,'BackgroundWorker',side_effect=worker))
            patches.enter_context(mock.patch.object(dashboard,'fetch_url',side_effect=AssertionError('network')))
            patches.enter_context(mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True))
            dashboard._run_ui(window,[source],cache,'Help fixture')
            self.assertEqual(cache.execute('SELECT read,saved,hidden FROM items').fetchone(),(0,0,0))
        for owner in workers:
            self.assertTrue(owner.closed)
            for thread in owner.threads:
                thread.join(1)
                self.assertFalse(thread.is_alive())
        dashboard.clear_content_caches()


class HelpTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='posix','requires an owned PTY')
    def test_owned_help_consumes_mouse_arrows_and_dashboard_commands_and_survives_resize(self):
        import fcntl
        import signal
        import struct
        with tempfile.TemporaryDirectory(prefix='signal-dash-help-input-') as directory:
            root=Path(directory)
            fixture,record,cache=root/'items.json',root/'state.json',root/'cache.sqlite3'
            fixture.write_text(json.dumps([{'title':'Help safe item','body':'OWN_CONTEXT',
                                            'url':'https://fixture.invalid/original'}]))
            bootstrap=f'''
import json
from pathlib import Path
import dashboard
state={{'help':False,'draws':0}}
def save():
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(target)
draw,help=dashboard.draw,dashboard.show_help
def tracked_draw(*args,**kwargs):
    result=draw(*args,**kwargs)
    item=args[3][args[4]] if args[3] else {{}}
    state.update(source=args[1][args[2]]['id'],read=item.get('_read','0'),draws=state['draws']+1)
    save()
    return result
def tracked_help(*args,**kwargs):
    state['help']=True
    save()
    try: return help(*args,**kwargs)
    finally:
        state['help']=False
        save()
dashboard.draw,dashboard.show_help=tracked_draw,tracked_help
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
'''
            with TerminalHarness('--json',str(fixture),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline=time.monotonic()+3
                    value={}
                    while time.monotonic()<deadline:
                        if record.exists():
                            value=json.loads(record.read_text())
                            if predicate(value): return value
                        self.assertIsNone(terminal.wait(timeout=.05),'reader exited before expected help state')
                    self.fail(f'help state did not arrive: {value}')
                terminal.read_until(b'SOURCES')
                terminal.select_source('json')
                before=await_state(lambda row: row.get('source')=='json')
                terminal.write(b'?')
                await_state(lambda row: row['help'])
                terminal.write(b'\x1b[<0;50;5m\x1b[BmsxG')
                terminal.read_until(b'Current video renderer: KITTY')
                self.assertTrue(json.loads(record.read_text())['help'])
                terminal.output.clear()
                fcntl.ioctl(terminal.master,dashboard.termios.TIOCSWINSZ,struct.pack('HHHH',12,96,960,240))
                os.kill(terminal.process.pid,signal.SIGWINCH)
                terminal.read_until(b'?/Esc Close')
                terminal.write(b'?')
                after=await_state(lambda row: not row['help'] and row['draws']>before['draws'])
                self.assertEqual((after['source'],after['read']),('json','0'))
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items').fetchone(),(0,0,0))


if __name__=='__main__':
    unittest.main()
