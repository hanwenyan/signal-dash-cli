"""Two-line posts in the list, and the n / c keys that work through it."""
import contextlib
import curses
import time
import unittest
from unittest import mock

import cache_jobs
import cell_text
import dashboard
import flag_writes
import queue_search
from item_store import BodyStore
from test_dashboard import GridWindow
import test_ui_writes

N, C, Z, Q = ord('n'), ord('c'), ord('z'), ord('q')
LONG = 'A headline that is long enough to need a second line in every list the dashboard can draw, and then some more words'


def post(title, url=None, **fields):
    return {'title': title, 'url': url or 'https://fixture.invalid/' + title, 'body': 'OWN_' + title,
            'published': '2026-10-14T00:00:00Z', **fields}


class RowTests(unittest.TestCase):
    def draw(self, items, width=180, height=24, selected=0, source=None):
        window = GridWindow(width, height)
        source = source or {'id': 'today', 'title': 'Today', 'type': 'combined', 'view': 'saved', '_items': []}
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
            dashboard.draw(window, [source], 0, items, selected, 0, '', 'items', 'post', None)
        left, right = dashboard.pane_layout(width)
        return [window.line(row)[left + 2:right or width].rstrip() for row in range(height)]

    def test_second_line_continues_the_headline_and_names_the_source(self):
        for width in (52, 96, 180):
            with self.subTest(width=width):
                rows = self.draw([post(LONG, source='Fixture Daily'), post('Short', source='Other')], width)
                self.assertIn('A headline that is long', rows[2])
                self.assertIn('…', rows[3])
                self.assertIn('Fixture D', rows[3])
                self.assertIn('Short', rows[4])
                self.assertTrue(rows[5].strip().startswith('Other'))
                shown = rows[2][4:].strip() + ' ' + rows[3].split('…')[0].strip()
                self.assertTrue(LONG.startswith(shown), shown)

    def test_a_single_feed_does_not_repeat_its_own_name(self):
        rows = self.draw([post('Short', source='Fixture Daily')],
                         source={'id': 'one', 'title': 'Fixture Daily', 'type': 'rss', '_items': []})
        self.assertNotIn('Fixture Daily', rows[3])

    def test_health_rows_stay_on_one_line(self):
        self.assertEqual(dashboard.list_layout({'view': 'health'}, 40), (1, 36))
        self.assertEqual(dashboard.list_layout({}, 40), (2, 18))
        self.assertEqual(dashboard.list_layout({}, dashboard.MIN_ROWS), (2, 2))

    def test_the_selected_post_is_always_drawn_whole(self):
        items = [post(f'Post {index}', source='Fixture') for index in range(30)]
        for height in (12, 13, 24, 25):
            for selected in (0, 7, 29):
                with self.subTest(height=height, selected=selected):
                    rows = self.draw(items, 60, height, selected)
                    row = next(index for index, text in enumerate(rows) if text.endswith(f'Post {selected}'))
                    self.assertLess(row + 1, height - 2)
                    self.assertIn('Fixture', rows[row + 1])

    def test_every_pane_fits_a_phone(self):
        items = [post(LONG, source='Fixture Daily', video='https://fixture.invalid/v.mp4' if index % 2 else '',
                      image='https://fixture.invalid/i.png') for index in range(9)]
        source = {'id': 'today', 'title': 'Today', 'type': 'combined', 'view': 'saved', '_items': []}
        broken = {'id': 'one', 'title': 'One', 'type': 'rss', '_error': 'offline', '_items': []}
        for width in (dashboard.MIN_COLUMNS, 36, 42, 44, 52):
            for height in (dashboard.MIN_ROWS, 14, 39):
                for focus in ('sources', 'items', 'preview'):
                    for selected in (0, 1):
                        with self.subTest(width=width, height=height, focus=focus, selected=selected), \
                                mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                            window = GridWindow(width, height)
                            dashboard.draw(window, [source, broken], 0, items, selected, 0, 'Marked 5 read · z Undo', focus, 'post', None)
                            self.assertIn('q Quit', window.line(height - 1))
                            self.assertIn('Marked 5 read', window.line(height - 2))
                            self.assertNotIn('Resize', '\n'.join(window.line(row) for row in range(height)))

    def test_wide_text_fills_both_lines_without_overflowing(self):
        for first, second in ((10, 4), (20, 12), (33, 1)):
            for title in ('人工智能实验室发布了新的开源模型并公布了全部训练细节', LONG, 'x' * 90, ''):
                with self.subTest(first=first, second=second, title=title[:12]):
                    lines = dashboard.headline_lines(title, first, second)
                    self.assertLessEqual(cell_text.cells(lines[0]), first)
                    self.assertLessEqual(cell_text.cells(lines[1]), second)
        self.assertEqual(dashboard.headline_lines('', 20, 10), ('Untitled', ''))


class UnreadPositionTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(':memory:')
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.sources = [{'id': identity, 'title': identity.upper(), 'type': 'rss', 'url': f'https://fixture.invalid/{identity}'}
                        for identity in ('a', 'b')]
        for identity in ('a', 'b'):
            dashboard.cache_items(self.connection, identity, [
                post(f'{identity}{index}', f'https://fixture.invalid/shared{index}' if index % 5 == 0 else None,
                     published=f'2026-10-{10 + index % 7:02}T00:00:00Z') for index in range(12)], 30)
        with self.connection:
            self.connection.execute("UPDATE items SET read=1 WHERE rowid % 3 = 0")
        bodies = self.enterContext(contextlib.closing(BodyStore(self.connection)))
        self.store = self.enterContext(contextlib.closing(dashboard.make_queue_store(self.connection, self.sources, bodies)))

    def lists(self):
        for name, scope in (('unread', {'view': 'unread'}), ('media', {'view': 'media'}), ('source', {'source_id': 'a'}),
                            ('raw', {'source_id': 'b', 'raw': True})):
            yield name, self.store.rows(**scope)

    def test_next_unread_matches_a_walk_down_the_list(self):
        for name, rows in self.lists():
            unread = [index for index in range(len(rows)) if rows[index]['_read'] != '1']
            for index in range(-1, len(rows)):
                with self.subTest(name=name, index=index):
                    expected = next((value for value in unread if value > index), None)
                    self.assertEqual(rows.next_unread(index), expected)
                    self.assertEqual(dashboard.next_unread_index(rows, index), expected)

    def test_a_merged_row_with_one_unread_copy_is_unread(self):
        with self.connection:
            self.connection.execute("UPDATE items SET read=1")
            self.connection.execute("UPDATE items SET read=0 WHERE source_id='b' AND json_extract(data,'$.url') LIKE '%shared5'")
        rows = self.store.rows(view='media')
        self.assertEqual(len(rows), 0)
        rows = self.store.rows(source_id='b')
        index = next(index for index in range(len(rows)) if rows[index]['url'].endswith('shared5'))
        self.assertEqual(rows.next_unread(-1), index)

    def test_search_results_skip_read_posts(self):
        rows = self.store.rows(source_id='a')
        identities = [identity for identity, in self.connection.execute(
            "SELECT rowid FROM items WHERE source_id='a' ORDER BY position")]
        found = queue_search.MatchedRows(rows, identities[1:9])
        unread = [index for index in range(len(found)) if found[index]['_read'] != '1']
        self.assertTrue(0 < len(unread) < len(found))
        for index in range(-1, len(found)):
            self.assertEqual(found.next_unread(index), next((value for value in unread if value > index), None))
        self.assertEqual({target[1] for target in found.unread_targets(last=unread[0])}, {found[unread[0]]['_item_id']})

    def test_targets_stop_at_the_given_row_and_include_its_duplicates(self):
        for name, rows in self.lists():
            for last in range(len(rows)):
                with self.subTest(name=name, last=last):
                    stories = {row['url'] for row in (rows[index] for index in range(last + 1))}
                    expected = {target for target in rows.unread_targets()
                                if self.connection.execute("SELECT json_extract(data,'$.url') FROM items WHERE source_id=? AND item_id=?",
                                                           target[:2]).fetchone()[0] in stories}
                    self.assertEqual(set(rows.unread_targets(last=last)), expected)

    def test_marking_part_of_a_list_never_loads_a_body(self):
        rows = self.store.rows(view='unread')
        with mock.patch.object(BodyStore, 'read', side_effect=AssertionError('loaded a body')):
            targets = rows.unread_targets(last=2)
            rows.next_unread(0)
        remaining = [rows[index]['url'] for index in range(3, len(rows))]
        flag_writes.mark_all_read(self.connection, targets)
        rows = self.store.rows(view='unread')
        self.assertEqual([rows[index]['url'] for index in range(len(rows))], remaining)


class KeyTests(unittest.TestCase):
    exercise = test_ui_writes.UIWriteTests.exercise

    def run_keys(self, *keys, width=180, posts=None, before_c=None):
        frames = []
        # -1 is a quiet input poll: it lets the UI draw a finished write.
        keys = [key for pressed in keys for key in (pressed, *[-1] * 20)]
        waiting = [before_c] if before_c else []

        def hook(writes, key):
            if key == C and waiting:
                waiting.pop()(writes)
            elif key == -1:
                time.sleep(.003)
        result, _ = self.exercise(keys=keys, captures=frames, width=width, key_hook=hook, posts=posts)
        return [row[0] for row in result], ['\n'.join(''.join(cell[0] for cell in row) for row in frame) for frame in frames]

    def test_c_marks_the_selected_post_and_those_above_and_z_restores_them(self):
        read, text = self.run_keys(C, Q)
        self.assertEqual(sum(read), 1)
        self.assertTrue(any('Marked 1 read · z Undo' in frame for frame in text))
        self.assertEqual(self.run_keys(C, Z, Q)[0], [0, 0])

    def unread_view(self):
        """A tap that opens Unread, and one for the third post in it."""
        row = next(row for row, text in enumerate(self.run_keys(Q)[1][-1].split('\n')) if 'Unread' in text)
        posts = [post(f'Post {index}') for index in range(6)]
        opened = dashboard.MouseEvent(8, row, 0, True)
        lines = self.run_keys(opened, Q, posts=posts)[1][-1].split('\n')
        row = next(row for row, text in enumerate(lines) if 'Post 2' in text)
        return posts, opened, dashboard.MouseEvent(lines[row].index('Post 2'), row, 0, True)

    def test_a_second_c_in_unread_starts_again_from_the_top(self):
        posts, opened, third = self.unread_view()
        self.assertEqual(self.run_keys(opened, third, C, Q, posts=posts)[0], [1, 1, 1, 0, 0, 0])
        self.assertEqual(self.run_keys(opened, third, C, C, Q, posts=posts)[0], [1, 1, 1, 1, 0, 0])

    def test_c_asks_first_when_a_refresh_added_posts_above(self):
        posts, opened, third = self.unread_view()

        def refresh(title):
            def arrive(writes):
                items = [post(title), *posts] if title else posts
                prepared = dashboard.prepare_cache_items('a', items)
                self.assertTrue(writes.submit(cache_jobs.Refresh.freeze('a', dashboard.SourceRefresh(prepared, 'k')), user=False))
                deadline = time.monotonic() + 2
                while writes.writer.pending and not writes.writer.received.is_set() and time.monotonic() < deadline:
                    time.sleep(.001)
            return arrive
        read, text = self.run_keys(opened, third, C, Q, posts=posts, before_c=refresh('New'))
        self.assertEqual(read, [0, 1, 0, 0, 0, 0, 0])  # Tapping another post marked the first.
        self.assertTrue(any('c again marks 3 posts read, some of them unseen. Any other key cancels.' in frame for frame in text))
        self.assertEqual(self.run_keys(opened, third, C, C, Q, posts=posts, before_c=refresh('New'))[0], [1, 1, 1, 1, 0, 0, 0])
        # The filter key keeps the place in the list, and cancels the question.
        self.assertEqual(self.run_keys(opened, third, C, ord('f'), C, Q, posts=posts, before_c=refresh('New'))[0][0], 0)
        # An update that adds nothing does not ask.
        self.assertEqual(self.run_keys(opened, third, C, Q, posts=posts, before_c=refresh(''))[0], [1, 1, 1, 0, 0, 0])

    def test_the_author_panel_can_be_closed_by_tapping(self):
        panel = self.run_keys(curses.KEY_RIGHT, ord('a'), Q, width=42)[1][-1].rstrip('\n').split('\n')
        self.assertIn('‹', panel[0])
        row = next(index for index in reversed(range(len(panel))) if 'Esc Back' in panel[index])
        for tap in (dashboard.MouseEvent(2, 0, 0, True), dashboard.MouseEvent(panel[row].index('Esc Back') + 1, row, 0, True)):
            with self.subTest(tap=tap):
                after = self.run_keys(curses.KEY_RIGHT, ord('a'), tap, Q, width=42)[1][-1].rstrip('\n').split('\n')
                self.assertNotIn('Mute', after[row])
                self.assertNotEqual(after[0], panel[0])

    def test_taps_open_a_source_and_a_post_and_the_heading_goes_back(self):
        def tap(x, y):
            return dashboard.MouseEvent(x, y, 0, True)
        source = next(row for row, text in enumerate(self.run_keys(Q, width=42)[1][-1].split('\n')) if 'Unread' in text)
        _, text = self.run_keys(tap(8, source), Q, width=42)
        self.assertIn('‹ UNREAD', text[-1].split('\n')[0])
        _, text = self.run_keys(tap(8, source), tap(8, 4), Q, width=42)
        self.assertIn('‹ [', text[-1].split('\n')[0])
        _, text = self.run_keys(tap(8, source), tap(8, 4), tap(3, 0), Q, width=42)
        self.assertIn('‹ UNREAD', text[-1].split('\n')[0])
        _, text = self.run_keys(tap(8, source), tap(3, 0), Q, width=42)
        self.assertIn('SOURCES', text[-1].split('\n')[0])

    def test_footer_labels_work_as_buttons(self):
        def tap_label(label, *before):
            frame = self.run_keys(*before, Q, width=42)[1][-1].rstrip('\n').split('\n')
            row = next(index for index in reversed(range(len(frame))) if 'q Quit' in frame[index])
            self.assertIn(label, frame[row])
            return dashboard.MouseEvent(frame[row].index(label) + 1, row, 0, True)
        forward = tap_label('→ Items')
        self.assertIn('‹', self.run_keys(forward, Q, width=42)[1][-1].split('\n')[0])
        back = tap_label('← Back', forward)
        self.assertIn('SOURCES', self.run_keys(forward, back, Q, width=42)[1][-1].split('\n')[0])
        self.run_keys(tap_label('q Quit'), width=42)  # Ends without a typed q.

    def test_n_opens_the_next_post_and_marks_the_one_it_leaves(self):
        read, _ = self.run_keys(curses.KEY_RIGHT, N, Q)
        self.assertEqual(sum(read), 1)
        _, text = self.run_keys(curses.KEY_RIGHT, N, N, N, Q)
        self.assertTrue(any('No unread posts below this one.' in frame for frame in text))


if __name__ == '__main__':
    unittest.main()
