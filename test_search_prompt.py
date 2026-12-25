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
    def window(self, keys='needle\n', *, height=24, width=96):
        window = mock.Mock()
        window.getmaxyx.return_value = height, width
        window.get_wch.side_effect = [curses.error('no input') if key is None else key for key in keys]
        return window

    def ask(self, keys, **options):
        with mock.patch.object(curses, 'curs_set'):
            return dashboard.prompt_search(self.window(keys, **options))

    def test_prompt_waits_for_enter_and_retains_normal_empty_search(self):
        for keys, expected in (('  needle  \n', 'needle'), ('\n', ''), ('\r', ''), ('模型 é\n', '模型 é')):
            with self.subTest(keys=keys), mock.patch.object(curses, 'curs_set'):
                window = self.window(keys)
                self.assertEqual(dashboard.prompt_search(window), expected)
                window.timeout.assert_called_once_with(-1)

    def test_escape_cancels_but_mouse_and_arrow_sequences_do_not(self):
        self.assertIsNone(self.ask(['a', '\x1b', None]))
        mouse = [*'ne', '\x1b', *'[<65;10;5M', None, *'edle', '\n']
        self.assertEqual(self.ask(mouse), 'needle')
        self.assertEqual(self.ask(['a', curses.KEY_LEFT, 'b', '\n']), 'ab')

    def test_editing_keys_and_a_full_line_stay_inside_the_prompt(self):
        self.assertEqual(self.ask(['a', 'b', '\x7f', curses.KEY_BACKSPACE, '\b', 'c', '\n']), 'c')
        self.assertEqual(self.ask([*'wrong', '\x15', *'right', '\n']), 'right')
        self.assertEqual(self.ask(['型'] * 9 + ['\n'], width=22), '型' * 5)

    def test_too_small_window_cancels_without_drawing_or_clearing_search(self):
        for height, width in ((0, 0), (1, 180), (24, 1), (24, 12)):
            with self.subTest(height=height, width=width):
                window = self.window(height=height, width=width)
                self.assertIsNone(dashboard.prompt_search(window))
                window.addnstr.assert_not_called()
                window.get_wch.assert_not_called()

    def test_resize_errors_cancel_and_hide_the_cursor_again(self):
        for failure in ('addnstr', 'move', 'refresh', 'get_wch'):
            with self.subTest(failure=failure), mock.patch.object(curses, 'curs_set') as cursor:
                window = self.window()
                getattr(window, failure).side_effect = curses.error('owned resize')
                self.assertIsNone(dashboard.prompt_search(window))
                self.assertEqual(cursor.call_args, mock.call(0))

    def test_partial_input_at_a_resize_keeps_the_previous_search(self):
        self.assertIsNone(self.ask(['n', curses.KEY_RESIZE]))
        with mock.patch.object(curses, 'curs_set'):
            window = self.window('nee')
            window.getmaxyx.side_effect = ((24, 96), (1, 10))
            self.assertIsNone(dashboard.prompt_search(window))

    def test_terminal_without_cursor_visibility_control_still_accepts_search(self):
        with mock.patch.object(curses, 'curs_set', side_effect=curses.error('unsupported')):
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
