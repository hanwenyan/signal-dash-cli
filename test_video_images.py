"""Protocol accounting and owned-player output, not native Ghostty RSS/FPS.

ImageLedger models only RGB uploads, placement keys and deletion, without a
quota or GPU. Its transitions are checked against Kitty's published rules and
Ghostty v1.3.1 graphics_exec.zig:loadAndAddImage and graphics_storage.zig:
addImage/addPlacement/deleteById. It is not an execution of Ghostty's source.
"""
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

import dashboard
import terminal_video as video
from test_video_flow import frame

START, END = b'\x1b_G', b'\x1b\\'


class ImageLedger:
    def __init__(self):
        self.pending = b''
        self.loading = None
        self.images = {}
        self.placements = {}
        self.next_id = 1
        self.next_placement = 1
        self.completed = []
        self.headers = []
        self.deleted = []
        self.peak_images = self.peak_placements = self.peak_rgb_bytes = 0
        self.reused_live_slot = False
        self.aborted = 0

    def feed(self, data):
        self.pending += data
        while True:
            start = self.pending.find(START)
            if start < 0:
                self.pending = self.pending[-2:]
                return
            end = self.pending.find(END, start + len(START))
            if end < 0:
                self.pending = self.pending[start:]
                return
            packet = self.pending[start + len(START):end]
            self.pending = self.pending[end + len(END):]
            header, _, payload = packet.partition(b';')
            fields = dict(field.split(b'=', 1) for field in header.split(b',') if b'=' in field)
            action = fields.get(b'a')
            if action == b'd':
                if self.loading is not None:
                    self.aborted += 1
                    self.loading = None
                mode = fields.get(b'd', b'a')
                ids = {int(fields[b'i'])} if mode in {b'i', b'I'} else set(self.images)
                self.deleted.append((mode, ids))
                self.placements = {key: value for key, value in self.placements.items() if key[0] not in ids}
                if mode in {b'I', b'A'}:
                    for image_id in ids:
                        self.images.pop(image_id, None)
                continue
            if action == b'T':
                assert self.loading is None, 'an image upload was interleaved'
                self.headers.append(fields)
                image_id = int(fields.get(b'i', b'0'))
                if not image_id:
                    image_id = self.next_id
                    self.next_id += 1
                self.reused_live_slot |= image_id in self.images
                self.loading = {'id': image_id, 'fields': fields, 'bytes': 0, 'digest': hashlib.sha256(),
                                'decoder': zlib.decompressobj() if fields.get(b'o') == b'z' else None}
            elif self.loading is None:
                continue
            assert self.loading is not None
            raw = base64.b64decode(payload, validate=True)
            decoder = self.loading['decoder']
            initial = self.loading['fields']
            expected = int(initial[b's']) * int(initial[b'v']) * 3
            if decoder is not None:
                raw = decoder.decompress(raw, expected - self.loading['bytes'] + 1)
                assert not decoder.unused_data and not decoder.unconsumed_tail, 'invalid compressed RGB stream'
            self.loading['bytes'] += len(raw)
            assert self.loading['bytes'] <= expected, 'RGB upload exceeded its dimensions'
            self.loading['digest'].update(raw)
            if fields.get(b'm', b'0') != b'0':
                continue
            current = self.loading
            initial = current['fields']
            if decoder is not None:
                assert decoder.eof, 'compressed RGB stream was truncated'
            assert current['bytes'] == int(initial[b's']) * int(initial[b'v']) * 3, 'RGB upload was truncated'
            image_id = current['id']
            self.images[image_id] = current['bytes']
            placement = int(initial.get(b'p', b'0'))
            if not placement:
                placement = -self.next_placement
                self.next_placement += 1
            self.placements[image_id, placement] = current['bytes']
            self.completed.append(current['digest'].hexdigest())
            self.peak_images = max(self.peak_images, len(self.images))
            self.peak_placements = max(self.peak_placements, len(self.placements))
            self.peak_rgb_bytes = max(self.peak_rgb_bytes, sum(self.images.values()))
            self.loading = None

    def metrics(self):
        return {'frames': len(self.completed), 'peak_images': self.peak_images,
                'peak_placements': self.peak_placements, 'peak_rgb_bytes': self.peak_rgb_bytes,
                'remaining_images': len(self.images), 'remaining_placements': len(self.placements)}


def fixed_slots():
    with mock.patch.object(video.os, 'urandom', return_value=b'\0' * 4):
        return video.KittyImageSlots()


def upload(number=1, width=160, height=90, extra=b''):
    raw = re.sub(rb',i=\d+', b'', frame(number, width=width, height=height))
    raw = raw.replace(b',C=1', extra + b',C=1', 1)
    frames = video.KittyFrames()
    frames.feed(raw)
    assert frames.finish() == b''
    return frames.take()


class ImageLifetimeTests(unittest.TestCase):
    def test_reference_distinguishes_anonymous_storage_soft_delete_and_free(self):
        ledger = ImageLedger()
        for number in range(5):
            ledger.feed(upload(number, 8, 4).payload)
        self.assertEqual((len(ledger.images), len(ledger.placements)), (5, 5))
        ledger.feed(START + b'a=d;' + END)
        self.assertEqual((len(ledger.images), len(ledger.placements)), (5, 0))
        ledger.feed(START + b'a=d,d=I,i=2;' + END)
        self.assertEqual(len(ledger.images), 4)
        ledger.feed(START + b'a=d,d=A;' + END)
        self.assertEqual(ledger.images, {})

    def test_repeated_frames_retain_at_most_two_images_and_placements(self):
        slots, ledger = fixed_slots(), ImageLedger()
        for number in range(1000):
            for part in slots.parts(upload(number, 8, 4)):
                ledger.feed(part)
            self.assertEqual((len(ledger.images), len(ledger.placements)), (1, 1))
        self.assertEqual(ledger.peak_images, 2)
        self.assertEqual(ledger.peak_placements, 2)
        self.assertEqual(ledger.peak_rgb_bytes, 2 * 8 * 4 * 3)
        self.assertFalse(ledger.reused_live_slot)
        ledger.feed(slots.finish())
        self.assertEqual(ledger.images, {})
        self.assertEqual(ledger.placements, {})

    def test_old_frame_stays_until_replacement_upload_completes(self):
        slots, ledger = fixed_slots(), ImageLedger()
        ledger.feed(b''.join(slots.parts(upload(1))))
        first = dict(ledger.placements)
        parts = slots.parts(upload(2))
        wire = b''.join(parts[:-1])
        ledger.feed(wire[:-len(END)])
        self.assertIsNotNone(ledger.loading)
        self.assertEqual(ledger.placements, first)
        ledger.feed(wire[-len(END):])
        self.assertEqual(len(ledger.placements), 2)
        ledger.feed(parts[-1])
        self.assertEqual(set(ledger.images), {slots.ids[1]})
        self.assertEqual(len(ledger.placements), 1)

    def test_identity_quiet_and_placement_rewrite_preserves_pixels_and_geometry(self):
        slots = fixed_slots()
        current = upload(7, extra=b',i=9,I=10,p=0,q=0,c=22')
        ledger = ImageLedger()
        ledger.feed(b''.join(slots.parts(current)))
        fields = ledger.headers[0]
        self.assertEqual(fields[b'i'], str(slots.ids[0]).encode())
        self.assertNotIn(b'I', fields)
        self.assertEqual((fields[b'p'], fields[b'q'], fields[b'c'], fields[b'C']),
                         (b'1', b'2', b'22', b'1'))
        self.assertEqual(ledger.completed, [hashlib.sha256(b'\x07' * (160 * 90 * 3)).hexdigest()])
        wire = b''.join(slots.parts(current))
        continuations = re.findall(rb'\x1b_G(m=[^;]*);', wire)
        self.assertTrue(continuations)
        self.assertTrue(all(header in {b'm=0', b'm=1'} for header in continuations))

    def test_payload_is_a_view_and_only_the_small_header_is_copied(self):
        current = upload(width=640, height=360)
        parts = fixed_slots().parts(current)
        self.assertIsInstance(parts[3], memoryview)
        self.assertIs(parts[3].obj, current.payload)
        self.assertLess(len(parts[2]), video.MAX_HEADER_BYTES + len(START) + 1)

    def test_legal_random_slot_edges_and_unused_cleanup(self):
        for entropy in (b'\0' * 4, b'\xff' * 4):
            with mock.patch.object(video.os, 'urandom', return_value=entropy):
                slots = video.KittyImageSlots()
            self.assertEqual(len(set(slots.ids)), 2)
            self.assertTrue(all(0 < image_id <= 4294967295 for image_id in slots.ids))
            self.assertEqual(slots.finish(), END)

    def test_frame_drops_do_not_skip_reuse_or_delete_an_inflight_slot(self):
        slots, ledger, frames = fixed_slots(), ImageLedger(), video.KittyFrames()
        for number in range(1, 101):
            frames.feed(upload(number, 8, 4).payload)
            if number % 7 == 0 or number == 100:
                ledger.feed(b''.join(slots.parts(frames.take())))
        self.assertGreater(frames.dropped, 80)
        actual = [int(header[b'i']) for header in ledger.headers]
        self.assertEqual(actual, [slots.ids[index % 2] for index in range(len(actual))])
        self.assertFalse(ledger.reused_live_slot)
        self.assertEqual(ledger.peak_images, 2)

    def test_deletions_are_scoped_and_do_not_remove_unrelated_images(self):
        slots, ledger = fixed_slots(), ImageLedger()
        ledger.feed(frame(19, width=8, height=4))
        for number in range(20):
            ledger.feed(b''.join(slots.parts(upload(number, 8, 4))))
        ledger.feed(slots.finish())
        self.assertEqual(set(ledger.images), {19})
        self.assertEqual(set(ledger.placements), {(19, -1)})
        self.assertTrue(all(mode == b'I' and ids <= set(slots.ids) for mode, ids in ledger.deleted))

    def test_rewritten_header_still_has_a_size_bound(self):
        slots = fixed_slots()
        current = video._Frame(b'', b'', START + b'a=T,x=' + b'1' * 245 + b';AAAA' + END)
        with self.assertRaises(video.VideoOutputError):
            slots.parts(current)
        self.assertFalse(slots.started)


class PlayerImageCleanupTests(unittest.TestCase):
    def test_success_frees_slots_and_preserves_nonzero_exit_and_output_mode(self):
        pane = dashboard.MediaPane(73, 3, 180, 40, 160, 90, 106, 35)
        raw = upload(width=8, height=4).payload
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as input_file:
            result = video.run_video([sys.executable, '-c', f'import os;os.write(1,{raw!r});raise SystemExit(7)'],
                                     pane, output_fd=output.fileno(), input_fd=input_file.fileno())
            self.assertEqual(result.returncode, 7)
            self.assertTrue(os.get_blocking(output.fileno()))
            output.seek(0)
            ledger = ImageLedger()
            ledger.feed(output.read())
        self.assertEqual(len(ledger.completed), 1)
        self.assertEqual(ledger.images, {})
        self.assertEqual(ledger.placements, {})

    def test_error_or_interrupt_aborts_partial_upload_and_frees_both_slots(self):
        pane = dashboard.MediaPane(73, 3, 180, 40, 160, 90, 106, 35)
        for error in (video.VideoOutputError, KeyboardInterrupt):
            for partial in (False, True):
                with self.subTest(error=error, partial=partial), tempfile.TemporaryFile() as output, \
                     tempfile.TemporaryFile() as input_file:
                    def fail(master, output_fd, input_fd, placement, images):
                        first = b''.join(images.parts(upload()))
                        video._write_all(output_fd, first)
                        if partial:
                            second = b''.join(images.parts(upload(2)))
                            video._write_all(output_fd, second[:second.index(END) + len(END)])
                        raise error('owned failure')
                    with mock.patch.object(video, '_relay', side_effect=fail), self.assertRaises(error):
                        video.run_video([sys.executable, '-c', 'import time;time.sleep(20)'], pane,
                                        output_fd=output.fileno(), input_fd=input_file.fileno())
                    self.assertTrue(os.get_blocking(output.fileno()))
                    output.seek(0)
                    ledger = ImageLedger()
                    ledger.feed(output.read())
                    self.assertIsNone(ledger.loading)
                    self.assertEqual(ledger.aborted, int(partial))
                    self.assertEqual(ledger.images, {})
                    self.assertEqual(ledger.placements, {})

    def test_failed_cleanup_retains_its_deadline_and_original_failure(self):
        pane = dashboard.MediaPane(73, 3, 180, 40, 160, 90, 106, 35)
        def fail(master, output_fd, input_fd, placement, images):
            images.parts(upload())
            raise video.VideoOutputError('original failure')
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as input_file, \
             mock.patch.object(video, '_relay', side_effect=fail), \
             mock.patch.object(video, '_write_all', side_effect=video.VideoOutputStalled('sink full')) as write:
            with self.assertRaisesRegex(video.VideoOutputError, 'original failure'):
                video.run_video([sys.executable, '-c', 'import time;time.sleep(20)'], pane,
                                output_fd=output.fileno(), input_fd=input_file.fileno())
            self.assertTrue(os.get_blocking(output.fileno()))
        self.assertEqual(write.call_count, 1)
        self.assertEqual(write.call_args.kwargs, {'timeout': .1})
        self.assertEqual(write.call_args.args[1].count(b'a=d,d=I,'), 2)


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg'), 'requires real mpv and ffmpeg')
class RealPlayerImageTests(unittest.TestCase):
    metrics = None

    def test_generated_clip_uses_bounded_slots_and_frees_them_on_return(self):
        with tempfile.TemporaryDirectory(prefix='sd-real-images-') as directory:
            clip = Path(directory) / 'generated.mkv'
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                            '-i', 'testsrc2=size=160x90:rate=30', '-t', '1', '-c:v', 'ffv1', '-an', str(clip)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15)
            pane = dashboard.MediaPane(73, 3, 180, 40, 160, 90, 106, 35)
            with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as input_file:
                result = video.run_video(dashboard.video_command(str(clip), 'kitty', pane), pane,
                                         output_fd=output.fileno(), input_fd=input_file.fileno())
                self.assertEqual(result.returncode, 0)
                output.seek(0)
                wire = output.read()
        ledger = ImageLedger()
        ledger.feed(wire)
        type(self).metrics = ledger.metrics()
        self.assertGreaterEqual(len(ledger.completed), 8, 'too few real uploads to exercise reuse')
        self.assertLessEqual(ledger.peak_images, 2, 'video frame history accumulated in protocol storage')
        self.assertLessEqual(ledger.peak_placements, 2)
        self.assertEqual(ledger.images, {})
        self.assertEqual(ledger.placements, {})
        self.assertFalse(ledger.reused_live_slot)
        self.assertEqual(len({header[b'i'] for header in ledger.headers}), 2)
        self.assertTrue(all(header[b'q'] == b'2' and header[b'p'] == b'1' for header in ledger.headers))


if __name__ == '__main__':
    unittest.main()
