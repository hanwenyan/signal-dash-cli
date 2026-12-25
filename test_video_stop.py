"""Bound final pixel drain without truncating a Kitty APC or changing playback."""
from collections import deque
import hashlib
import os
from pathlib import Path
import pty
import random
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tty
import unittest
from unittest import mock

import dashboard
import terminal_video as video
from test_video_flow import END, START, frame
from test_video_images import ImageLedger, fixed_slots, upload


class FinalDrainTests(unittest.TestCase):
    def relay(self, raw, *, step=.001, short=1757, split_st=False):
        source = deque(raw[offset:offset + video.READ_BYTES]
                       for offset in range(0, len(raw), video.READ_BYTES))
        source.append(b'')
        output = bytearray()
        clock, split, eof = [0.0], [0], [None]

        def ready(readers, writers, errors, timeout):
            clock[0] += step
            return readers, writers, []

        def read(fd, size):
            self.assertEqual(fd, 7)
            data = source.popleft()
            if not data:
                eof[0] = clock[0]
            return data

        def write(fd, data):
            self.assertEqual(fd, 9)
            count = min(short, len(data))
            if split_st and eof[0] is not None and clock[0] > eof[0] + .1:
                if bytes(data).endswith(END) and len(data) > 2:
                    count = len(data) - 1
                    split[0] += 1
            output.extend(data[:count])
            return count

        slots = fixed_slots()
        pane = dashboard.MediaPane(73, 3, 180, 40, 640, 360, 106, 36)
        with mock.patch.object(video.os, 'isatty', return_value=False), \
             mock.patch.object(video.os, 'read', side_effect=read), \
             mock.patch.object(video.os, 'write', side_effect=write), \
             mock.patch.object(video.time, 'monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(video.select, 'select', side_effect=ready):
            video._relay(7, 9, 0, video.KittyPlacement(pane), slots)
        output.extend(slots.finish())
        return bytes(output), clock[0], split[0], eof[0]

    def noisy(self):
        return random.Random(11).randbytes(640 * 360 * 3)

    def ledger(self, output):
        ledger = ImageLedger()
        # An unrelated image must survive this playback's cleanup.
        ledger.feed(upload(9, 8, 4, extra=b',i=71').payload)
        ledger.feed(output)
        self.assertIsNone(ledger.loading)
        self.assertFalse(ledger.pending)
        self.assertEqual(set(ledger.images), {71})
        self.assertEqual(len(ledger.placements), 1)
        outside = re.sub(rb'\x1b_G[^;]*;.*?\x1b\\', b'', output, flags=re.DOTALL)
        self.assertIsNone(re.search(rb'[A-Za-z0-9+/=]{200}', outside), 'pixels escaped into text')
        return ledger

    def test_fast_eof_keeps_complete_pixels_placement_and_two_slot_cleanup(self):
        rgb = self.noisy()
        output, _, _, _ = self.relay(frame(raw=rgb, width=640, height=360),
                                      step=.000001, short=video.READ_BYTES)
        ledger = self.ledger(output)
        self.assertEqual(ledger.completed[-1], hashlib.sha256(rgb).hexdigest())
        self.assertEqual(ledger.aborted, 0)
        self.assertEqual(len(ledger.completed), 2)
        self.assertIn(b',c=106', output)
        self.assertNotIn(b',r=', output)

    def test_slow_eof_aborts_only_at_a_complete_packet_and_frees_owned_images(self):
        output, clock, _, eof = self.relay(frame(raw=self.noisy(), width=640, height=360))
        ledger = self.ledger(output)
        self.assertEqual(ledger.aborted, 1)
        self.assertEqual(len(ledger.completed), 1, 'partial pixels were certified as complete')
        self.assertLess(clock - eof, .12)

    def test_split_st_finishes_its_backslash_before_cancelling_the_upload(self):
        output, clock, splits, eof = self.relay(frame(raw=self.noisy(), width=640, height=360),
                                               split_st=True)
        ledger = self.ledger(output)
        self.assertEqual(splits, 1)
        self.assertEqual(ledger.aborted, 1)
        self.assertLess(clock - eof, .12)

    def test_continually_progressing_but_unusable_sink_has_a_final_deadline(self):
        # Positive writes reset the ordinary inactivity timer. They must not
        # keep EOF draining forever when one packet itself is too slow.
        with self.assertRaisesRegex(video.VideoOutputStalled, 'last video packet'):
            self.relay(frame(width=32, height=18), step=.02, short=1)

    def test_final_drain_deadline_does_not_limit_ongoing_playback(self):
        frames = b''.join(frame(index, width=160, height=90) for index in range(1, 12))
        output, clock, _, eof = self.relay(frames, step=.02, short=video.READ_BYTES)
        ledger = self.ledger(output)
        self.assertGreater(clock, .1)
        self.assertGreater(eof, .1)
        self.assertGreaterEqual(len(ledger.completed), 2)
        self.assertEqual(ledger.aborted, 0)


@unittest.skipUnless(os.name == 'posix' and shutil.which('mpv') and shutil.which('ffmpeg'),
                     'requires mpv, ffmpeg and owned POSIX pipes/PTYs')
class OwnedStopTests(unittest.TestCase):
    def exercise(self, real):
        with tempfile.TemporaryDirectory(prefix='signal-dash-stop-', dir='/tmp') as directory:
            root = Path(directory)
            pane = dashboard.MediaPane(73, 3, 180, 40, 640, 360, 106, 36)
            if real:
                clip = root / 'generated.mkv'
                subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                                '-i', 'testsrc2=size=640x360:rate=30', '-vf', 'noise=alls=100:allf=t+u',
                                '-t', '0.4', '-c:v', 'ffv1', '-an', str(clip)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=20)
                original = dashboard.video_command(str(clip), 'kitty', pane)
                command = original[:1] + ['--ao=null', '--loop-file=inf',
                                          '--config-dir=' + directory] + original[1:]
            else:
                stream = root / 'generated.bin'
                stream.write_bytes(frame(raw=random.Random(12).randbytes(640 * 360 * 3), width=640, height=360))
                code = ('import os,select,sys,tty\ntty.setraw(0)\n'
                        'with open(sys.argv[1],"rb") as source: payload=source.read()\n'
                        'while payload:\n'
                        '    count=os.write(1,payload); payload=payload[count:]\n'
                        'assert select.select([0],[],[],8)[0]\n'
                        'assert os.read(0,1)==b"q"\n')
                command = [sys.executable, '-c', code, str(stream)]
            input_master, input_slave = pty.openpty()
            sink_read, sink_write = os.pipe()
            tty.setraw(input_slave)
            os.set_blocking(sink_read, False)
            stopped = threading.Event()
            state, errors, children = {'quit': None}, [], []
            ledger = ImageLedger()
            spawn_original = video.subprocess.Popen

            def spawn(*args, **kwargs):
                child = spawn_original(*args, **kwargs)
                children.append(child)
                return child

            def consume():
                try:
                    prefix = b''
                    until = time.monotonic() + 8
                    while not stopped.is_set():
                        if time.monotonic() >= until:
                            raise AssertionError('owned sink did not finish')
                        if not select.select([sink_read], [], [], .02)[0]:
                            continue
                        slow = state['quit'] is None or time.monotonic() - state['quit'] < 3
                        data = os.read(sink_read, 2048 if slow else 65536)
                        if not data:
                            return
                        ledger.feed(data)
                        observed = prefix + data
                        prefix = observed[-8:]
                        if state['quit'] is None and START + b'a=T' in observed:
                            state['quit'] = time.monotonic()
                            os.write(input_master, b'q')
                        if slow:
                            time.sleep(.02)
                except BaseException as error:
                    errors.append(error)

            reader = threading.Thread(target=consume, name='owned-video-stop-sink')
            reader.start()
            try:
                with mock.patch.object(video.subprocess, 'Popen', side_effect=spawn):
                    result = video.run_video(command, pane, output_fd=sink_write, input_fd=input_slave)
                returned = time.monotonic()
                self.assertTrue(os.get_blocking(sink_write), 'sink mode was not restored')
            finally:
                os.close(sink_write)
                reader.join(timeout=2)
                stopped.set()
                reader.join(timeout=1)
                for descriptor in (sink_read, input_master, input_slave):
                    os.close(descriptor)
                for child in children:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=1)
            self.assertFalse(reader.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(result.returncode, 0)
            self.assertIsNotNone(state['quit'])
            self.assertLess(returned - state['quit'], 1.2, 'q waited for stale pixel uploads')
            self.assertTrue(children and all(child.poll() is not None for child in children))
            self.assertEqual(ledger.aborted, 1)
            self.assertEqual(ledger.images, {})
            self.assertEqual(ledger.placements, {})
            self.assertIsNone(ledger.loading)
            self.assertFalse(ledger.pending)

    def test_owned_writer_quit_does_not_wait_for_a_slow_frame(self):
        self.exercise(False)

    def test_real_mpv_quit_does_not_wait_for_a_slow_frame(self):
        self.exercise(True)


if __name__ == '__main__':
    unittest.main()
