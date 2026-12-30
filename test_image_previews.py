import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import termios
import unittest
from unittest import mock
import zlib

import dashboard
import image_previews as previews
from test_dashboard import TerminalHarness


def png(width, height):
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    pixels = (b'\x00' + b'\x61\xaf\xef' * width) * height
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')


def png_header(width, height):
    return b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR' + struct.pack('>II', width, height)


class PreviewPreparationTests(unittest.TestCase):
    def test_png_dimensions_rejects_zero_and_truncated_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'image.png'
            for payload in (b'not a png', png_header(0, 20), png_header(20, 0)):
                with self.subTest(payload=payload):
                    path.write_bytes(payload)
                    with self.assertRaises(ValueError):
                        previews.png_dimensions(path)

    def test_oversized_pixel_header_is_rejected_before_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'image.png', Path(directory) / 'target.png'
            source.write_bytes(png_header(6000, 5000))
            with mock.patch.object(previews.subprocess, 'run', side_effect=AssertionError('converter called')):
                with self.assertRaisesRegex(ValueError, '24 megapixel'):
                    previews.prepare_preview(source, target)
            self.assertFalse(target.exists())

    def test_encoded_input_is_rejected_before_metadata_or_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'image.png'
            with source.open('wb') as stream:
                stream.truncate(previews.MAX_SOURCE_BYTES + 1)
            with mock.patch.object(previews.subprocess, 'run', side_effect=AssertionError('converter called')):
                with self.assertRaisesRegex(ValueError, '8 MiB input'):
                    previews.prepare_preview(source, source.with_name('target.png'))

    def test_invalid_non_png_metadata_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source'
            path.write_bytes(b'not an image')
            for text in ('pixelWidth: <nil>\npixelHeight: <nil>', 'pixelWidth: 10', 'pixelWidth: 0\npixelHeight: 10'):
                completed = subprocess.CompletedProcess([], 0, stdout=text, stderr='')
                with self.subTest(text=text), mock.patch.object(previews.subprocess, 'run', return_value=completed):
                    with self.assertRaises(ValueError):
                        previews.source_dimensions(path)

    def test_metadata_and_conversion_timeouts_clean_staging_and_keep_previous_preview(self):
        for metadata in (False, True):
            with self.subTest(metadata=metadata), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, cache = root / 'input', root / 'cache'
                cache.mkdir()
                source.write_bytes(b'JPEG' if metadata else png(20, 30))
                target = cache / (hashlib.sha256(str(source).encode()).hexdigest() + '.png')
                target.write_bytes(png(10, 10))
                previous = target.read_bytes()
                def timeout(command, **kwargs):
                    if '--out' in command:
                        Path(command[-1]).write_bytes(b'partial')
                    raise subprocess.TimeoutExpired(command, kwargs['timeout'])
                with mock.patch.object(previews.subprocess, 'run', side_effect=timeout):
                    with self.assertRaises(subprocess.TimeoutExpired):
                        dashboard.materialize_image(str(source), cache)
                self.assertEqual(list(cache.iterdir()), [target])
                self.assertEqual(target.read_bytes(), previous)
                self.assertEqual(source.read_bytes(), b'JPEG' if metadata else png(20, 30))

    def test_download_failure_cleans_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(dashboard, 'fetch_url', side_effect=OSError('controlled timeout')):
                with self.assertRaises(OSError):
                    dashboard.materialize_image('https://example.com/image.png', Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_bounded_local_read_keeps_original_and_cleans_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            source, cache = Path(directory) / 'input.png', Path(directory) / 'cache'
            cache.mkdir()
            with source.open('wb') as stream:
                stream.truncate(previews.MAX_SOURCE_BYTES + 1)
            with self.assertRaisesRegex(ValueError, 'input limit'):
                dashboard.materialize_image(str(source), cache)
            self.assertEqual(source.stat().st_size, previews.MAX_SOURCE_BYTES + 1)
            self.assertEqual(list(cache.iterdir()), [])

    def test_output_limits_and_invalid_output_clean_partial_files(self):
        for failure in ('bytes', 'dimensions', 'invalid', 'returncode'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, cache = root / 'source.png', root / 'cache'
                source.write_bytes(png(20, 30))
                cache.mkdir()
                def convert(command, **kwargs):
                    target = Path(command[-1])
                    target.write_bytes(b'bad' if failure == 'invalid' else png_header(2000 if failure == 'dimensions' else 20, 30))
                    if failure == 'bytes':
                        with target.open('r+b') as stream:
                            stream.truncate(previews.MAX_PREVIEW_BYTES + 1)
                    return subprocess.CompletedProcess(command, int(failure == 'returncode'), stderr='controlled error')
                with mock.patch.object(previews.subprocess, 'run', side_effect=convert):
                    with self.assertRaises((ValueError, RuntimeError)):
                        dashboard.materialize_image(str(source), cache)
                self.assertEqual(list(cache.iterdir()), [])

    def test_thumbnail_timeout_cleans_downloads_and_keeps_previous_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = 'https://fixture.invalid/video'
            target = root / (hashlib.sha256(url.encode()).hexdigest() + '.png')
            target.write_bytes(png(10, 10))
            previous = target.read_bytes()
            def timeout(command, **kwargs):
                raise subprocess.TimeoutExpired(command, kwargs['timeout'])
            with mock.patch.object(dashboard.subprocess, 'run', side_effect=timeout):
                with self.assertRaises(subprocess.TimeoutExpired):
                    dashboard.materialize_video_thumbnail(url, root)
            self.assertEqual(list(root.iterdir()), [target])
            self.assertEqual(target.read_bytes(), previous)

    @unittest.skipUnless(shutil.which('sips'), 'requires macOS sips')
    def test_real_conversion_preserves_aspect_ratio_and_never_upscales(self):
        for width, height in ((17, 9), (2200, 1400), (1200, 1800), (2400, 120)):
            with self.subTest(shape=(width, height)), tempfile.TemporaryDirectory() as directory:
                source, cache = Path(directory) / 'source.png', Path(directory) / 'cache'
                cache.mkdir()
                original = png(width, height)
                source.write_bytes(original)
                target = Path(dashboard.materialize_image(source.as_uri(), cache))
                actual_width, actual_height = dashboard.png_dimensions(target)
                self.assertLessEqual(max(actual_width, actual_height), previews.MAX_PREVIEW_EDGE)
                self.assertLessEqual(abs(actual_width * height - actual_height * width), max(width, height))
                if max(width, height) <= previews.MAX_PREVIEW_EDGE:
                    self.assertEqual((actual_width, actual_height), (width, height))
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(list(cache.iterdir()), [target])
                pane = dashboard.MediaPane(73, 8, 180, 40, 1040, 800, 52, 16)
                graphics = dashboard.kitty_image_command(str(target), pane)
                self.assertIn('t=f,', graphics)
                self.assertIn('c=52,' if actual_width * pane.height_px >= actual_height * pane.width_px else 'r=16,', graphics)
                self.assertNotIn(',c=52,r=16,', graphics)
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    inline = dashboard.InlineImage()
                    self.assertTrue(inline.show(str(target), pane))
                    self.assertTrue(inline.show(str(target), pane))
                    inline.clear()
                self.assertEqual(output.getvalue().count('\033_Ga=T'), 1)

    @unittest.skipUnless(shutil.which('sips'), 'requires macOS sips')
    def test_poster_uses_same_bounded_converter_without_full_png_preconversion(self):
        native_run = subprocess.run
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def run(command, **kwargs):
                if command[0] == 'yt-dlp':
                    self.assertNotIn('--convert-thumbnails', command)
                    return subprocess.CompletedProcess(command, 0, stdout='{"thumbnail":"https://fixture.invalid/poster.png"}', stderr='')
                return native_run(command, **kwargs)
            with mock.patch.object(dashboard.subprocess, 'run', side_effect=run), \
                 mock.patch.object(dashboard, 'fetch_url', return_value=png(2400, 1200)) as fetch:
                target = Path(dashboard.materialize_video_thumbnail('https://fixture.invalid/video', root))
            fetch.assert_called_once_with('https://fixture.invalid/poster.png')
            self.assertEqual(dashboard.png_dimensions(target), (1600, 800))
            self.assertEqual(list(root.iterdir()), [target])


class PreviewCacheTests(unittest.TestCase):
    def test_cache_bounds_bytes_not_just_entry_count(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root, max_entries=8, max_bytes=10)
            for index in range(100):
                path = root / f'{index}.png'
                path.write_bytes(b'x' * 4)
                cache.put(str(index), str(path))
                self.assertLessEqual(cache.byte_count, 10)
                self.assertLessEqual(len(cache), 8)
                self.assertEqual(len(list(root.iterdir())), len(cache))
            self.assertEqual(list(cache), ['98', '99'])
            self.assertEqual(cache.byte_count, 8)

    def test_count_bound_and_recently_used_preview_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root, max_entries=2, max_bytes=100)
            paths = []
            for index in range(3):
                path = root / f'{index}.png'
                path.write_bytes(b'1234')
                paths.append(path)
            cache.put('0', str(paths[0]))
            cache.put('1', str(paths[1]))
            self.assertEqual(cache.get('0'), str(paths[0].resolve()))
            cache.put('2', str(paths[2]))
            self.assertEqual(list(cache), ['0', '2'])
            self.assertFalse(paths[1].exists())

    def test_completed_prefetch_cannot_evict_displayed_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root, max_entries=8, max_bytes=10)
            for identity in ('displayed', 'older', 'new'):
                path = root / f'{identity}.png'
                path.write_bytes(b'1234')
                cache.put(identity, str(path), protected_path=str(root / 'displayed.png'))
            self.assertEqual(set(cache), {'displayed', 'new'})
            self.assertTrue((root / 'displayed.png').exists())
            self.assertFalse((root / 'older.png').exists())

    def test_replacement_recharges_size_and_removes_old_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root)
            old, new = root / 'old.png', root / 'new.png'
            old.write_bytes(b'1234')
            new.write_bytes(b'123456')
            cache.put('key', str(old))
            cache.put('key', str(new))
            self.assertFalse(old.exists())
            self.assertEqual(cache.byte_count, 6)
            self.assertEqual(cache.get('key'), str(new.resolve()))
            cache.put('key', str(new))
            self.assertEqual(cache.byte_count, 6)

    def test_oversized_entry_is_rejected_and_owned_file_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root, max_bytes=3)
            path = root / 'large.png'
            path.write_bytes(b'1234')
            with self.assertRaisesRegex(ValueError, 'budget'):
                cache.put('large', str(path))
            self.assertEqual(cache.byte_count, 0)
            self.assertFalse(path.exists())

    def test_cache_never_deletes_external_or_symlink_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root, external = Path(directory) / 'cache', Path(directory) / 'outside.png'
            root.mkdir()
            external.write_bytes(b'unchanged')
            link = root / 'link.png'
            link.symlink_to(external)
            cache = previews.PreviewCache(root, max_bytes=3)
            for path in (external, link):
                with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'session-owned'):
                    cache.put('outside', str(path))
            self.assertEqual(external.read_bytes(), b'unchanged')
            self.assertTrue(link.is_symlink())

    def test_alias_cannot_double_charge_or_delete_another_keys_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'shared.png'
            path.write_bytes(b'1234')
            cache = previews.PreviewCache(root)
            cache.put('one', str(path))
            with self.assertRaisesRegex(ValueError, 'another cache key'):
                cache.put('two', str(path))
            self.assertEqual(cache.byte_count, 4)
            self.assertEqual(cache.get('one'), str(path.resolve()))
            self.assertTrue(path.exists())

    def test_too_small_budget_keeps_displayed_image_and_reports_non_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = previews.PreviewCache(root, max_bytes=6)
            current, incoming = root / 'current.png', root / 'incoming.png'
            current.write_bytes(b'1234')
            incoming.write_bytes(b'5678')
            cache.put('current', str(current))
            with self.assertRaisesRegex(ValueError, 'cannot fit'):
                cache.put('incoming', str(incoming), protected_path=str(current))
            self.assertEqual(cache.byte_count, 4)
            self.assertEqual(list(cache), ['current'])
            self.assertTrue(current.exists())
            self.assertFalse(incoming.exists())


@unittest.skipUnless(os.name == 'posix' and hasattr(termios, 'TIOCSWINSZ'), 'requires a POSIX PTY')
class PreviewNavigationTests(unittest.TestCase):
    def test_byte_evictions_and_failed_image_do_not_block_arrow_or_mouse_navigation(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'images.json'
            fixture.write_text(json.dumps([
                {'title': f'Post {index:03}', 'body': f'IMAGE_BODY_{index:03}',
                 'image': f'https://example.com/{index}.png'} for index in range(32)
            ]))
            bootstrap = (
                "import dashboard, hashlib, json, threading\n"
                "from pathlib import Path\n"
                "from test_image_previews import png\n"
                "stats = {'max_bytes': 0, 'max_entries': 0, 'failures': 0, 'closed': False}\n"
                "workers = []\n"
                "original_cache, original_init = dashboard.PreviewCache, dashboard.BackgroundWorker.__init__\n"
                "class MeasuredCache(original_cache):\n"
                "    def put(self, *args, **kwargs):\n"
                "        super().put(*args, **kwargs)\n"
                "        stats['max_bytes'] = max(stats['max_bytes'], self.byte_count)\n"
                "        stats['max_entries'] = max(stats['max_entries'], len(self))\n"
                "def init(self, *args, **kwargs):\n"
                "    original_init(self, *args, **kwargs)\n    workers.append(self)\n"
                "def image(url, directory, run=None):\n"
                "    if url.endswith('/10.png'):\n"
                "        stats['failures'] += 1\n        raise ValueError('controlled unavailable image')\n"
                "    path = directory / (hashlib.sha256(url.encode()).hexdigest() + '.png')\n"
                "    payload = png(20, 30)\n"
                "    path.write_bytes(payload + b'\\0' * (4096 - len(payload)))\n"
                "    return str(path)\n"
                "dashboard.PreviewCache, dashboard.IMAGE_CACHE_BYTES = MeasuredCache, 3 * 4096\n"
                "dashboard.BackgroundWorker.__init__, dashboard.materialize_image = init, image\n"
                "dashboard.main()\n"
                "for worker in workers:\n    for thread in worker.threads:\n        thread.join(1)\n"
                "stats['closed'] = all(w.closed and not w.pending and not any(t.is_alive() for t in w.threads) for w in workers)\n"
                "print('IMAGE_CACHE_METRICS=' + json.dumps(stats))\n"
            )
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'IMAGE_BODY_000')
                terminal.select_source('json')
                terminal.write(b'\t')
                for index in range(1, 11):
                    terminal.write(b'\x1b[B')
                    terminal.read_until(f'IMAGE_BODY_{index:03}'.encode())
                terminal.read_until(b'controlled unavailable image')
                terminal.write(b'\x1b[<65;45;10M\x1b[<0;45;23M')
                terminal.read_until(b'IMAGE_BODY_013')
                terminal.write(b'\x1b[A')
                terminal.read_until(b'IMAGE_BODY_012')
                terminal.write(b'q')
                terminal.read_until(b'IMAGE_CACHE_METRICS=')
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b'IMAGE_CACHE_METRICS=', 1)[1].splitlines()[0])
                self.assertLessEqual(stats['max_bytes'], 3 * 4096)
                self.assertLessEqual(stats['max_entries'], 3)
                self.assertGreaterEqual(stats['max_entries'], 2)
                self.assertEqual(stats['failures'], 1)
                self.assertTrue(stats['closed'])


if __name__ == '__main__':
    unittest.main()
