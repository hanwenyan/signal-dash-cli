"""Owned streams and children only; not native terminal paint or audio proof."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import terminal_video as video

START = b'\x1b_G'
END = b'\x1b\\'


def packet(width=640, height=360, extra=b''):
    return START + f'a=T,f=24,s={width},v={height},C=1,q=2,m=1'.encode() + extra + b';QUJD' + END


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.pane = dashboard.MediaPane(73, 3, 180, 40, 2120, 1440, 106, 36)

    def test_every_possible_split_preserves_payload_cursor_and_continuations(self):
        raw = b'\x1b[4;74H' + packet() + START + b'm=0;REVG' + END + b'\x1b[?1000l'
        expected = raw.removesuffix(b'\x1b[?1000l').replace(b',m=1;', b',m=1,c=106;')
        for split in range(len(raw) + 1):
            with self.subTest(split=split):
                adapter = video.KittyPlacement(self.pane)
                actual = adapter.feed(raw[:split]) + adapter.feed(raw[split:]) + adapter.finish()
                self.assertEqual(actual, expected)

    def test_bytewise_stream_is_identical_and_retained_state_is_bounded(self):
        adapter = video.KittyPlacement(self.pane)
        raw = b'\x1b[?25l' + packet(437, 360) + START + b'm=0;' + b'A' * 4096 + END
        output = []
        for value in raw:
            output.append(adapter.feed(bytes([value])))
            self.assertLessEqual(len(adapter.pending), video.MAX_HEADER_BYTES)
        self.assertEqual(b''.join(output) + adapter.finish(), raw.replace(b',m=1;', b',m=1,r=36;'))

    def test_width_height_and_square_frames_fit_with_exactly_one_constraint(self):
        for width, height, constraint in ((640, 360, b'c=106'), (360, 360, b'r=36'), (200, 360, b'r=36')):
            with self.subTest(width=width, height=height):
                adapter = video.KittyPlacement(self.pane)
                actual = adapter.feed(packet(width, height, b',c=1,r=2')) + adapter.finish()
                self.assertIn(b',' + constraint + b';', actual)
                self.assertEqual(actual.count(b',c=') + actual.count(b',r='), 1)

    def test_no_full_frame_or_history_is_retained(self):
        adapter = video.KittyPlacement(self.pane)
        for _ in range(200):
            self.assertTrue(adapter.feed(packet()))
            for _ in range(8):
                self.assertEqual(adapter.feed(b'A' * video.READ_BYTES), b'A' * video.READ_BYTES)
                self.assertEqual(adapter.pending, b'')
            self.assertEqual(adapter.feed(END[:1]), b'')
            self.assertEqual(adapter.feed(END[1:] + b'x'), END + b'x')
        self.assertEqual(adapter.finish(), b'')

    def test_mouse_toggle_inside_rgb_chunk_is_removed_at_every_split(self):
        first = packet()
        raw = (b'\x1b[?1003h' + first.replace(b'QUJD', b'QU\x1b[?1003lJD')
               + START + b'm=0;REVG' + END)
        for split in range(len(raw) + 1):
            adapter = video.KittyPlacement(self.pane)
            frames = video.KittyFrames()
            frames.feed(adapter.feed(raw[:split]))
            frames.feed(adapter.feed(raw[split:]) + adapter.finish())
            self.assertEqual(frames.take().payload, first.replace(b'm=1;', b'm=1,c=106;')
                             + START + b'm=0;REVG' + END)
            self.assertEqual(frames.finish(), b'')

    def test_invalid_or_oversized_frames_are_not_forwarded(self):
        invalid = [packet(0, 360), packet(641, 360), packet(640, 361), packet(-1, 1),
                   packet(extra=b',t=s'), packet().replace(b'f=24', b'f=100'),
                   START + b'a=T,f=24,s=no,v=10;', START + b'a=T,f=24;',
                   START + b'a=T,f=24,s=2,v=2,broken;']
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(video.VideoOutputError):
                    video.KittyPlacement(self.pane).feed(raw)

    def test_unterminated_or_huge_headers_fail_without_unbounded_retention(self):
        for raw in (START + b'a=T,' + b'x' * 300, START + b'a=T,' + b'x' * 300 + b';'):
            with self.assertRaises(video.VideoOutputError):
                video.KittyPlacement(self.pane).feed(raw)
        adapter = video.KittyPlacement(self.pane)
        self.assertEqual(adapter.feed(START + b'a=T,f=24'), b'')
        with self.assertRaises(video.VideoOutputError):
            adapter.finish()

    def test_other_player_control_sequences_are_unchanged(self):
        raw = START + b'a=d;' + END + b'\x1b[?25h\x1b[180;0f'
        adapter = video.KittyPlacement(self.pane)
        self.assertEqual(adapter.feed(raw) + adapter.finish(), raw)

    def test_short_writes_are_completed_without_duplication(self):
        output = bytearray()
        def short_write(fd, data):
            self.assertEqual(fd, 9)
            output.extend(data[:3])
            return min(3, len(data))
        with mock.patch.object(video.os, 'write', side_effect=short_write):
            video._write_all(9, b'complete payload')
        self.assertEqual(output, b'complete payload')
        with mock.patch.object(video.os, 'write', return_value=0):
            with self.assertRaises(OSError):
                video._write_all(9, b'closed')


class PlayerOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.pane = dashboard.MediaPane(73, 3, 180, 40, 2120, 1440, 106, 36)

    def run_owned(self, code, output_fd, failure=None):
        original = subprocess.Popen
        children = []
        def spawn(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child
        started = time.monotonic()
        with mock.patch.object(video.subprocess, 'Popen', side_effect=spawn):
            if failure:
                with self.assertRaises(failure):
                    video.run_video([sys.executable, '-c', code], self.pane, output_fd=output_fd)
                result = None
            else:
                result = video.run_video([sys.executable, '-c', code], self.pane, output_fd=output_fd)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll(), 'owned child is still alive')
        self.assertIsNone(children[0].stdout, 'PTY is owned by the adapter, not a buffered pipe')
        self.assertLess(time.monotonic() - started, 3)
        return result if result is not None else children[0].returncode

    def test_owned_player_output_and_nonzero_exit_are_preserved(self):
        raw = packet() + START + b'm=0;REVG' + END
        with tempfile.TemporaryFile() as output, \
             mock.patch.object(video.os, 'urandom', return_value=b'\0' * 4):
            result = self.run_owned(f'import os; os.write(1,{raw!r}); raise SystemExit(2)', output.fileno())
            self.assertEqual(result.returncode, 2)
            output.seek(0)
            expected = raw.replace(b',q=2', b'').replace(
                b',m=1;', b',m=1,c=106,i=2147483648,p=1,q=2;')
            delete0 = START + b'a=d,d=I,i=2147483648,q=2;' + END
            delete1 = START + b'a=d,d=I,i=2147483649,q=2;' + END
            self.assertEqual(output.read(), expected + delete1 + END + delete0 + delete1)

    def test_sink_failure_reaps_a_still_running_child(self):
        self.run_owned("import os,time; os.write(1,b'data'); time.sleep(20)", -1, OSError)

    def test_invalid_header_reaps_child_and_closes_partial_terminal_packet(self):
        with tempfile.TemporaryFile() as output:
            self.run_owned(f'import os,time; os.write(1,{packet(900, 900)!r}); time.sleep(20)',
                           output.fileno(), video.VideoOutputError)
            output.seek(0)
            self.assertEqual(output.read(), END)

    def test_keyboard_interrupt_reaps_child(self):
        with tempfile.TemporaryFile() as output, \
             mock.patch.object(video.KittyPlacement, 'feed', side_effect=KeyboardInterrupt):
            self.run_owned("import os,time; os.write(1,b'data'); time.sleep(20)", output.fileno(), KeyboardInterrupt)

    def test_uncooperative_player_is_killed_and_reaped(self):
        with tempfile.TemporaryFile() as output:
            code = ('import os,signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
                    f'os.write(1,{packet(900, 900)!r}); time.sleep(20)')
            self.assertEqual(self.run_owned(code, output.fileno(), video.VideoOutputError), -9)

    def test_spawn_failure_closes_both_owned_pty_descriptors(self):
        original = video.pty.openpty
        descriptors = []
        def openpty():
            pair = original()
            descriptors.extend(pair)
            return pair
        with tempfile.TemporaryFile() as output, \
             mock.patch.object(video.pty, 'openpty', side_effect=openpty), \
             mock.patch.object(video.subprocess, 'Popen', side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                video.run_video(['missing-player'], self.pane, output_fd=output.fileno())
        self.assertEqual(len(descriptors), 2)
        for fd in descriptors:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_tct_uses_the_existing_direct_handoff(self):
        expected = subprocess.CompletedProcess(['mpv', '--vo=tct'], 0)
        with mock.patch.object(video.subprocess, 'run', return_value=expected) as run:
            self.assertIs(video.run_video(expected.args), expected)
        run.assert_called_once_with(expected.args, check=False, stderr=subprocess.DEVNULL)


if __name__ == '__main__':
    unittest.main()
