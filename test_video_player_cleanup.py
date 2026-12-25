"""The owned video player cannot erase another terminal image."""
import unittest
import shutil
import subprocess
import tempfile
from pathlib import Path

import dashboard

import terminal_video as video
import test_video_stop as stop
from test_video_flow import START, END, frame
from test_video_images import ImageLedger, upload


class PlayerCleanupTests(unittest.TestCase):
    def assert_keeps_preview(self, stream):
        output, _, _, _ = stop.FinalDrainTests().relay(stream, step=.000001, short=video.READ_BYTES)
        ledger = ImageLedger()
        ledger.feed(upload(9, 8, 4, extra=b',i=71').payload)
        preview = set(ledger.placements)
        ledger.feed(output)
        self.assertIsNone(ledger.loading)
        self.assertFalse(ledger.pending)
        self.assertEqual(set(ledger.images), {71})
        self.assertEqual(set(ledger.placements), preview)
        self.assertEqual(ledger.aborted, 0)
        self.assertEqual(len(ledger.completed), 2)
        self.assertIn(b'\x1b[?25h', output)
        return output

    def test_complete_player_delete_preserves_another_image(self):
        for delete in (b'a=d', b'a=d,d=A', b'a=d,d=I,i=71'):
            with self.subTest(delete=delete):
                self.assert_keeps_preview(frame(width=8, height=4) + START + delete + b';' + END + b'\x1b[?25h')

    def test_unterminated_mpv_delete_keeps_terminal_restore(self):
        self.assert_keeps_preview(frame(width=8, height=4) + START + b'a=d;\x1b[?25h')

    def test_delete_in_an_unfinished_upload_is_still_rejected(self):
        parser = video.KittyFrames()
        with self.assertRaises(video.VideoOutputError):
            parser.feed(frame()[:-10] + START + b'a=d;' + END)


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg'), 'requires generated clip tools')
class RealPlayerCleanupTests(unittest.TestCase):
    def test_player_start_and_exit_preserve_existing_preview(self):
        with tempfile.TemporaryDirectory(prefix='sd-cleanup-') as directory:
            clip = Path(directory) / 'generated.mkv'
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                            '-i', 'testsrc2=size=160x90:rate=30', '-t', '0.5', '-c:v', 'ffv1', '-an', str(clip)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15)
            pane = dashboard.MediaPane(73, 3, 180, 40, 160, 90, 106, 35)
            command = dashboard.video_command(str(clip), 'kitty', pane)
            command.insert(1, '--ao=null')
            with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as input_file:
                result = video.run_video(command, pane, output_fd=output.fileno(), input_fd=input_file.fileno())
                self.assertEqual(result.returncode, 0)
                output.seek(0)
                wire = output.read()
        ledger = ImageLedger()
        ledger.feed(upload(9, 8, 4, extra=b',i=71').payload)
        preview = set(ledger.placements)
        ledger.feed(wire)
        self.assertIsNone(ledger.loading)
        self.assertFalse(ledger.pending)
        self.assertEqual(set(ledger.images), {71})
        self.assertEqual(set(ledger.placements), preview)
        self.assertGreater(len(ledger.completed), 2)
        self.assertLessEqual(ledger.peak_images, 3)
        self.assertLessEqual(ledger.peak_placements, 3)
        self.assertFalse(ledger.reused_live_slot)


if __name__ == '__main__':
    unittest.main()
