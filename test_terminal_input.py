"""Incremental input contracts and real, disposable curses PTY regressions."""

from collections import deque
import contextlib
import curses
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest

import dashboard
import terminal_input
from test_dashboard import TerminalHarness
from benchmarks import input_packets


class Clock:
    value = 0.0

    def __call__(self):
        return self.value


class Window:
    def __init__(self, value=b"", clock=None):
        self.keys = deque(value)
        self.clock = clock
        self.delay = 0
        self.delays = []
        self.reads = 0

    def timeout(self, value):
        self.delay = value
        self.delays.append(value)

    def getch(self):
        self.reads += 1
        if self.keys:
            return self.keys.popleft()
        if self.clock and self.delay > 0:
            self.clock.value += self.delay / 1000
        return -1


class IncrementalInputTests(unittest.TestCase):
    def test_complete_mouse_packets_keep_existing_click_shift_release_and_wheel_semantics(self):
        for sequence, expected in (
            (b"\x1b[<65;10;5M", dashboard.MouseEvent(9, 4, 3)),
            (b"\x1b[<64;10;5M", dashboard.MouseEvent(9, 4, -3)),
            (b"\x1b[<0;10;5M", dashboard.MouseEvent(9, 4, 0, True)),
            (b"\x1b[<4;10;5M", dashboard.MouseEvent(9, 4, 0, True, True)),
            (b"\x1b[<0;10;5m", dashboard.MouseEvent(9, 4)),
        ):
            with self.subTest(sequence=sequence):
                window = Window(sequence + b"s")
                reader = dashboard.InputReader(window)
                self.assertEqual(reader.read(0), expected)
                self.assertEqual(reader.read(0), ord("s"))
                self.assertEqual(reader.read(0), -1)

    def test_every_mouse_split_point_survives_a_gap_longer_than_the_old_byte_timeout(self):
        sequence = b"\x1b[<65;150;25M"
        for index in range(1, len(sequence)):
            with self.subTest(index=index):
                clock = Clock()
                window = Window(sequence[:index], clock)
                reader = dashboard.InputReader(window, clock=clock)
                self.assertEqual(reader.read(0), -1)
                clock.value += .020
                window.keys.extend(sequence[index:] + b"q")
                self.assertEqual(reader.read(0), dashboard.MouseEvent(149, 24, 3))
                self.assertEqual(reader.read(0), ord("q"))

    def test_every_arrow_and_backtab_split_point_preserves_the_following_key(self):
        for prefix in (b"\x1b[", b"\x1bO"):
            for final, expected in terminal_input.ARROWS.items():
                sequence = prefix + final.encode()
                for index in range(1, len(sequence)):
                    with self.subTest(sequence=sequence, index=index):
                        clock = Clock()
                        window = Window(sequence[:index], clock)
                        reader = dashboard.InputReader(window, clock=clock)
                        self.assertEqual(reader.read(0), -1)
                        clock.value += .020
                        window.keys.extend(sequence[index:] + b"j")
                        self.assertEqual(reader.read(0), expected)
                        self.assertEqual(reader.read(0), ord("j"))

    def test_bare_escape_waits_once_and_does_not_read_a_second_empty_byte(self):
        clock = Clock()
        window = Window(b"\x1b", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(reader.read(1000), -1)
        self.assertEqual(clock.value, 0)
        self.assertEqual(reader.read(1000), 27)
        self.assertAlmostEqual(clock.value, terminal_input.ESCAPE_SECONDS)
        self.assertEqual(window.delays[-1], 1000)

    def test_nonblocking_partial_reads_never_add_a_positive_timeout(self):
        for sequence in (b"\x1b", b"\x1b[", b"\x1b[<65;10;"):
            with self.subTest(sequence=sequence):
                window = Window(sequence)
                reader = dashboard.InputReader(window)
                self.assertEqual(reader.read(0), -1)
                self.assertTrue(all(delay == 0 for delay in window.delays))
                self.assertEqual(reader.sequence, sequence.decode())

    def test_only_the_first_read_can_wait_even_for_a_complete_packet(self):
        sequence = b"\x1b[<65;10;5M"
        window = Window(sequence)
        self.assertEqual(dashboard.InputReader(window).read(250), dashboard.MouseEvent(9, 4, 3))
        self.assertEqual(window.delays, [250] + [0] * (len(sequence) - 1) + [250])

    def test_expired_mouse_suffix_cannot_run_mark_read_but_the_next_quit_survives(self):
        clock = Clock()
        window = Window(b"\x1b[<0;10;", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(reader.read(0), -1)
        clock.value += .120
        self.assertEqual(reader.read(0), -1)
        window.keys.extend(b"5mq")
        self.assertEqual(reader.read(0), ord("q"))
        self.assertEqual(reader.sequence, "")
        self.assertEqual(reader.discard, "")

    def test_expired_packet_is_not_an_escape_quit_and_unknown_csi_tails_are_consumed(self):
        for prefix, suffix in ((b"\x1b[1;", b"5A"), (b"\x1bO", b"A")):
            with self.subTest(prefix=prefix):
                clock = Clock()
                window = Window(prefix, clock)
                reader = dashboard.InputReader(window, clock=clock)
                self.assertEqual(reader.read(0), -1)
                clock.value += .120
                self.assertEqual(reader.read(0), -1)
                window.keys.extend(suffix + b"q")
                self.assertEqual(reader.read(0), ord("q"))

    def test_mouse_timeout_does_not_swallow_an_unrelated_quit_without_a_terminator(self):
        clock = Clock()
        window = Window(b"\x1b[<65;", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(reader.read(0), -1)
        clock.value += .120
        window.keys.append(ord("q"))
        self.assertEqual(reader.read(0), ord("q"))

    def test_packet_deadline_is_absolute_not_extended_by_each_byte(self):
        clock = Clock()
        window = Window(b"\x1b[<65;", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(reader.read(0), -1)
        for fragment in (b"10", b";"):
            clock.value += .040
            window.keys.extend(fragment)
            self.assertEqual(reader.read(0), -1)
            self.assertEqual(reader.deadline, terminal_input.SEQUENCE_SECONDS)
        clock.value += .040
        self.assertEqual(reader.read(0), -1)
        window.keys.extend(b"5Mq")
        self.assertEqual(reader.read(0), ord("q"))

    def test_overlong_packet_has_bounded_state_and_work_and_never_leaks_a_release_shortcut(self):
        window = Window(b"\x1b[<0;" + b"9" * 2000 + b";5mq")
        reader = dashboard.InputReader(window)
        outputs = []
        while window.keys:
            previous = window.reads
            outputs.append(reader.read(0))
            self.assertLessEqual(window.reads - previous, terminal_input.MAX_READ_BYTES)
            self.assertLessEqual(len(reader.sequence), terminal_input.MAX_SEQUENCE_BYTES)
        self.assertEqual([value for value in outputs if value != -1], [ord("q")])
        self.assertFalse(reader.sequence or reader.discard)

    def test_resize_is_returned_without_discarding_a_partial_packet(self):
        window = Window(b"\x1b[<65;")
        reader = dashboard.InputReader(window)
        self.assertEqual(reader.read(0), -1)
        window.keys.append(curses.KEY_RESIZE)
        self.assertEqual(reader.read(0), curses.KEY_RESIZE)
        window.keys.extend(b"10;5M")
        self.assertEqual(reader.read(0), dashboard.MouseEvent(9, 4, 3))

    def test_queued_arrow_or_mouse_after_a_busy_ui_turn_is_not_an_escape_quit(self):
        for sequence, expected in ((b"\x1b[A", curses.KEY_UP),
                                   (b"\x1b[<65;10;5M", dashboard.MouseEvent(9, 4, 3))):
            for index in range(1, len(sequence)):
                with self.subTest(sequence=sequence, index=index):
                    clock = Clock()
                    window = Window(sequence[:index], clock)
                    reader = dashboard.InputReader(window, clock=clock)
                    self.assertEqual(reader.read(0), -1)
                    clock.value += .250
                    window.keys.extend(sequence[index:] + b"s")
                    self.assertEqual(reader.read(0), expected)
                    self.assertEqual(reader.read(0), ord("s"))

    def test_late_plain_key_after_bare_escape_is_deferred_not_eaten_as_an_alt_chord(self):
        clock = Clock()
        window = Window(b"\x1b", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(reader.read(0), -1)
        clock.value += .120
        window.keys.extend(b"qs")
        self.assertEqual(reader.read(0), 27)
        self.assertEqual(reader.read(0), ord("q"))
        self.assertEqual(reader.read(0), ord("s"))

    def test_timeout_is_restored_when_the_window_read_fails(self):
        class BrokenWindow(Window):
            def getch(self):
                raise RuntimeError('controlled window read failure')
        window = BrokenWindow()
        reader = dashboard.InputReader(window)
        with self.assertRaisesRegex(RuntimeError, 'controlled'):
            reader.read(250)
        self.assertEqual(window.delays[-1], 250)
        reader.clear()
        self.assertIsNone(reader.queued_key)

    def test_unknown_packet_and_unsupported_alt_key_do_not_eat_the_next_plain_key(self):
        for sequence in (b"\x1b[1;5A", b"\x1b[999~", b"\x1bhs"):
            with self.subTest(sequence=sequence):
                suffix = b"" if sequence.endswith(b"s") else b"s"
                self.assertEqual(dashboard.InputReader(Window(sequence + suffix)).read(0), ord("s"))

    def test_new_escape_recovers_from_an_incomplete_mouse_packet(self):
        reader = dashboard.InputReader(Window(b"\x1b[<65;\x1b[Aq"))
        self.assertEqual(reader.read(0), curses.KEY_UP)
        self.assertEqual(reader.read(0), ord("q"))

    def test_malformed_mouse_fields_do_not_leak_release_save_or_author_shortcuts(self):
        for sequence in (b"\x1b[<0;-1;5m", b"\x1b[<0;save;5m", b"\x1b[<0;10;0m"):
            with self.subTest(sequence=sequence):
                reader = dashboard.InputReader(Window(sequence + b"s"))
                self.assertEqual(reader.read(0), ord("s"))
                self.assertEqual(reader.read(0), -1)

    def test_quit_or_new_escape_cancels_a_malformed_unterminated_mouse_report(self):
        for suffix, expected in ((b"q", ord("q")), (b"\x1b[A", curses.KEY_UP)):
            with self.subTest(suffix=suffix):
                reader = dashboard.InputReader(Window(b"\x1b[<0;-1;" + suffix))
                self.assertEqual(reader.read(0), expected)

    def test_clear_releases_partial_state_without_retaining_packet_history(self):
        reader = dashboard.InputReader(Window(b"\x1b[<65;"))
        self.assertEqual(reader.read(0), -1)
        reader.clear()
        self.assertEqual((reader.sequence, reader.discard, reader.deadline), ("", "", 0))

    def test_wheel_coalescing_retains_a_partial_next_event_without_waiting(self):
        clock = Clock()
        window = Window(b"\x1b[<65;10;", clock)
        reader = dashboard.InputReader(window, clock=clock)
        self.assertEqual(dashboard.coalesce_sgr_wheel(reader, dashboard.MouseEvent(9, 4, 3)), (3, None))
        self.assertTrue(all(delay in (0, -1) for delay in window.delays))
        self.assertEqual(clock.value, 0)
        clock.value += .020
        window.keys.extend(b"5Ms")
        self.assertEqual(reader.read(0), dashboard.MouseEvent(9, 4, 3))
        self.assertEqual(reader.read(0), ord("s"))

    def test_wheel_cap_opposite_direction_pane_boundary_and_click_are_preserved(self):
        initial = dashboard.MouseEvent(40, 4, 3)
        for sequence, expected, remaining in (
            (b"\x1b[<64;45;5M", (3, dashboard.MouseEvent(44, 4, -3)), 0),
            (b"\x1b[<65;150;5M", (3, dashboard.MouseEvent(149, 4, 3)), 0),
            (b"\x1b[<0;45;5M", (3, dashboard.MouseEvent(44, 4, 0, True)), 0),
            (b"\x1b[<65;45;5M" * 8, (18, None), 3),
        ):
            with self.subTest(sequence=sequence):
                reader = dashboard.InputReader(Window(sequence + b"q"))
                self.assertEqual(dashboard.coalesce_sgr_wheel(reader, initial, width=180), expected)
                self.assertEqual([reader.read(0) for _ in range(remaining)],
                                 [dashboard.MouseEvent(44, 4, 3)] * remaining)
                self.assertEqual(reader.read(0), ord("q"))


class TerminalInputPTYTests(unittest.TestCase):
    def test_split_wheel_reaches_the_real_diagnostic_as_one_event(self):
        with TerminalHarness('--diagnose-input') as terminal:
            terminal.read_until(b'Waiting for input')
            terminal.output.clear()
            terminal.write(b'\x1b[<65;')
            time.sleep(.020)
            terminal.write(b'10;5M')
            terminal.read_until(b'wheel=3')
            self.assertNotIn(b'Last event: 77', terminal.output)
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)

    def test_partial_event_during_coalescing_moves_the_list_and_keeps_the_next_key(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-input-') as directory:
            root = Path(directory)
            fixture, cache = root / 'items.json', root / 'cache.sqlite3'
            published = datetime.now(timezone.utc).isoformat()
            fixture.write_text(json.dumps([{'title': f'Post {index}', 'body': f'INPUT_OWN_BODY_{index:03}_END',
                'published': published} for index in range(80)]))
            bootstrap = (
                'import dashboard\n'
                'original = dashboard.draw\n'
                'def draw(*args, **kwargs):\n'
                '    if kwargs.get("items_top") == 3: print("FIRST_WHEEL_AT_"+str(args[4]), flush=True)\n'
                '    return original(*args, **kwargs)\n'
                'dashboard.draw = draw\ndashboard.main()\n'
            )
            with TerminalHarness('--json', str(fixture), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'INPUT_OWN_BODY_000_END')
                terminal.select_source('json')
                terminal.write(b'\t')
                terminal.write(b'\x1b[<65;45;10M\x1b[<65;45;')
                terminal.read_until(b'FIRST_WHEEL_AT_0')
                terminal.write(b'10Mj')
                terminal.read_until(b'INPUT_OWN_BODY_001_END')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)

    def test_late_mouse_release_does_not_mark_the_selected_post_read(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-input-release-') as directory:
            root = Path(directory)
            fixture, cache = root / 'items.json', root / 'cache.sqlite3'
            fixture.write_text(json.dumps([{'title': 'Post', 'body': 'INPUT_UNREAD_BODY_END'}]))
            with TerminalHarness('--json', str(fixture), '--cache', str(cache)) as terminal:
                terminal.read_until(b'INPUT_UNREAD_BODY_END')
                terminal.write(b'\x1b[<0;10;')
                time.sleep(.120)
                terminal.write(b'5mq')
                self.assertEqual(terminal.wait(), 0)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT read FROM items').fetchall(), [(0,)])


class InputProbeTests(unittest.TestCase):
    def test_simulated_probe_exercises_partial_input_and_bare_escape_without_sleeping(self):
        result = input_packets.packets(dashboard)
        self.assertEqual(result['split_wheel_and_next_key'], 'passed')
        self.assertEqual(result['decoded_fixture_events'], [[9, 4, 3, False, False], ord('q')])
        self.assertEqual(result['simulated_escape_wait_ms'], 40)

    def test_work_probe_requires_every_complete_packet_to_decode(self):
        result = input_packets.work(dashboard, 50)
        self.assertEqual(result['samples'], 50)
        self.assertTrue(result['complete_packet_parity'])


if __name__ == '__main__':
    unittest.main()
