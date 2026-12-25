"""Wheel batching must bound each redraw without discarding user movement."""
import unittest
from types import SimpleNamespace
from unittest import mock

import dashboard
from benchmarks import wheel_scroll
from test_terminal_input import Window


class WheelBurstTests(unittest.TestCase):
    def test_both_directions_preserve_total_motion_at_and_beyond_the_redraw_cap(self):
        for button, direction in ((65, 1), (64, -1)):
            for count in (1, 2, 6, 7, 9, 18, 600):
                with self.subTest(button=button, count=count):
                    reader = dashboard.InputReader(Window(f'\x1b[<{button};45;5M'.encode()*count + b'q'))
                    delivered, pending = [], None
                    for _ in range(count + 1):
                        key = reader.read(0) if pending is None else pending
                        pending = None
                        if key == ord('q'):
                            break
                        self.assertIsInstance(key, dashboard.MouseEvent)
                        delta, pending = dashboard.coalesce_sgr_wheel(reader, key, width=180)
                        self.assertLessEqual(abs(delta), 18)
                        self.assertEqual(delta > 0, direction > 0)
                        delivered.append(delta)
                    else:
                        self.fail('bounded burst did not preserve its following quit')
                    self.assertEqual(sum(delivered), 3*count*direction)

    def test_owned_terminal_burst_moves_the_full_distance_while_refreshes_are_stalled_or_committing(self):
        for events, completing in ((9, False), (9, True), (90, True)):
            with self.subTest(events=events, completing=completing):
                result = wheel_scroll.scroll_probe(events=events, completing=completing)
                self.assertTrue(result['motion_preserved'], result)
                self.assertEqual(result['selected'], 0)
                self.assertEqual(result['read_count'], 0)
                self.assertEqual(result['pending_sources'], 3)
                self.assertEqual(result['live_workers_after_close'], 0)

    def test_owned_burst_sender_has_a_deadline_and_restores_the_fd_mode(self):
        terminal = SimpleNamespace(master=11, output=bytearray())
        with mock.patch.object(wheel_scroll.os, 'get_blocking', return_value=True), \
                mock.patch.object(wheel_scroll.os, 'set_blocking') as mode, \
                mock.patch.object(wheel_scroll.time, 'monotonic', side_effect=(0, 1)), \
                self.assertRaises(TimeoutError):
            wheel_scroll.send_burst(terminal, b'not sent', timeout=.1)
        self.assertEqual(mode.call_args_list, [mock.call(11, False), mock.call(11, True)])


if __name__ == '__main__':
    unittest.main()
