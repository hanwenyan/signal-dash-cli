"""Actual raw arrow/SGR input through the grouped UI; never native proof."""
import contextlib
import curses
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import dashboard
import source_groups
from item_store import BodyStore
from test_dashboard import GridWindow
from test_source_groups import NOW, SHARED, physical_sources, post

DOWN, UP, LEFT, RIGHT, BTAB = '\x1b[B', '\x1b[A', '\x1b[D', '\x1b[C', '\x1b[Z'


def select_view(sidebar, view):
    """Navigate from Today using visible selectable entries, not fixed offsets."""
    indices = [row.index for row in sidebar.rows() if row.index is not None]
    return DOWN * indices.index(sidebar.views[view])


def click_row(sidebar, *, view='', label='', column=9):
    rows = sidebar.window(sidebar.views['today'], 36)
    selected = sidebar.views[view] if view else None
    position = next(index for index, row in enumerate(rows)
                    if (view and row.index == selected) or (label and row.label == label))
    return f'\x1b[<0;{column};{position+3}M'


class TopicInputTests(unittest.TestCase):
    def exercise(self, keys, *, width=180, height=40, personal=False, catalog=False):
        workers, frames, refresh_requests = [], [], []

        class IdleWorker:
            def __init__(self, concurrency=1, on_close=None, max_pending=None, *, daemon=True):
                self.pending, self.closed, self.threads = set(), False, []
                self.max_pending, self.on_close = max_pending, on_close
                workers.append(self)
            def submit(self, key, *_args, **_kwargs):
                if self.closed or key in self.pending or len(self.pending) >= self.max_pending:
                    return False
                self.pending.add(key)
                return True
            def poll(self, limit=None): return []
            def close(self):
                if not self.closed:
                    self.closed = True
                    self.pending.clear()
                    if self.on_close:
                        self.on_close()

        class InputWindow(GridWindow):
            def __init__(self):
                super().__init__(width, height)
                self.keys = list(map(ord, keys))
            def timeout(self, value): pass
            def keypad(self, value): pass
            def clearok(self, value): pass
            def getch(self):
                if not self.keys:
                    raise AssertionError('Input loop consumed quit without exiting')
                return self.keys.pop(0)

        real_draw, real_schedule = dashboard.draw, dashboard.RefreshSchedule

        def capture(*args, **kwargs):
            result = real_draw(*args, **kwargs)
            window, sources, selected, items, selected_item = args[:5]
            frames.append({'columns': width, 'height': height, 'cells': [row.copy() for row in window.cells],
                           'source': sources[selected]['title'], 'source_id': sources[selected]['id'],
                           'focus': args[7], 'preview_mode': args[8], 'preview_scroll': args[5],
                           'sources_top': kwargs.get('sources_top'), 'items_top': kwargs.get('items_top'),
                           'title': items[selected_item].get('title') if items else '',
                           'expanded': sorted(sources[index]['title'] for index in sidebar.expanded)})
            return result

        def schedule(sources):
            value = real_schedule(sources)
            original = value.request
            def request(worker, identity, force=False):
                if force:
                    refresh_requests.append(identity)
                return original(worker, identity, force)
            value.request = request
            return value

        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml')) if catalog else physical_sources()
        if personal:
            sources += [{'id': 'gmail', 'title': 'Private fixture inbox', 'type': 'gmail', 'group': ''},
                        {'id': 'local', 'title': 'Local media', 'type': 'local', 'group': ''}]
        with tempfile.TemporaryDirectory() as directory, \
             contextlib.closing(dashboard.open_cache(Path(directory) / 'fixture.sqlite3')) as connection, \
             mock.patch.object(dashboard.time, 'time', return_value=NOW), \
             mock.patch.object(dashboard.time, 'monotonic', return_value=100):
            dashboard.cache_items(connection, 'a', [post('Shared A', SHARED), post('Older A', published='2026-10-07')])
            dashboard.cache_items(connection, 'b', [post('Shared B', SHARED), post('Newest B', published='2026-10-11T01:00:00Z')])
            dashboard.cache_items(connection, 'c', [post('Outside C', SHARED, published='2026-10-11T02:00:00Z')])
            if catalog:
                for source in sources:
                    dashboard.cache_items(connection, source['id'], [post('Generated headline · ' + source['title'],
                        'https://fixture.invalid/' + source['id'])])
            with contextlib.closing(BodyStore(connection)) as bodies, \
                 contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)) as store:
                for source in sources:
                    source['_items'], source['_display_items'] = store.rows(source_id=source['id'], raw=True), store.rows(source_id=source['id'])
                    dashboard.load_source_state(connection, source)
                dashboard.add_combined_views(sources, store)
                sidebar = source_groups.Sidebar(sources)
                if callable(keys): keys = keys(sidebar)
                window = InputWindow()
                with mock.patch.object(dashboard, 'BackgroundWorker', IdleWorker), \
                     mock.patch.object(dashboard, 'InlineImage'), \
                     mock.patch.object(dashboard, 'clear_terminal_graphics'), \
                     mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')), \
                     mock.patch.object(dashboard, 'draw', side_effect=capture), \
                     mock.patch.object(dashboard, 'RefreshSchedule', side_effect=schedule), \
                     mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard._run_ui(window, sources, connection, 'Generated topic review.', bodies, store, sidebar=sidebar)
                self.assertTrue(all(worker.closed and not worker.pending for worker in workers))
                flags = connection.execute('SELECT source_id,position,read,saved,hidden FROM items ORDER BY source_id,position').fetchall()
                dashboard.clear_content_caches()
                return {'frames': frames, 'flags': flags, 'refresh_requests': refresh_requests,
                        'cache': store.cache_stats(), 'bodies': bodies.cache_stats()}

    def test_group_enter_selects_combined_feed_and_right_enters_own_content(self):
        result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + '\r' + RIGHT + 'q')
        last = result['frames'][-1]
        self.assertEqual((last['source'], last['focus'], last['title']), ('Daily brief', 'preview', 'Newest B'))
        self.assertIn('Newest B_OWN_END', ''.join(char for row in last['cells'] for char, _ in row))
        self.assertFalse(any(read for _, _, read, _, _ in result['flags']))

    def test_keyboard_expand_select_child_collapse_and_keep_pane_arrows(self):
        result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + ' ' + LEFT + RIGHT + LEFT + DOWN + 'q')
        last = result['frames'][-1]
        self.assertEqual((last['source'], last['focus']), ('News A', 'sources'))
        self.assertEqual(last['expanded'], ['Daily brief'])
        collapsed = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + '  ' + DOWN + 'q')['frames'][-1]
        self.assertEqual(collapsed['source'], 'Business & finance')
        self.assertEqual(collapsed['expanded'], [])

    def test_shift_tab_reverses_and_loops_all_panes(self):
        frames = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + '\t\t' + BTAB * 3 + 'q')['frames']
        self.assertEqual([frame['focus'] for frame in frames[-6:]], ['sources', 'items', 'preview', 'items', 'sources', 'preview'])

    def test_mouse_label_and_disclosure_select_or_expand_the_same_group(self):
        result = self.exercise(lambda sidebar: click_row(sidebar, view='topic:daily brief') +
                               click_row(sidebar, view='topic:daily brief', column=3) + DOWN + 'q')
        self.assertEqual(result['frames'][-1]['source'], 'News A')
        self.assertEqual(result['frames'][-1]['expanded'], ['Daily brief'])
        self.assertEqual(result['frames'][-3]['source'], 'Daily brief')

    def test_mouse_section_heading_is_not_selectable(self):
        result = self.exercise(lambda sidebar: click_row(sidebar, label='COLLECTIONS') + 'q')
        self.assertEqual(result['frames'][-1]['source'], 'Today')

    def test_source_wheel_moves_viewport_without_changing_selection(self):
        result = self.exercise('\x1b[<65;3;5Mq', height=13)
        before, after = result['frames'][0], result['frames'][-1]
        self.assertEqual(after['sources_top'], 3)
        self.assertEqual((after['source'], after['title'], after['focus']),
                         (before['source'], before['title'], before['focus']))
        self.assertFalse(any(read for _, _, read, _, _ in result['flags']))

    def test_click_after_scrolling_sources_uses_the_visible_row(self):
        result = self.exercise('\x1b[<65;3;5M\x1b[<0;9;3Mq', height=13)
        self.assertEqual(result['frames'][-1]['sources_top'], 3)
        self.assertEqual(result['frames'][-1]['source'], 'Unread')

    def test_group_refresh_requests_only_members_even_when_all_sources_are_pending(self):
        result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + 'rq')
        self.assertEqual(result['refresh_requests'], ['a', 'b'])

    def test_reader_health_return_restores_child_and_expansion(self):
        frames = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + ' ' + DOWN + RIGHT * 2 + 'iiq')['frames']
        self.assertEqual((frames[-1]['source'], frames[-1]['focus']), ('News A', 'preview'))
        self.assertEqual(frames[-1]['expanded'], ['Daily brief'])

    def test_group_read_on_leave_updates_only_previous_visible_story(self):
        result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + RIGHT + DOWN + 'q')
        self.assertEqual(result['frames'][-1]['title'], 'Shared A')
        self.assertEqual([(identity, position) for identity, position, read, _, _ in result['flags'] if read], [('b', 1)])

    def test_home_end_and_short_sidebar_click_mapping_stay_in_bounds(self):
        for width, height in ((96, 12), (180, 40)):
            with self.subTest(width=width, height=height):
                result = self.exercise(lambda sidebar: 'Gg' + select_view(sidebar, 'topic:daily brief') + '\r' + RIGHT + 'q', width=width, height=height)
                self.assertEqual((result['frames'][-1]['source'], result['frames'][-1]['focus']), ('Daily brief', 'preview'))

    def test_mail_and_local_only_appear_when_configured(self):
        result = self.exercise('Gq', personal=True)
        self.assertEqual(result['frames'][-1]['source'], 'Source health')
        first = ''.join(char for row in result['frames'][0]['cells'] for char, _ in row)
        self.assertIn('PERSONAL', first)
        self.assertIn('Mail', first)
        self.assertIn('Local media', first)
        self.assertNotIn('Private fixture inbox', first)

    def test_public_catalog_lists_the_closed_reddit_feed_under_paused_with_visible_controls(self):
        for width in (96, 180):
            with self.subTest(width=width):
                result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + 'q', width=width, height=24, catalog=True)
                frame = result['frames'][-1]
                text = '\n'.join(''.join(char for char, _ in row) for row in frame['cells'])
                self.assertEqual(frame['source'], 'Daily brief')
                self.assertIn('Space Expand/collapse', text)
                self.assertIn('Enter Feed', text)
                self.assertIn('q Quit', text)
                self.assertEqual(frame['expanded'], [])
                self.assertNotIn('> Reddit', text)
                self.assertIn('> Paused feeds', text)
                self.assertNotIn('r/accelerate', text)  # Its child is collapsed.
                self.assertIn('ALL DATES', ''.join(char for char, _ in frame['cells'][0]))

    def test_public_catalog_expansion_reads_the_child_with_its_own_body(self):
        result = self.exercise(lambda sidebar: select_view(sidebar, 'topic:daily brief') + ' ' + DOWN * 2 + RIGHT * 2 + 'q', width=180, height=24, catalog=True)
        frame = result['frames'][-1]
        self.assertEqual((frame['source'], frame['focus']), ('Hacker News', 'preview'))
        reader_start = dashboard.pane_layout(180)[1] + 2
        reader = ''.join(char for row in frame['cells'][2:-2] for char, _ in row[reader_start:])
        self.assertIn('Hacker News_OWN_END', reader)
        self.assertNotIn('Techmeme_OWN_END', reader)


if __name__ == '__main__':
    unittest.main()
