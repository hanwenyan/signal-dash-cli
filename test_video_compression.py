"""Lossless Kitty transport, bounded work and pixel/placement/control parity."""
import base64
import gc
import hashlib
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import tracemalloc
import unittest
from unittest import mock
import zlib

import dashboard
import terminal_video as video
from test_video_images import ImageLedger, fixed_slots


START, END = b'\x1b_G', b'\x1b\\'
PACKETS = re.compile(rb'\x1b_G([^;]*);(.*?)\x1b\\', re.S)


def upload(raw=None, *, width=320, height=180, extra=b''):
    raw = b'\x17' * (width * height * 3) if raw is None else raw
    encoded = base64.b64encode(raw)
    chunks = [encoded[index:index + 4096] for index in range(0, len(encoded), 4096)]
    wire = b''.join(START + (f'a=T,f=24,s={width},v={height},C=1,c=106'.encode() + extra + b','
                            if index == 0 else b'') +
                    (b'm=1;' if index + 1 < len(chunks) else b'm=0;') + chunk + END
                    for index, chunk in enumerate(chunks))
    return video._Frame(b'OWN_CONTROL', b'\x1b[4;74f', wire)


def decoded(frame):
    packets = list(PACKETS.finditer(frame.payload))
    assert b''.join(packet[0] for packet in packets) == frame.payload
    fields = dict(part.split(b'=', 1) for part in packets[0][1].split(b','))
    for index, packet in enumerate(packets):
        controls = dict(part.split(b'=', 1) for part in packet[1].split(b','))
        assert controls[b'm'] == (b'1' if index + 1 < len(packets) else b'0')
        assert len(packet[2]) <= 4096 and (index + 1 == len(packets) or len(packet[2]) % 4 == 0)
        assert len(packet[1]) <= video.MAX_HEADER_BYTES
    data = base64.b64decode(b''.join(packet[2] for packet in packets), validate=True)
    if fields.get(b'o') == b'z':
        decoder = zlib.decompressobj()
        data = decoder.decompress(data)
        assert decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
    assert len(data) == int(fields[b's']) * int(fields[b'v']) * 3
    return fields, data


class CompressionTests(unittest.TestCase):
    def test_same_rgb_controls_cursor_and_single_axis_placement_survive_compression(self):
        for width, height in ((320, 180), (180, 320), (640, 360)):
            with self.subTest(size=(width, height)):
                original = upload(width=width, height=height)
                if height > width:
                    original = original._replace(payload=original.payload.replace(b'c=106', b'r=35', 1))
                original_fields, original_rgb = decoded(original)
                changed = video.compress_frame(original)
                fields, raw = decoded(changed)
                self.assertEqual(raw, b'\x17' * (width * height * 3))
                self.assertEqual(raw, original_rgb)
                self.assertEqual(fields[b'o'], b'z')
                self.assertEqual({key: value for key, value in fields.items() if key not in {b'o', b'm'}},
                                 {key: value for key, value in original_fields.items() if key != b'm'})
                if height > width:
                    self.assertEqual(fields[b'r'], b'35')
                    self.assertNotIn(b'c', fields)
                else:
                    self.assertEqual(fields[b'c'], b'106')
                    self.assertNotIn(b'r', fields)
                self.assertEqual((changed.controls, changed.cursor), (original.controls, original.cursor))
                self.assertLess(len(changed.payload), len(original.payload) // 10)

    def test_tiny_frames_are_identical_without_decoding_or_compression(self):
        original = upload(width=8, height=4)
        with mock.patch.object(video.base64, 'b64decode', side_effect=AssertionError('tiny decode')), \
                mock.patch.object(video.zlib, 'compress', side_effect=AssertionError('tiny compression')):
            self.assertTrue(video.compress_frame(original) is original, 'tiny frame was rewritten')

    def test_noisy_samples_avoid_full_raster_compression_and_keep_original_bytes(self):
        original = upload(random.Random(20).randbytes(640 * 360 * 3), width=640, height=360)
        with mock.patch.object(video.zlib, 'compress', wraps=zlib.compress) as compress:
            self.assertTrue(video.compress_frame(original) is original, 'noisy frame was rewritten')
        self.assertEqual(compress.call_count, 1)
        self.assertLessEqual(len(compress.call_args.args[0]), 10 * 3072)

    def test_misleading_compressible_sample_never_enlarges_the_upload(self):
        raw = bytearray(random.Random(21).randbytes(640 * 360 * 3))
        # The complete RGB is mostly noise, but every sampled base64 chunk
        # decodes to zeros. A favorable sample cannot certify real savings.
        for index in range(0, 225, 28):
            raw[index * 3072:(index + 1) * 3072] = b'\0' * 3072
        original = upload(bytes(raw), width=640, height=360)
        with mock.patch.object(video.zlib, 'compress', wraps=zlib.compress) as compress:
            self.assertTrue(video.compress_frame(original) is original, 'ineffective compression was retained')
        self.assertEqual(compress.call_count, 2)

    def test_ineffective_full_trial_has_a_nonblocking_playback_local_retry_deadline(self):
        raw = bytearray(random.Random(21).randbytes(640 * 360 * 3))
        for index in range(0, 225, 28):
            raw[index * 3072:(index + 1) * 3072] = b'\0' * 3072
        original = upload(bytes(raw), width=640, height=360)
        state = video.CompressionState()
        with mock.patch.object(video.time, 'monotonic', return_value=20) as clock, \
                mock.patch.object(video.zlib, 'compress', wraps=zlib.compress) as compress:
            self.assertTrue(video.compress_frame(original, state=state) is original)
            self.assertEqual(state.retry_at, 21)
            for _ in range(40):
                self.assertTrue(video.compress_frame(original, state=state) is original)
            self.assertEqual(compress.call_count, 2)
            self.assertEqual(vars(state), {'retry_at': 21})
            clock.return_value = 21
            self.assertTrue(video.compress_frame(original, state=state) is original)
            self.assertEqual(compress.call_count, 4)
            self.assertEqual(state.retry_at, 22)
            self.assertEqual(video.CompressionState().retry_at, 0)

    def test_obsolete_queued_frames_are_not_compressed_and_inflight_bytes_stay_immutable(self):
        frames = video.KittyFrames()
        with mock.patch.object(video, 'compress_frame', side_effect=AssertionError('compressed before dispatch')):
            for number in range(8):
                frames.feed(upload(bytes([number]) * (160 * 90 * 3), width=160, height=90).payload)
        self.assertEqual(frames.dropped, 7)
        active = video.compress_frame(frames.take())
        first = active.payload
        frames.feed(upload(width=160, height=90).payload)
        self.assertEqual(active.payload, first)
        self.assertEqual(decoded(active)[1], b'\x07' * (160 * 90 * 3))

    def test_already_compressed_or_indirect_uploads_are_not_reinterpreted(self):
        for extra in (b',o=z', b',t=f', b',t=s'):
            with self.subTest(extra=extra):
                original = upload(extra=extra)
                with mock.patch.object(video.base64, 'b64decode', side_effect=AssertionError('non-RGB decode')):
                    self.assertTrue(video.compress_frame(original) is original, 'indirect upload was rewritten')
        original = upload()._replace(payload=upload().payload.replace(b'f=24', b'f=100', 1))
        self.assertTrue(video.compress_frame(original) is original, 'non-RGB upload was rewritten')

    def test_small_compressed_upload_is_a_complete_single_packet(self):
        original = upload(width=160, height=90)
        changed = video.compress_frame(original)
        self.assertEqual(len(list(PACKETS.finditer(changed.payload))), 1)
        self.assertEqual(decoded(changed)[1], decoded(original)[1])

    def test_header_near_its_limit_keeps_the_original_frame(self):
        plain_header = upload().payload[len(START):upload().payload.index(b';')]
        padding = video.MAX_HEADER_BYTES - len(plain_header) - len(b',x=')
        original = upload(extra=b',x=' + b'a' * padding)
        header = original.payload[len(START):original.payload.index(b';')]
        self.assertEqual(len(header), video.MAX_HEADER_BYTES)
        self.assertTrue(video.compress_frame(original) is original, 'oversized compressed header was retained')

    def test_malformed_base64_and_mismatched_rgb_dimensions_fail_before_writing(self):
        original = upload()
        bad = original._replace(payload=original.payload.replace(b';', b';====', 1))
        with self.assertRaises(video.VideoOutputError):
            video.compress_frame(bad)
        for old, new in ((b's=320', b's=900'), (b's=320', b's=10'), (b'v=180', b'v=0')):
            with self.subTest(replacement=new), self.assertRaises(video.VideoOutputError):
                video.compress_frame(original._replace(payload=original.payload.replace(old, new, 1)))

    def test_drop_replacement_still_frees_only_two_scoped_image_slots(self):
        slots, ledger = fixed_slots(), ImageLedger()
        originals = []
        for number in range(15):
            raw = bytes([number]) * (160 * 90 * 3)
            changed = video.compress_frame(upload(raw, width=160, height=90))
            originals.append(hashlib.sha256(raw).hexdigest())
            for part in slots.parts(changed):
                ledger.feed(bytes(part))
        ledger.feed(slots.finish())
        self.assertEqual(ledger.completed, originals)
        self.assertEqual((ledger.peak_images, ledger.peak_placements), (2, 2))
        self.assertEqual(ledger.peak_rgb_bytes, 2 * 160 * 90 * 3)
        self.assertEqual((ledger.images, ledger.placements), ({}, {}))
        self.assertFalse(ledger.reused_live_slot)

    def test_compression_has_no_retained_frame_or_history(self):
        original = upload(width=640, height=360)
        retained = []
        tracemalloc.start()
        try:
            for number in range(60):
                changed = video.compress_frame(original)
                if number in (9, 59):
                    gc.collect()
                    retained.append(tracemalloc.get_traced_memory()[0])
            self.assertLess(retained[1] - retained[0], 64 * 1024)
            self.assertEqual(decoded(changed)[1], decoded(original)[1])
        finally:
            tracemalloc.stop()

    def test_reference_rejects_truncated_or_excessive_compressed_rgb(self):
        changed = video.compress_frame(upload())
        data = bytearray(base64.b64decode(next(PACKETS.finditer(changed.payload))[2]))
        for packed in (bytes(data[:-1]), zlib.compress(b'\0' * (320 * 180 * 3 + 1))):
            wire = START + b'a=T,f=24,s=320,v=180,o=z,m=0;' + base64.b64encode(packed) + END
            with self.subTest(length=len(packed)), self.assertRaises(AssertionError):
                ImageLedger().feed(wire)


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg'), 'requires real mpv and ffmpeg')
class RealCompressionTests(unittest.TestCase):
    def test_actual_player_uploads_are_lossless_and_free_slots_with_compression(self):
        with tempfile.TemporaryDirectory(prefix='sd-compressed-video-') as directory:
            clip = Path(directory) / 'generated.mkv'
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
                            'testsrc2=size=640x360:rate=30', '-t', '0.2', '-c:v', 'ffv1', '-an', str(clip)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15)
            pane = dashboard.MediaPane(73, 3, 180, 40, 2120, 1440, 106, 35)
            command = dashboard.video_command(str(clip), 'kitty', pane)
            boundary = command.index('--')
            command[boundary:boundary] = ['--ao=null', '--frames=1', '--untimed', '--input-terminal=no']
            outputs = []
            for policy in ('original', 'compressed'):
                with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as input_file, \
                        mock.patch.object(video, 'compress_frame',
                                          side_effect=(lambda frame, **_: frame) if policy == 'original' else video.compress_frame):
                    result = video.run_video(command, pane, output_fd=output.fileno(), input_fd=input_file.fileno())
                    self.assertEqual(result.returncode, 0)
                    output.seek(0)
                    wire = output.read(4 * 1024 * 1024)
                    self.assertFalse(output.read(1), 'unbounded actual player output')
                ledger = ImageLedger()
                ledger.feed(wire)
                self.assertTrue(ledger.completed)
                self.assertEqual((ledger.images, ledger.placements), ({}, {}))
                self.assertTrue(all((b'o' in header) == (policy == 'compressed') for header in ledger.headers))
                outputs.append((wire, ledger))
            self.assertEqual(set(outputs[0][1].completed), set(outputs[1][1].completed))
            self.assertLess(len(outputs[1][0]) / len(outputs[1][1].completed),
                            len(outputs[0][0]) / len(outputs[0][1].completed) / 4)


if __name__ == '__main__':
    unittest.main()
