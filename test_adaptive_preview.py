"""Short media readers retain their own context, geometry and input controls."""
import contextlib
import curses
import json
import os
from pathlib import Path
import signal
import struct
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from test_dashboard import GridWindow, TerminalHarness, png_header


class AdaptivePreviewTests(unittest.TestCase):
    def setUp(self):
        self.item = {'source': 'Fixture', 'title': 'An image post',
                     'image': 'https://fixture.invalid/image.png',
                     'url': 'https://fixture.invalid/original', 'body': 'OWN_CONTEXT_VISIBLE'}
        self.addCleanup(dashboard.clear_content_caches)

    def geometry(self, width, height, item=None):
        item = self.item if item is None else item
        _, end = dashboard.pane_layout(width)
        return dashboard.inline_image_pane(item, width-end-4, 0,
                                           height-(6 if item.get('url') else 4),
                                           width, height, width*10, height*20, end+3)

    def draw(self, width, height, item=None, **options):
        item = self.item if item is None else item
        source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [item]}
        grid = GridWindow(width, height)
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
            dashboard.draw(grid, [source], 0, [item], 0, 0, 'Fixture', 'preview',
                           options.pop('mode', 'post'), options.pop('comments', []), **options)
        return grid

    def test_short_readers_fit_a_preview_and_leave_their_own_context_visible(self):
        for width in (96, 180):
            for height in (20, 24, 28, 40):
                with self.subTest(width=width, height=height):
                    pane = self.geometry(width, height)
                    self.assertIsNotNone(pane)
                    grid = self.draw(width, height)
                    self.assertIn('OWN_CONTEXT_VISIBLE', '\n'.join(grid.line(y) for y in range(height)))
                    self.assertIn('[ OPEN ORIGINAL ]', grid.line(height-3))
                    self.assertIn('[ COPY LINK ]', grid.line(height-3))
                    # The actual graphics rectangle ends before the first body line.
                    body_row = next(y for y in range(height) if 'OWN_CONTEXT_VISIBLE' in grid.line(y))
                    self.assertLess(pane.top + pane.display_rows, body_row)
                    self.assertLess(pane.top + pane.display_rows, height-3)

    def test_normal_height_keeps_the_existing_slot_and_origin(self):
        pane = self.geometry(180, 40)
        self.assertEqual((pane.left, pane.top, pane.display_cols, pane.display_rows), (90, 8, 52, 16))
        self.assertEqual((pane.width_px, pane.height_px), (520, 320))
        expected = dashboard.preview_lines(self.item, 106)
        actual = dashboard.ReaderLayout().render(self.item, [], 'post', 106,
                                                 media_rows=dashboard.inline_image_rows(self.item, 106, 34))
        self.assertEqual(actual, expected)

    def test_very_short_reader_omits_graphics_not_body_or_footer_actions(self):
        for width in (96, 180):
            for height in (12, 14, 16):
                with self.subTest(width=width, height=height):
                    self.assertIsNone(self.geometry(width, height))
                    grid = self.draw(width, height)
                    self.assertIn('OWN_CONTEXT_VISIBLE', '\n'.join(grid.line(y) for y in range(height)))
                    self.assertIn('[ OPEN ORIGINAL ]', grid.line(height-3))
                    self.assertNotIn('Preview unavailable.', '\n'.join(grid.line(y) for y in range(height)))

    def test_wrapped_title_and_no_link_use_the_actual_content_budget(self):
        wrapped = {**self.item, 'title': 'A long but readable headline that wraps onto more than one line'}
        self.assertIsNone(self.geometry(96, 20, wrapped))
        grid = self.draw(96, 20, wrapped)
        self.assertIn('OWN_CONTEXT_VISIBLE', '\n'.join(grid.line(y) for y in range(20)))
        no_link = {**self.item, 'url': ''}
        self.assertEqual(self.geometry(96, 20, no_link).display_rows, 5)
        grid = self.draw(96, 20, no_link)
        self.assertIn('OWN_CONTEXT_VISIBLE', '\n'.join(grid.line(y) for y in range(20)))

    def test_resize_invalidates_layout_without_reloading_the_cached_body(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache, \
             contextlib.closing(BodyStore(cache)) as bodies:
            dashboard.cache_items(cache, 'fixture', [self.item])
            item = dashboard.cached_items(cache, 'fixture', body_store=bodies)[0]
            layout = dashboard.ReaderLayout()
            compact = layout.render(item, [], 'post', 40, media_rows=3)
            for _ in range(30):
                self.assertIs(layout.render(item, [], 'post', 40, media_rows=3), compact)
            full = layout.render(item, [], 'post', 40, media_rows=16)
            self.assertNotEqual(compact, full)
            self.assertEqual(layout.render(item, [], 'post', 40, media_rows=3), compact)
            other = layout.render({**self.item, 'body': 'OTHER_OWN_CONTEXT'}, [], 'post', 40, media_rows=3)
            self.assertIn('OTHER_OWN_CONTEXT', str(other))
            self.assertNotIn('OWN_CONTEXT_VISIBLE', str(other))
            self.assertEqual(bodies.cache_stats()['misses'], 1)

    def test_comments_and_failed_previews_do_not_reserve_an_adaptive_slot(self):
        layout = dashboard.ReaderLayout()
        comments = [{'author': 'Fixture', 'body': 'COMMENT_OWN_CONTEXT'}]
        self.assertEqual(layout.render(self.item, comments, 'comments', 40, media_rows=0),
                         layout.render(self.item, comments, 'comments', 40, media_rows=16))
        hint = dashboard.preview_failure_hint(self.item)
        self.assertEqual(layout.render(self.item, [], 'post', 40, media_rows=0, preview_error=hint),
                         layout.render(self.item, [], 'post', 40, media_rows=16, preview_error=hint))

    def test_compact_graphics_still_constrain_one_axis_only_at_different_cell_aspects(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'fixture.png'
            for width, height in ((1600, 900), (900, 1600), (1600, 1600)):
                path.write_bytes(png_header(width, height))
                for pixel_width, pixel_height in ((960, 400), (1920, 800), (960, 640)):
                    pane = dashboard.inline_image_pane(self.item, 40, 0, 14, 96, 20,
                                                       pixel_width, pixel_height, 55)
                    command = dashboard.kitty_image_command(str(path), pane)
                    self.assertEqual((',c=' in command) + (',r=' in command), 1)
                    self.assertIn('t=f,', command)
                    constraint = dashboard.kitty_image_constraint(width, height, pane)
                    self.assertIn(constraint, command)
                    if constraint.startswith('c='):
                        self.assertLessEqual(pane.width_px*height/width, pane.height_px)
                    else:
                        self.assertLessEqual(pane.height_px*width/height, pane.width_px)

    def test_scrolling_does_not_draw_an_image_over_shifted_body_text(self):
        self.assertIsNone(dashboard.inline_image_pane(self.item, 40, 1, 14,
                                                     96, 20, 960, 400, 55))


class AdaptivePreviewTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'requires an owned PTY')
    def test_owned_curses_reader_shows_context_resizes_and_accepts_wheel_input(self):
        import fcntl
        with tempfile.TemporaryDirectory(prefix='signal-dash-adaptive-preview-') as directory:
            root = Path(directory)
            fixture, record, cache = root/'items.json', root/'draw.json', root/'cache.sqlite3'
            fixture.write_text(json.dumps([{'title': 'An image post', 'body': '\n'.join(
                f'OWN_CONTEXT_{index:02}' for index in range(25)), 'image': 'https://fixture.invalid/image.png',
                'url': 'https://fixture.invalid/original'}]))
            bootstrap = f'''
import base64, curses, fcntl, json, struct
from pathlib import Path
import dashboard
fcntl.ioctl(1, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',20,96,960,400))
def prepare(url, directory, *args):
    target=Path(directory)/'fixture.png'
    target.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aN0sAAAAASUVORK5CYII='))
    return str(target)
dashboard.materialize_image=prepare
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
draw=dashboard.draw
def tracked(*args,**kwargs):
    result=draw(*args,**kwargs)
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps({{'size':args[0].getmaxyx(),'scroll':args[5], 'max_scroll':result}}))
    temporary.replace(target)
    return result
dashboard.draw=tracked
dashboard.main()
'''
            with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                def ready(marker):
                    try:
                        terminal.read_until(marker)
                    except AssertionError as error:
                        self.fail(f'{error}; draw={record.read_text()}; tail={bytes(terminal.output[-1200:])!r}')

                terminal.read_until(b'OWN_CONTEXT_00')
                terminal.read_until(b'\x1b_Ga=T,f=100,t=f,r=3,')
                self.assertEqual(json.loads(record.read_text())['size'], [20, 96])
                terminal.output.clear()
                fcntl.ioctl(terminal.master, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',40,96,960,800))
                os.kill(terminal.process.pid, signal.SIGWINCH)
                ready(b'\x1b_Ga=T,f=100,t=f,r=16,')
                self.assertEqual(json.loads(record.read_text())['size'], [40, 96])
                terminal.output.clear()
                fcntl.ioctl(terminal.master, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH',20,96,960,400))
                os.kill(terminal.process.pid, signal.SIGWINCH)
                ready(b'\x1b_Ga=T,f=100,t=f,r=3,')
                terminal.write(b'\x1b[<65;90;10M')
                deadline = time.monotonic()+3
                while time.monotonic()<deadline:
                    state = json.loads(record.read_text())
                    if state['scroll'] == 3:
                        break
                    time.sleep(.01)
                self.assertEqual(state['scroll'], 3)
                terminal.write(b'q')
                # Drain the PTY while waiting; an unread terminal stream can
                # block curses' final restore even after it handles quit.
                self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
