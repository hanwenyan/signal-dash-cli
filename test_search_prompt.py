"""Search entry owns its input timeout and survives terminal resize failures."""
import curses
import fcntl
import signal
import struct
import termios
import os
import time
import unittest
from unittest import mock

import dashboard
from test_dashboard import TerminalHarness


class SearchPromptTests(unittest.TestCase):
    def window(self, *, height=24, width=96, value=b'needle'):
        window = mock.Mock()
        window.getmaxyx.return_value = height, width
        window.getstr.return_value = value
        return window

    def test_prompt_waits_for_enter_and_retains_normal_empty_search(self):
        for value, expected in ((b'  needle  ', 'needle'), (b'', '')):
            with self.subTest(value=value), mock.patch.object(curses, 'curs_set'), \
                 mock.patch.object(curses, 'echo'), mock.patch.object(curses, 'noecho'):
                window = self.window(value=value)
                self.assertEqual(dashboard.prompt_search(window), expected)
                window.timeout.assert_called_once_with(-1)
                window.getstr.assert_called_once_with(22, 10, 84)

    def test_too_small_window_cancels_without_drawing_or_clearing_search(self):
        for height, width in ((0, 0), (1, 180), (24, 1), (24, 12)):
            with self.subTest(height=height, width=width):
                window = self.window(height=height, width=width)
                self.assertIsNone(dashboard.prompt_search(window))
                window.addnstr.assert_not_called()
                window.getstr.assert_not_called()

    def test_resize_errors_cancel_and_restore_terminal_modes(self):
        for failure in ('addnstr', 'move', 'refresh', 'getstr'):
            with self.subTest(failure=failure), mock.patch.object(curses, 'curs_set') as cursor, \
                 mock.patch.object(curses, 'echo'), mock.patch.object(curses, 'noecho') as noecho:
                window = self.window()
                getattr(window, failure).side_effect = curses.error('owned resize')
                self.assertIsNone(dashboard.prompt_search(window))
                noecho.assert_called_once_with()
                self.assertEqual(cursor.call_args, mock.call(0))

    def test_partial_input_returned_by_resize_keeps_the_previous_search(self):
        with mock.patch.object(curses, 'curs_set'), mock.patch.object(curses, 'echo'), \
             mock.patch.object(curses, 'noecho'):
            window = self.window(value=b'nee')
            window.getmaxyx.side_effect = ((24, 96), (1, 10))
            self.assertIsNone(dashboard.prompt_search(window))

    def test_terminal_without_cursor_visibility_control_still_accepts_search(self):
        with mock.patch.object(curses, 'curs_set', side_effect=curses.error('unsupported')), \
             mock.patch.object(curses, 'echo'), mock.patch.object(curses, 'noecho'):
            self.assertEqual(dashboard.prompt_search(self.window()), 'needle')

    def test_cancelled_prompt_retains_the_query_in_the_real_controller(self):
        from test_source_navigation import TopicInputTests
        with mock.patch.object(dashboard, 'prompt_search', side_effect=['Newest', None]):
            result = TopicInputTests().exercise('//q')
        last = result['frames'][-1]
        heading = ''.join(character for character, _ in last['cells'][0])
        self.assertIn('/Newest', heading)

    @unittest.skipUnless(os.name == 'posix', 'requires owned curses PTY')
    def test_actual_curses_resize_cancels_partial_input(self):
        bootstrap = (
            'import curses,dashboard\n'
            'result=curses.wrapper(dashboard.prompt_search)\n'
            'print("OWN_SEARCH_RESULT="+repr(result),flush=True)\n'
        )
        with TerminalHarness(bootstrap=bootstrap) as terminal:
            terminal.read_until(b'Search /')
            terminal.write(b'nee')
            time.sleep(.05)
            fcntl.ioctl(terminal.master, termios.TIOCSWINSZ, struct.pack('HHHH', 1, 10, 100, 20))
            os.kill(terminal.process.pid, signal.SIGWINCH)
            terminal.read_until(b'OWN_SEARCH_RESULT=None')
            self.assertEqual(terminal.wait(), 0)

    @unittest.skipUnless(os.name == 'posix', 'requires owned curses PTY')
    def test_actual_curses_prompt_survives_the_background_polling_deadline(self):
        for timeout in (0, 20, 100):
            with self.subTest(timeout=timeout):
                bootstrap = (
                    'import curses,dashboard\n'
                    'def prompt(window):\n'
                    f'    window.timeout({timeout})\n'
                    '    return dashboard.prompt_search(window)\n'
                    'result=curses.wrapper(prompt)\n'
                    'print("OWN_SEARCH_RESULT="+repr(result),flush=True)\n'
                )
                with TerminalHarness(bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'Search /')
                    time.sleep(.20)
                    self.assertIsNone(terminal.process.poll(), 'polling timeout closed the search before input')
                    terminal.write(b'needle\n')
                    terminal.read_until(b"OWN_SEARCH_RESULT='needle'")
                    self.assertEqual(terminal.wait(), 0)
                    self.assertNotIn(b'Traceback', terminal.output)


if __name__ == '__main__':
    unittest.main()
