"""Gallery controls must not override pane/actions navigation or hidden comments."""
import base64
import contextlib
import curses
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow, TerminalHarness


IMAGES = [f'https://fixture.invalid/image-{index}.png' for index in range(3)]
ITEM = {'source': 'Fixture', 'title': 'Gallery fixture', 'body': 'POST_OWN_CONTEXT',
        'url': 'https://fixture.invalid/original', 'images': json.dumps(IMAGES), '_reddit_id': 'fixture'}
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aN0sAAAAASUVORK5CYII=')


def gallery_flow(keys, *, width=96, height=24, index=0, paged=False, fixture_items=None):
    """Run the actual controller with generated content and owned workers."""
    states, workers, actions = [], [], []
    original_draw, original_worker = dashboard.draw, dashboard.BackgroundWorker

    class Window(GridWindow):
        def clearok(self, *args): pass
        def keypad(self, *args): pass
        def timeout(self, *args): pass
        def getch(self): return events.pop(0) if events else ord('q')

    class Image:
        key = None
        def clear(self): self.key = None
        def show(self, path, pane):
            self.key = path, pane
            return True

    def worker(*args, **kwargs):
        value = original_worker(*args, **kwargs)
        workers.append(value)
        return value

    def prepare(url, directory, *args):
        path = Path(directory)/(hashlib.sha256(url.encode()).hexdigest()+'.png')
        path.write_bytes(PNG)
        return str(path)

    def draw(*args, **kwargs):
        result = original_draw(*args, **kwargs)
        item = args[3][args[4]]
        states.append({'focus': args[7], 'mode': args[8], 'action': args[10],
                       'media': dashboard.media_index(item), 'scroll': args[5],
                       'expanded': kwargs.get('media_expanded', False), 'status': args[6],
                       'title': item['title'],
                       'cells': tuple(tuple(row) for row in args[0].cells)})
        return result

    def activate(item, action):
        actions.append((item['url'], action))
        return 'Controlled action'

    def play(window, video, renderer):
        actions.append(('play', video, renderer))
        return 'Returned from controlled playback'

    events = []
    for key in keys:
        if isinstance(key, dashboard.MouseEvent):
            button = (64 if key.wheel < 0 else 65) if key.wheel else 4 if key.shift else 0
            events.extend(map(ord, f'\x1b[<{button};{key.x + 1};{key.y + 1}M'))
        else:
            events.append(key)
    with tempfile.TemporaryDirectory(prefix='signal-dash-gallery-controls-') as directory, \
         contextlib.closing(dashboard.open_cache(Path(directory)/'cache.sqlite3')) as cache, \
         contextlib.closing(BodyStore(cache)) as bodies, contextlib.ExitStack() as patches:
        source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json'}
        sources = [source]
        dashboard.cache_items(cache, 'fixture', [dict(value) for value in (fixture_items or [ITEM])])
        row = dashboard.cached_items(cache, 'fixture')[0]
        dashboard.set_item_flag(cache, 'fixture', row, 'read', True)
        dashboard.set_item_flag(cache, 'fixture', row, 'saved', True)
        queues = dashboard.make_queue_store(cache, sources, bodies) if paged else None
        if queues:
            patches.callback(queues.close)
        rows = queues.rows(source_id='fixture') if queues else dashboard.cached_items(cache, 'fixture', body_store=bodies)
        rows[0]['_media_index'] = str(index)
        if queues:
            queues.remember_media(rows[0])
        source['_items'] = source['_display_items'] = rows
        dashboard.load_source_state(cache, source)
        if queues:
            dashboard.add_combined_views(sources, queues)
        for name, value in (('draw', draw), ('BackgroundWorker', worker), ('InlineImage', Image),
                            ('materialize_image', prepare), ('activate_reader_action', activate), ('play_video', play)):
            patches.enter_context(mock.patch.object(dashboard, name, side_effect=value) if name in
                                  {'draw', 'BackgroundWorker', 'activate_reader_action', 'play_video'} else mock.patch.object(dashboard, name, value))
        patches.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network')))
        patches.enter_context(mock.patch.object(dashboard, 'load_comments', return_value=[{'body': 'COMMENT_OWN_CONTEXT'}]))
        patches.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
        patches.enter_context(mock.patch.object(dashboard, 'set_terminal_mouse'))
        patches.enter_context(mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True))
        dashboard._run_ui(Window(width, height), sources, cache, 'Gallery fixture', bodies, queues)
        for value in workers:
            assert value.closed
            for thread in value.threads:
                thread.join(1)
                assert not thread.is_alive(), 'owned gallery worker did not close'
        flags = cache.execute('SELECT read,saved,hidden FROM items').fetchone()
        choices = tuple(entry[0] for entry in queues._media_choices.values()) if queues else ()
    dashboard.clear_content_caches()
    return states, actions, flags, choices


class GalleryNavigationTests(unittest.TestCase):
    def test_arrows_reach_both_actions_without_advancing_gallery_and_left_returns_to_items(self):
        states, _, flags, _ = gallery_flow([curses.KEY_RIGHT]*4 + [curses.KEY_LEFT]*3)
        actual = [(row['focus'], row['action'], row['media']) for row in states]
        expected = [('sources', -1, 0), ('items', -1, 0), ('preview', -1, 0),
                    ('preview', 0, 0), ('preview', 1, 0), ('preview', 0, 0),
                    ('preview', -1, 0), ('items', -1, 0)]
        self.assertEqual(actual, expected)
        _, end = dashboard.pane_layout(96)
        for state_index, selected in ((3, 0), (4, 1)):
            left = end+2
            for action, (_, label) in enumerate(dashboard.READER_ACTIONS):
                style = states[state_index]['cells'][21][left][1]
                self.assertEqual(bool(style & curses.A_REVERSE), action == selected)
                left += len(label)+2
        self.assertEqual(flags, (1, 1, 0))

    def test_h_l_follow_the_same_contract_even_when_a_later_image_is_selected(self):
        states, _, _, _ = gallery_flow(list(map(ord, 'llllhhh')), index=2)
        self.assertEqual([(row['focus'], row['action']) for row in states][-5:],
                         [('preview', 0), ('preview', 1), ('preview', 0), ('preview', -1), ('items', -1)])
        self.assertTrue(all(row['media'] == 2 for row in states))

    def test_left_from_comments_returns_to_items_without_changing_an_invisible_gallery(self):
        states, _, _, _ = gallery_flow([curses.KEY_RIGHT, curses.KEY_RIGHT, 9, curses.KEY_LEFT], index=2)
        self.assertEqual((states[-2]['focus'], states[-2]['mode']), ('preview', 'comments'))
        self.assertEqual(states[-1]['focus'], 'items')
        self.assertTrue(all(row['media'] == 2 for row in states))

    def test_brackets_change_images_with_clamped_bounds_and_no_flag_mutation(self):
        states, _, flags, _ = gallery_flow([curses.KEY_RIGHT]*2 + [ord(']')]*4 + [ord('[')]*4)
        self.assertEqual([row['media'] for row in states][2:], [0, 1, 2, 2, 2, 1, 0, 0, 0])
        self.assertTrue(all(row['action'] == -1 for row in states))
        self.assertEqual(flags, (1, 1, 0))

    def test_gallery_keys_return_to_visible_reader_and_original_actions_stay_correct_on_paged_rows(self):
        states, actions, flags, choices = gallery_flow([curses.KEY_RIGHT]*2 + [ord('j'), ord('j'), ord(']'),
                                                       curses.KEY_RIGHT, 10, curses.KEY_RIGHT, 10], paged=True)
        changed = next(row for row in states if row['media'] == 1)
        self.assertEqual((changed['scroll'], changed['action']), (0, -1))
        self.assertEqual(actions, [(ITEM['url'], 0), (ITEM['url'], 1)])
        self.assertEqual(flags, (1, 1, 0))
        self.assertEqual(choices, ('1',))

    def test_gallery_keys_do_nothing_outside_post_content(self):
        states, _, _, _ = gallery_flow([ord(']'), curses.KEY_RIGHT, ord(']'), curses.KEY_RIGHT, 9, ord(']')])
        self.assertTrue(all(row['media'] == 0 for row in states))
        self.assertEqual((states[-1]['focus'], states[-1]['mode']), ('preview', 'comments'))

    def test_gallery_hint_is_visible_in_reader_and_absent_from_comment_controls(self):
        lines = dashboard.preview_lines(dict(ITEM), 40)
        self.assertIn('[Prev] 1/3 [Next] [Expand e]', '\n'.join(text for text, _ in lines))
        for width in (96, 120, 180):
            for mode in ('post', 'comments'):
                controls = dashboard.controls_text(width, 'preview', dict(ITEM), preview_mode=mode)
                self.assertLessEqual(len(controls), width-1)
                self.assertIn('q Quit', controls)
                self.assertNotIn('←→ Gallery', controls)
                if mode == 'comments':
                    self.assertNotIn('[] Images', controls)


class GalleryTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'requires an owned PTY')
    def test_owned_reader_arrow_gallery_and_comments_packets_follow_the_same_contract(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-gallery-input-') as directory:
            root = Path(directory)
            fixture, record, cache = root/'items.json', root/'draw.json', root/'cache.sqlite3'
            fixture.write_text(json.dumps([dict(ITEM)]))
            bootstrap = f'''
import base64, curses, hashlib, json
from pathlib import Path
import dashboard
def prepare(url,directory,*args):
    path=Path(directory)/(hashlib.sha256(url.encode()).hexdigest()+'.png')
    path.write_bytes(base64.b64decode({base64.b64encode(PNG).decode()!r}))
    return str(path)
dashboard.materialize_image=prepare
dashboard.load_comments=lambda *args: [{{'body':'COMMENT_OWN_CONTEXT'}}]
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
draw=dashboard.draw
def tracked(*args,**kwargs):
    result=draw(*args,**kwargs)
    window=args[0]
    height,width=window.getmaxyx()
    item=args[3][args[4]] if args[3] else {{}}
    _,end=dashboard.pane_layout(width)
    left=end+2
    highlights=[]
    for _,label in dashboard.READER_ACTIONS:
        highlights.append(bool(window.inch(height-3,left)&curses.A_REVERSE))
        left+=len(label)+2
    state={{'source':args[1][args[2]]['id'],'focus':args[7],'mode':args[8],
           'action':args[10],'media':dashboard.media_index(item),'scroll':args[5],
           'highlights':highlights}}
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(target)
    return result
dashboard.draw=tracked
dashboard.main()
'''
            with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline = time.monotonic()+3
                    state = {}
                    while time.monotonic()<deadline:
                        if record.exists():
                            state = json.loads(record.read_text())
                            if predicate(state):
                                return state
                        self.assertIsNone(terminal.wait(timeout=.05), 'reader exited before expected state')
                    self.fail(f'expected gallery state not reached: {state}')

                try:
                    terminal.read_until(b'SOURCES')
                except AssertionError as error:
                    self.fail(f'{error}; exit={terminal.process.poll()}; tail={bytes(terminal.output[-1400:])!r}')
                terminal.select_source('json')
                await_state(lambda row: row['source']=='json' and row['focus']=='sources')
                terminal.write(b'\x1b[C'*3)
                state = await_state(lambda row: row['action']==0)
                self.assertEqual((state['media'],state['highlights']), (0,[True,False]))
                terminal.write(b']')
                state = await_state(lambda row: row['media']==1 and row['action']==-1)
                self.assertEqual(state['scroll'], 0)
                terminal.write(b'\x1b[C'*2)
                state = await_state(lambda row: row['action']==1)
                self.assertEqual((state['media'],state['highlights']), (1,[False,True]))
                terminal.write(b'\x1b[D'*3)
                await_state(lambda row: row['focus']=='items')
                terminal.write(b'\x1b[C\t')
                await_state(lambda row: row['focus']=='preview' and row['mode']=='comments')
                terminal.write(b'\x1b[D')
                state = await_state(lambda row: row['focus']=='items')
                self.assertEqual(state['media'], 1)
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
