"""A resize during cache handoff must not paint outside the curses window."""
from contextlib import nullcontext
import curses
from types import SimpleNamespace
import unittest
from unittest import mock

from test_dashboard import GridWindow
import test_ui_writes
import ui_writes


class PendingResizeTests(unittest.TestCase):
    def test_pending_snapshot_survives_tiny_terminal_and_keeps_the_save(self):
        original_frame = ui_writes.Writes.frame
        original_size = GridWindow.getmaxyx
        original_draw = GridWindow.addnstr
        original_cache = test_ui_writes.dashboard.open_cache

        def owned_cache(path):
            connection = original_cache(path)
            connection.execute('PRAGMA journal_mode=WAL').close()
            return connection

        for height, width in ((0, 0), (1, 1), (1, 2), (1, 44), (2, 1), (2, 2), (24, 180)):
            with self.subTest(height=height, width=width):
                state = {'loading': False, 'resized': False, 'painted': []}

                def first_loading(writer):
                    if not state['loading']:
                        state['loading'] = True
                        return nullcontext(SimpleNamespace(ready=False))
                    return original_frame(writer)

                def resize_once(window):
                    if state['loading'] and not state['resized']:
                        state['resized'] = True
                        return height, width
                    return original_size(window)

                def strict_draw(window, row, column, text, size, style=curses.A_NORMAL):
                    # Only the loading frame has the shrunken size. The next
                    # input returns to the real fixture dimensions.
                    if state['resized'] and not state['painted']:
                        self.assertGreaterEqual(row, 0)
                        self.assertLess(row, height)
                        self.assertGreaterEqual(column, 0)
                        self.assertLess(column, width)
                        self.assertLessEqual(column + size, width - 1)
                        state['painted'].append((row, column, size))
                    return original_draw(window, row, column, text, size, style)

                # Disable the tiny-frame draw check once input restores the
                # fixture. It still exercises the real write/read/quit loop.
                def restored_size(window):
                    if state['loading'] and not state['resized']:
                        return resize_once(window)
                    state['painted'].append('restored')
                    return original_size(window)

                with mock.patch.object(test_ui_writes.dashboard, 'open_cache', owned_cache), \
                     mock.patch.object(ui_writes.Writes, 'frame', first_loading), \
                     mock.patch.object(GridWindow, 'getmaxyx', restored_size), \
                     mock.patch.object(GridWindow, 'addnstr', strict_draw):
                    flags, _ = test_ui_writes.UIWriteTests().exercise()
                self.assertTrue(state['resized'])
                self.assertEqual(flags, [(0, 1, 0), (0, 0, 0)])


if __name__ == '__main__':
    unittest.main()
