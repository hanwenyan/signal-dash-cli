"""Embedded media shares mouse/keyboard targets, bounded work and reader geometry."""
import contextlib
import curses
import json
import os
from pathlib import Path
import shutil
import signal
import struct
import tempfile
import time
import unittest
from unittest import mock

import dashboard
from item_store import BodyStore
from terminal_input import MouseEvent
from test_dashboard import GridWindow, TerminalHarness, png_header
from test_gallery_navigation import gallery_flow, ITEM, IMAGES


def click_control(label, *, item=ITEM, width=96, expanded=False, scroll=0, shift=False):
    _, end = dashboard.pane_layout(width)
    preview_width = width - end - 4
    left, _ = next((left, control) for left, control in dashboard.media_control_spans(
        item, preview_width, expanded=expanded) if control.label == label)
    return MouseEvent(end + 2 + left + 1, dashboard.preview_image_row(item, preview_width) - scroll,
                      left_click=True, shift=shift)


class MediaToolbarTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_video_gallery_controls_fit_the_minimum_reader_and_share_complete_hitboxes(self):
        for width in (96, 120, 180):
            _, end = dashboard.pane_layout(width)
            room = width - end - 4
            for expanded in (False, True):
                item = {**ITEM, 'video': 'https://fixture.invalid/clip', '_media_index': '1'}
                controls = dashboard.media_control_spans(item, room, expanded=expanded)
                labels = [control.label for _, control in controls]
                self.assertEqual(labels[:4], ['[Play v]', '[Prev]', '2/3', '[Next]'])
                self.assertEqual(labels[-1], '[Fit e]' if expanded else '[Expand e]')
                self.assertTrue(all(left + len(control.label) <= room for left, control in controls))
                self.assertEqual(len(controls), 5)

    def test_boundaries_disable_only_the_impossible_gallery_action(self):
        for index in (0, 1, 2):
            controls = {control.key: control for control in dashboard.media_controls({**ITEM, '_media_index': str(index)})}
            self.assertEqual(controls[ord('[')].enabled, index > 0)
            self.assertEqual(controls[ord(']')].enabled, index < 2)
            self.assertTrue(controls[ord('e')].enabled)
        self.assertEqual(dashboard.media_controls({'title': 'Text only'}), ())
        self.assertEqual([row.label for row in dashboard.media_controls({'video': 'clip'})], ['[Play v]'])

    def test_clipped_buttons_are_never_mouse_targets(self):
        for width in range(1, 42):
            for left, control in dashboard.media_control_spans({**ITEM, 'video': 'clip'}, width):
                self.assertLessEqual(left + len(control.label), width)

    def test_actual_draw_uses_disabled_styles_without_moving_the_image_or_footer(self):
        grid = GridWindow(96, 24)
        source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [ITEM]}
        _, end = dashboard.pane_layout(96)
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
            dashboard.draw(grid, [source], 0, [ITEM], 0, 0, 'Fixture', 'preview', 'post', [])
        row = dashboard.preview_image_row(ITEM, 96 - end - 4)
        controls = dashboard.media_control_spans(ITEM, 96 - end - 4, can_expand=False)
        for left, control in controls:
            char, style = grid.cells[row][end + 2 + left]
            self.assertEqual(char, control.label[0])
            self.assertEqual(bool(style & curses.A_DIM), control.key is None or not control.enabled)
        self.assertIn('[ OPEN ORIGINAL ]', grid.line(21))
        self.assertIn('[ COPY LINK ]', grid.line(21))

    def test_failure_and_short_readers_dim_expand_without_hiding_context(self):
        for height, error in ((24, dashboard.preview_failure_hint(ITEM)), (12, ''), (24, '')):
            grid = GridWindow(96, height)
            source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [ITEM]}
            _, end = dashboard.pane_layout(96)
            room = 96 - end - 4
            with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(grid, [source], 0, [ITEM], 0, 0, 'Fixture', 'preview', 'post', [], preview_error=error)
            left, control = dashboard.media_control_spans(ITEM, room)[-1]
            self.assertEqual(control.key, ord('e'))
            self.assertTrue(grid.cells[dashboard.preview_image_row(ITEM, room)][end + 2 + left][1] & curses.A_DIM)
            self.assertIn('POST_OWN_CONTEXT', '\n'.join(grid.line(row) for row in range(height)))

    def test_expand_and_gallery_clicks_reuse_keyboard_paths_without_flag_changes(self):
        states, actions, flags, _ = gallery_flow([
            click_control('[Expand e]', width=180), click_control('[Next]', width=180, expanded=True),
            click_control('[Fit e]', width=180, expanded=True), click_control('[Prev]', width=180),
        ], width=180, height=40)
        self.assertTrue(any(row['expanded'] and row['media'] == 1 for row in states))
        self.assertEqual((states[-1]['expanded'], states[-1]['media'], states[-1]['focus']), (False, 0, 'preview'))
        self.assertEqual(actions, [])
        self.assertEqual(flags, (1, 1, 0))

    def test_prev_at_start_and_shift_click_do_not_act_or_play(self):
        states, actions, flags, _ = gallery_flow([click_control('[Prev]'), click_control('[Expand e]', shift=True)])
        self.assertTrue(all(row['media'] == 0 and not row['expanded'] for row in states))
        self.assertEqual(actions, [])
        self.assertEqual(flags, (1, 1, 0))

    def test_play_button_and_enter_both_call_the_existing_video_player_once(self):
        item = {**ITEM, 'video': 'https://fixture.invalid/clip'}
        for keys in ([click_control('[Play v]', item=item)], [curses.KEY_RIGHT, 10]):
            states, actions, flags, _ = gallery_flow(keys, fixture_items=[item])
            self.assertEqual(actions, [('play', item['video'], 'kitty')])
            self.assertEqual(flags, (1, 1, 0))

    def test_expand_resets_after_an_item_change_but_not_gallery_navigation(self):
        other = {**ITEM, 'title': 'Another gallery', 'url': 'https://fixture.invalid/other', 'body': 'OTHER_CONTEXT'}
        states, _, _, _ = gallery_flow([curses.KEY_RIGHT]*2 + [ord('e'), ord(']'), curses.KEY_LEFT,
                                                               curses.KEY_DOWN, curses.KEY_RIGHT], fixture_items=[ITEM, other], width=180, height=40)
        self.assertTrue(any(row['expanded'] and row['media'] == 1 for row in states))
        self.assertEqual((states[-1]['title'], states[-1]['expanded']), ('Another gallery', False))
        screen = '\n'.join(''.join(char for char, _ in row) for row in states[-1]['cells'])
        self.assertIn('OTHER_CONTEXT', screen)
        self.assertNotIn('POST_OWN_CONTEXT', screen)

    def test_expand_is_not_a_hidden_comments_or_source_action(self):
        states, _, _, _ = gallery_flow([ord('e'), curses.KEY_RIGHT, ord('e'), curses.KEY_RIGHT, ord('e'), 9, ord('e')], width=180, height=40)
        self.assertFalse(states[0]['expanded'])
        self.assertTrue(any(row['expanded'] for row in states))
        self.assertEqual((states[-1]['mode'], states[-1]['expanded']), ('comments', False))
        self.assertNotIn('[Expand e]', ''.join(char for row in states[-1]['cells'] for char, _ in row))

    def test_keyboard_expand_returns_from_scrolled_reader_and_footer_actions(self):
        states, actions, flags, _ = gallery_flow([curses.KEY_RIGHT]*2 + [ord('j'), curses.KEY_RIGHT, ord('e'),
                                                                                    curses.KEY_RIGHT, 10], width=180, height=40)
        expanded = next(row for row in states if row['expanded'])
        self.assertEqual((expanded['scroll'], expanded['action']), (0, -1))
        self.assertEqual(actions, [(ITEM['url'], 0)])
        self.assertEqual(flags, (1, 1, 0))

    def test_narrow_reader_does_not_offer_or_toggle_an_expansion_with_no_extra_space(self):
        states, _, flags, _ = gallery_flow([click_control('[Expand e]'), ord('e')])
        self.assertTrue(all(not row['expanded'] for row in states))
        self.assertIn('available space', states[-1]['status'])
        self.assertEqual(flags, (1, 1, 0))


class ExpandedGeometryTests(unittest.TestCase):
    def tearDown(self):
        dashboard.clear_content_caches()

    def test_expanded_image_stays_in_reader_and_above_context_at_every_size(self):
        for width in (96, 120, 180, 240):
            for height in (12, 16, 20, 24, 40, 64):
                _, end = dashboard.pane_layout(width)
                room, visible = width - end - 4, height - 6
                pane = dashboard.inline_image_pane(ITEM, room, 0, visible, width, height,
                                                   width * 10, height * 20, end + 3, expanded=True)
                grid = GridWindow(width, height)
                source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [ITEM]}
                with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(grid, [source], 0, [ITEM], 0, 0, 'Fixture', 'preview', 'post', [], media_expanded=True)
                context_row = next(row for row in range(height) if 'POST_OWN_CONTEXT' in grid.line(row))
                self.assertIn('[ OPEN ORIGINAL ]', grid.line(height - 3))
                if pane is not None:
                    self.assertLess(pane.top + pane.display_rows, context_row)
                    self.assertLess(pane.left + pane.display_cols, width)
                    self.assertLess(pane.top + pane.display_rows, height - 3)

    def test_expanded_protocol_preserves_portrait_landscape_and_square_aspects(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'preview.png'
            for shape in ((900, 1600), (1600, 900), (1200, 1200)):
                path.write_bytes(png_header(*shape))
                for terminal_width, terminal_height in ((1800, 800), (3600, 1600), (1800, 1200)):
                    pane = dashboard.inline_image_pane(ITEM, 106, 0, 34, 180, 40,
                                                       terminal_width, terminal_height, 73, expanded=True)
                    self.assertEqual((pane.display_cols, pane.display_rows), (106, 23))
                    command = dashboard.kitty_image_command(str(path), pane)
                    self.assertEqual((',c=' in command) + (',r=' in command), 1)
                    self.assertIn('t=f,', command)
                    constraint = dashboard.kitty_image_constraint(*shape, pane)
                    if constraint.startswith('c='):
                        self.assertLessEqual(pane.width_px * shape[1] / shape[0], pane.height_px)
                    else:
                        self.assertLessEqual(pane.height_px * shape[0] / shape[1], pane.width_px)
        self.assertIsNone(dashboard.inline_image_pane(ITEM, 106, 1, 34, 180, 40, 1800, 800, 73, expanded=True))

    def test_expand_reuses_the_active_body_and_cached_image_instead_of_reloading(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as cache, contextlib.closing(BodyStore(cache)) as bodies:
            dashboard.cache_items(cache, 'fixture', [ITEM])
            item = dashboard.cached_items(cache, 'fixture', body_store=bodies)[0]
            layout = dashboard.ReaderLayout()
            compact = layout.render(item, [], 'post', 106)
            expanded = layout.render(item, [], 'post', 106, media_rows=23, media_expanded=True)
            self.assertNotEqual(compact, expanded)
            self.assertIn('[Fit e]', str(expanded))
            self.assertEqual(layout.render(item, [], 'post', 106), compact)
            self.assertEqual(bodies.cache_stats()['misses'], 1)

    def test_expand_availability_requires_a_larger_budget_and_fit_survives_resize_or_failure(self):
        self.assertFalse(dashboard.can_expand_image(ITEM, 40, 18))
        self.assertFalse(dashboard.can_expand_image(ITEM, 106, 6))
        self.assertTrue(dashboard.can_expand_image(ITEM, 106, 34))
        self.assertTrue(dashboard.can_expand_image(ITEM, 40, 60))
        for height, error in ((12, ''), (24, dashboard.preview_failure_hint(ITEM))):
            grid = GridWindow(96, height)
            source = {'id': 'fixture', 'title': 'Fixture', 'type': 'json', '_items': [ITEM]}
            _, end = dashboard.pane_layout(96)
            room = 96 - end - 4
            with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                dashboard.draw(grid, [source], 0, [ITEM], 0, 0, 'Fixture', 'preview', 'post', [],
                               media_expanded=True, preview_error=error)
            left, control = dashboard.media_control_spans(ITEM, room, expanded=True)[-1]
            self.assertEqual(control.label, '[Fit e]')
            self.assertFalse(grid.cells[dashboard.preview_image_row(ITEM, room)][end + 2 + left][1] & curses.A_DIM)


class GalleryPrefetchTests(unittest.TestCase):
    def test_neighbours_take_priority_but_never_walk_the_whole_gallery(self):
        item = {**ITEM, 'images': json.dumps([f'https://fixture.invalid/image-{n}.png' for n in range(500)]), '_media_index': '250'}
        urls = dashboard.image_prefetch_urls([item, {'image': 'https://fixture.invalid/other.png'}], 0, set(), 3)
        self.assertEqual(urls, [f'https://fixture.invalid/image-{n}.png' for n in (250, 251, 249)])
        self.assertEqual(dashboard.image_prefetch_urls([item], 0, set(urls), 3), [])

    def test_cache_hits_and_slot_limit_do_not_expand_the_keep_interest_window(self):
        item = {**ITEM, '_media_index': '1'}
        items = [item, {'image': 'https://fixture.invalid/other.png'}]
        wanted = dashboard.image_prefetch_urls(items, 0, set(), 3)
        self.assertEqual(wanted, [IMAGES[1], IMAGES[2], IMAGES[0]])
        for slots in (0, 1, 2, 3):
            for excluded in (set(), {IMAGES[1]}, set(IMAGES)):
                admitted = dashboard.image_prefetch_urls(items, 0, excluded, slots)
                self.assertTrue(set(admitted).issubset(wanted))
                self.assertLessEqual(len(admitted), slots)

    def test_gallery_ends_duplicate_urls_and_nonzero_start_remain_bounded(self):
        items = [{'image': 'https://fixture.invalid/outside.png'}, dict(ITEM), dict(ITEM), {'image': 'https://fixture.invalid/next.png'}]
        self.assertEqual(dashboard.image_prefetch_urls(items, 1, set(), 3), [IMAGES[0], IMAGES[1], 'https://fixture.invalid/next.png'])
        self.assertEqual(dashboard.image_prefetch_urls(items, 1, {IMAGES[0], IMAGES[1]}, 1), ['https://fixture.invalid/next.png'])


@unittest.skipUnless(os.name == 'posix' and shutil.which('sips'), 'requires an owned PTY and sips')
class MediaToolbarTerminalTests(unittest.TestCase):
    def test_real_packets_writer_gallery_cache_expand_scroll_resize_and_footer(self):
        import fcntl
        from test_image_previews import png
        with tempfile.TemporaryDirectory(prefix='signal-dash-media-packets-') as directory:
            root = Path(directory)
            originals = []
            for index, (width, height) in enumerate(((120, 80), (80, 120), (100, 100))):
                path = root / f'image-{index}.png'
                path.write_bytes(png(width, height))
                originals.append(str(path))
            item = {**ITEM, 'images': json.dumps(originals), 'body': '\n'.join(f'OWN_CONTEXT_{n:02}' for n in range(30))}
            fixture, record, cache = root / 'items.json', root / 'state.json', root / 'cache.sqlite3'
            fixture.write_text(json.dumps([item]))
            bootstrap = f'''
import curses, json
from pathlib import Path
import dashboard
record=Path({str(record)!r})
stats={{'prepared':0,'pending':0}}
original_prepare=dashboard.materialize_image
def prepare(*args,**kwargs):
    stats['prepared']+=1
    return original_prepare(*args,**kwargs)
dashboard.materialize_image=prepare
original_draw=dashboard.draw
def draw(*args,**kwargs):
    result=original_draw(*args,**kwargs)
    frame=vars(__import__('sys')._getframe(1).f_locals['self'])
    stats['pending']=max(stats['pending'],len(frame['image_worker'].pending))
    item=args[3][args[4]] if args[3] else {{}}
    state={{'focus':args[7],'media':dashboard.media_index(item),'expanded':kwargs.get('media_expanded',False),
           'scroll':args[5],'action':args[10],'source':args[1][args[2]]['id'],'height':args[0].getmaxyx()[0],**stats}}
    staging=record.with_suffix('.tmp')
    staging.write_text(json.dumps(state)); staging.replace(record)
    return result
dashboard.draw=draw
original_show=dashboard.InlineImage.show
def show(self,path,pane):
    result=original_show(self,path,pane)
    state=json.loads(record.read_text())
    state.update(rendered_media=state['media'],rendered_expanded=state['expanded'],
                 prepared=stats['prepared'],pane=list(pane))
    staging=record.with_suffix('.tmp')
    staging.write_text(json.dumps(state)); staging.replace(record)
    return result
dashboard.InlineImage.show=show
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network'))
dashboard.main()
'''
            with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline = time.monotonic() + 4
                    state = {}
                    while time.monotonic() < deadline:
                        if record.exists():
                            state = json.loads(record.read_text())
                            if predicate(state):
                                return state
                        self.assertIsNone(terminal.wait(timeout=.02), f'UI exited: {bytes(terminal.output[-1000:])!r}')
                    self.fail(f'owned media state not reached: {state}')

                def click(label, *, expanded=False, width=180):
                    event = click_control(label, item=item, width=width, expanded=expanded)
                    terminal.write(f'\x1b[<0;{event.x + 1};{event.y + 1}M\x1b[<0;{event.x + 1};{event.y + 1}m'.encode())

                terminal.read_until(b'SOURCES')
                terminal.select_source('json')
                await_state(lambda row: row['source'] == 'json' and row.get('rendered_media') == 0 and row['prepared'] >= 2)
                click('[Next]')
                state = await_state(lambda row: row['media'] == 1 and row.get('rendered_media') == 1)
                self.assertLessEqual(state['pending'], dashboard.MAX_IMAGES_PREFETCHED)
                click('[Expand e]')
                state = await_state(lambda row: row.get('rendered_expanded') is True)
                self.assertEqual((state['pane'][-2], state['pane'][-1]), (106, 23))
                prepared = state['prepared']
                click('[Fit e]', expanded=True)
                state = await_state(lambda row: row.get('rendered_expanded') is False)
                self.assertEqual((state['pane'][-2], state['pane'][-1]), (52, 16))
                self.assertEqual(state['prepared'], prepared)
                # SGR wheel still scrolls reader text; enlargement returns to
                # the image without interpreting packet suffixes as read keys.
                terminal.write(b'\x1b[<65;90;12M')
                await_state(lambda row: row['scroll'] > 0)
                terminal.write(b'e')
                await_state(lambda row: row['expanded'] and row['scroll'] == 0)
                fcntl.ioctl(terminal.master, dashboard.termios.TIOCSWINSZ, struct.pack('HHHH', 20, 96, 400, 960))
                os.kill(terminal.process.pid, signal.SIGWINCH)
                state = await_state(lambda row: row['height'] == 20 and row.get('rendered_expanded'))
                self.assertLess(state['pane'][1] + state['pane'][-1], 17)
                terminal.write(b'e')
                await_state(lambda row: row['height'] == 20 and not row['expanded'])
                terminal.write(b'\x1b[C\x1b[C')
                state = await_state(lambda row: row['action'] == 1)
                self.assertEqual(state['media'], 1)
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'ResourceWarning', terminal.output)


class EmbeddedMediaDemoTests(unittest.TestCase):
    def test_generated_demo_is_local_and_failure_is_an_explicit_fixture(self):
        from benchmarks import embedded_media
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(embedded_media.subprocess, 'run') as run:
            root = Path(directory)
            items = embedded_media.make_items(root)
            self.assertEqual(len(items), 4)
            self.assertEqual(len(json.loads(items[0]['images'])), 3)
            self.assertTrue(all(str(root) in str(item.get('images') or item.get('image') or item.get('video')) for item in items))
            self.assertTrue(items[3]['image'].endswith('missing.png'))
            for call in run.call_args_list:
                self.assertLessEqual(call.kwargs['timeout'], 20)
                self.assertTrue(call.kwargs['check'])
                self.assertEqual(call.args[0][0], 'ffmpeg')
                self.assertNotIn('http', ' '.join(call.args[0]))


if __name__ == '__main__':
    unittest.main()
