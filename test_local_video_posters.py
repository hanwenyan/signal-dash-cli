"""Local frame extraction is separate from web-video thumbnail metadata."""
from contextlib import chdir, closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

import dashboard
import image_previews as previews
from test_image_previews import png
from test_dashboard import TerminalHarness
from test_preview_processes import pulse, wait_for_file


class LocalVideoPosterTests(unittest.TestCase):
    def test_local_paths_and_file_uris_do_not_use_web_extractor_or_http(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, cache = root / 'owned video #1 é.mp4', root / 'cache'
            source.write_bytes(b'owned clip')
            cache.mkdir()
            for url in (str(source), source.as_uri(), source.as_uri().replace('file:///', 'file://LOCALHOST/')):
                with self.subTest(url=url):
                    commands = []
                    def run(command, **kwargs):
                        commands.append((command, kwargs))
                        self.assertEqual(command[0], 'ffmpeg', 'local files must bypass yt-dlp')
                        self.assertEqual(command[command.index('-i') + 1], str(source.resolve()))
                        Path(command[-1]).write_bytes(png(20, 10))
                        return subprocess.CompletedProcess(command, 0, stdout=None, stderr='')
                    def convert(original, target, run):
                        shutil.copyfile(original, target)
                    with mock.patch.object(dashboard, 'prepare_preview', side_effect=convert), \
                         mock.patch.object(dashboard, 'fetch_image_bytes', side_effect=AssertionError('HTTP')):
                        target = Path(dashboard.materialize_image('poster:' + url, cache, run))
                    self.assertEqual(target.read_bytes(), png(20, 10))
                    self.assertEqual(source.read_bytes(), b'owned clip')
                    self.assertEqual(len(commands), 1)
                    command, options = commands[0]
                    self.assertIn('-nostdin', command)
                    self.assertEqual(command[command.index('-protocol_whitelist') + 1], 'file')
                    self.assertEqual(command[command.index('-frames:v') + 1], '1')
                    self.assertEqual(command[command.index('-max_pixels') + 1], str(previews.MAX_SOURCE_PIXELS))
                    self.assertEqual(command[command.index('-map') + 1], '0:v:0')
                    self.assertIn('-an', command)
                    self.assertEqual(options['stdout'], subprocess.DEVNULL)
                    self.assertLessEqual(options['timeout'], 5)
            self.assertFalse(any(path.is_dir() for path in cache.iterdir()))

    def test_invalid_or_missing_local_source_fails_before_helper_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for url in (str(root / 'missing.mp4'), root.as_uri(),
                        'file://remote-server' + str(root / 'clip.mp4'),
                        'ftp://example.invalid/clip.mp4', 'data:video/mp4;base64,AAAA'):
                with self.subTest(url=url), mock.patch.object(dashboard.subprocess, 'run',
                                                              side_effect=AssertionError('helper launched')):
                    with self.assertRaises(ValueError):
                        dashboard.materialize_video_thumbnail(url, root)
            self.assertFalse(list(root.iterdir()))


    def test_relative_path_is_resolved_before_decoder_input(self):
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            source = Path('owned relative.mp4')
            source.write_bytes(b'owned clip')
            def extract(original, target, run):
                self.assertEqual(original, source.resolve())
                target.write_bytes(png(20, 10))
            def convert(original, target, run):
                shutil.copyfile(original, target)
            with mock.patch.object(dashboard, 'prepare_local_video_poster', side_effect=extract), \
                 mock.patch.object(dashboard, 'prepare_preview', side_effect=convert):
                target = dashboard.materialize_video_thumbnail(str(source), Path(directory))
            self.assertEqual(dashboard.png_dimensions(target), (20, 10))

    def test_decoder_failure_and_partial_timeout_preserve_previous_preview(self):
        for failure in ('returncode', 'missing', 'empty', 'timeout'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                source, cache = Path(directory) / 'clip.mp4', Path(directory) / 'cache'
                source.write_bytes(b'owned video')
                cache.mkdir()
                target = cache / (hashlib.sha256(str(source).encode()).hexdigest() + '.png')
                previous = png(8, 6)
                target.write_bytes(previous)
                def run(command, **kwargs):
                    output = Path(command[-1])
                    if failure != 'missing':
                        output.write_bytes(b'' if failure == 'empty' else b'partial')
                    if failure == 'timeout':
                        raise subprocess.TimeoutExpired(command, kwargs['timeout'])
                    return subprocess.CompletedProcess(command, int(failure == 'returncode'), stderr='controlled failure')
                with self.assertRaises((ValueError, RuntimeError, subprocess.TimeoutExpired)):
                    dashboard.materialize_video_thumbnail(str(source), cache, run)
                self.assertEqual(target.read_bytes(), previous)
                self.assertEqual(source.read_bytes(), b'owned video')
                self.assertEqual(list(cache.iterdir()), [target])

    def test_missing_ffmpeg_is_a_local_dependency_error_not_a_web_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'clip.mp4'
            source.write_bytes(b'owned video')
            with mock.patch.object(previews.subprocess, 'run', side_effect=FileNotFoundError('ffmpeg')), \
                 mock.patch.object(dashboard, 'video_thumbnail_command', side_effect=AssertionError('web fallback')):
                with self.assertRaisesRegex(RuntimeError, 'need ffmpeg'):
                    dashboard.materialize_video_thumbnail(str(source), Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [source])

    def test_cancelled_local_frame_does_not_start_conversion(self):
        with tempfile.TemporaryDirectory() as directory, closing(previews.PreviewProcesses()) as owner:
            root, identity = Path(directory), 'old'
            source = root / 'clip.mp4'
            source.write_bytes(b'owned video')
            owner.keep({identity})
            def extract(command, **kwargs):
                Path(command[-1]).write_bytes(png(20, 10))
                owner.keep({'new'})
                return subprocess.CompletedProcess(command, 0, stderr='')
            with mock.patch.object(owner, 'run', side_effect=extract), \
                 mock.patch.object(dashboard, 'prepare_preview', side_effect=AssertionError('conversion')):
                with self.assertRaises(previews.PreviewCancelled):
                    owner.prepare(identity, dashboard.materialize_image, 'poster:' + str(source), root)
            self.assertFalse(owner._active or owner._jobs)
            self.assertEqual(list(root.iterdir()), [source])

    def test_cancelled_conversion_does_not_publish_a_local_frame(self):
        with tempfile.TemporaryDirectory() as directory, closing(previews.PreviewProcesses()) as owner:
            root = Path(directory)
            source = root / 'clip.mp4'
            source.write_bytes(b'owned video')
            owner.keep({'old'})
            def extract(command, **kwargs):
                Path(command[-1]).write_bytes(png(20, 10))
                return subprocess.CompletedProcess(command, 0, stderr='')
            def convert(original, target, run):
                target.write_bytes(png(20, 10))
                owner.keep({'new'})
            with mock.patch.object(owner, 'run', side_effect=extract), \
                 mock.patch.object(dashboard, 'prepare_preview', side_effect=convert):
                with self.assertRaises(previews.PreviewCancelled):
                    owner.prepare('old', dashboard.materialize_image, 'poster:' + str(source), root)
            self.assertFalse(owner._active or owner._jobs)
            self.assertEqual(list(root.iterdir()), [source])

    def test_web_poster_does_not_probe_a_local_video_path(self):
        def convert(original, target, run):
            shutil.copyfile(original, target)
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(Path, 'is_file', side_effect=AssertionError('local source probe')), \
             mock.patch.object(dashboard.subprocess, 'run', return_value=subprocess.CompletedProcess(
                 [], 0, stdout='{"thumbnail":"https://fixture.invalid/poster.png"}', stderr='')), \
             mock.patch.object(dashboard, 'fetch_image_bytes', return_value=png(20, 10)) as fetch, \
             mock.patch.object(dashboard, 'prepare_local_video_poster', side_effect=AssertionError('local decoder')), \
             mock.patch.object(dashboard, 'prepare_preview', side_effect=convert):
            target = dashboard.materialize_video_thumbnail('https://fixture.invalid/video', Path(directory))
            self.assertEqual(dashboard.png_dimensions(target), (20, 10))
            self.assertEqual(fetch.call_args.args[0], 'https://fixture.invalid/poster.png')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('sips') and os.name == 'posix',
                     'requires ffmpeg, sips and managed POSIX helpers')
class RealLocalPosterTests(unittest.TestCase):
    @staticmethod
    def clip(root, *, size='160x90', sar='1'):
        source = root / (size + '-' + sar.replace('/', '_') + '.mp4')
        subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                        '-f', 'lavfi', '-i', 'testsrc2=size=' + size + ':rate=10',
                        '-vf', 'setsar=' + sar, '-t', '0.1', '-c:v', 'mpeg4', '-an', str(source)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=10)
        return source

    def poster(self, source, cache):
        original = hashlib.sha256(source.read_bytes()).digest()
        with closing(previews.PreviewProcesses()) as owner, \
             mock.patch.object(dashboard, 'video_thumbnail_command', side_effect=AssertionError('web extractor')), \
             mock.patch.object(dashboard, 'fetch_image_bytes', side_effect=AssertionError('HTTP')):
            target = Path(owner.prepare('owned', dashboard.materialize_image, 'poster:' + source.as_uri(), cache))
            self.assertFalse(owner._active or owner._jobs)
        self.assertEqual(hashlib.sha256(source.read_bytes()).digest(), original)
        self.assertEqual(list(cache.iterdir()), [target])
        self.assertLessEqual(target.stat().st_size, previews.MAX_PREVIEW_BYTES)
        return dashboard.png_dimensions(target)

    def test_subsecond_clip_has_a_frame_without_seeking_past_its_end(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, cache = self.clip(root), root / 'cache'
            cache.mkdir()
            self.assertEqual(self.poster(source, cache), (160, 90))

    def test_large_and_anamorphic_clips_preserve_display_aspect_ratio(self):
        for size, sar, expected in (('1920x1080', '1', (1600, 900)),
                                    ('1080x1920', '1', (900, 1600)),
                                    ('160x90', '2', (160, 45)),
                                    ('160x90', '1/2', (80, 90))):
            with self.subTest(size=size, sar=sar), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, cache = self.clip(root, size=size, sar=sar), root / 'cache'
                cache.mkdir()
                self.assertEqual(self.poster(source, cache), expected)

    def test_rotation_metadata_is_applied_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, rotated, cache = self.clip(root), root / 'rotated.mp4', root / 'cache'
            cache.mkdir()
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                            '-display_rotation', '90', '-i', str(source), '-c', 'copy', str(rotated)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=10)
            self.assertEqual(self.poster(rotated, cache), (90, 160))

    def test_real_decoder_honors_pixel_limit_before_preparing_image(self):
        with tempfile.TemporaryDirectory() as directory, closing(previews.PreviewProcesses()) as owner:
            root = Path(directory)
            source, cache = self.clip(root), root / 'cache'
            cache.mkdir()
            with mock.patch.object(previews, 'MAX_SOURCE_PIXELS', 1000), \
                 mock.patch.object(dashboard, 'prepare_preview', side_effect=AssertionError('oversized frame')):
                with self.assertRaises(RuntimeError):
                    owner.prepare('owned', dashboard.materialize_image, 'poster:' + str(source), cache)
            self.assertFalse(owner._active or owner._jobs)
            self.assertFalse(list(cache.iterdir()))

    def test_corrupt_and_audio_only_inputs_fail_without_a_partial_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            invalid, audio, cache = root / 'invalid.mp4', root / 'audio.wav', root / 'cache'
            invalid.write_bytes(b'not a movie')
            cache.mkdir()
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
                            '-f', 'lavfi', '-i', 'anullsrc', '-t', '0.05', str(audio)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=10)
            for source in (invalid, audio):
                with self.subTest(source=source.name), closing(previews.PreviewProcesses()) as owner:
                    with self.assertRaises(RuntimeError):
                        owner.prepare('owned', dashboard.materialize_image, 'poster:' + str(source), cache)
                    self.assertFalse(owner._active or owner._jobs)
                    self.assertFalse(list(cache.iterdir()))

    def test_superseding_local_decoder_stops_its_owned_process_and_cleans_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root, owner, errors, children = Path(directory), previews.PreviewProcesses(), [], []
            source, cache, heartbeat = self.clip(root), root / 'cache', root / 'started.json'
            cache.mkdir()
            native = subprocess.Popen
            def launch(command, **kwargs):
                self.assertEqual(command[0], 'ffmpeg')
                child = native([sys.executable, '-c', pulse(heartbeat, 'local-poster-owned')], **kwargs)
                children.append(child)
                return child
            def execute():
                try:
                    owner.prepare('old', dashboard.materialize_image, 'poster:' + str(source), cache)
                except BaseException as error:
                    errors.append(error)
            thread = threading.Thread(target=execute)
            try:
                owner.keep({'old'})
                with mock.patch.object(previews.subprocess, 'Popen', side_effect=launch):
                    thread.start()
                    wait_for_file(heartbeat)
                    owner.keep({'new'})
                    thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], previews.PreviewCancelled)
                self.assertFalse(owner._active or owner._jobs)
                self.assertFalse(list(cache.iterdir()))
                self.assertEqual(len(children), 1)
                self.assertIsNotNone(children[0].poll())
                self.assertTrue(children[0].stderr.closed)
            finally:
                owner.close()
                thread.join(2)


    def test_local_playlist_cannot_open_a_nested_http_url(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener, \
             closing(previews.PreviewProcesses()) as owner:
            try:
                listener.bind(('127.0.0.1', 0))
            except PermissionError:
                self.skipTest('runner denies an owned loopback listener')
            listener.listen()
            root, errors = Path(directory), []
            playlist, cache = root / 'owned.m3u8', root / 'cache'
            cache.mkdir()
            playlist.write_text('#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n'
                                '#EXTINF:1,\nhttp://127.0.0.1:' + str(listener.getsockname()[1]) +
                                '/owned.ts\n#EXT-X-ENDLIST\n')
            native = owner.run
            def run(command, **kwargs):
                result = native(command, **kwargs)
                errors.append(result.stderr)
                return result
            with mock.patch.object(owner, 'run', side_effect=run):
                with self.assertRaises(RuntimeError):
                    owner.prepare('owned', dashboard.materialize_image, 'poster:' + str(playlist), cache)
            self.assertIn("Protocol 'http' not on whitelist", ''.join(errors))
            listener.setblocking(False)
            try:
                connection, _ = listener.accept()
            except BlockingIOError:
                pass
            else:
                connection.close()
                self.fail('local decoder attempted HTTP')
            self.assertFalse(owner._active or owner._jobs)
            self.assertFalse(list(cache.iterdir()))

    def test_owned_dashboard_prepares_local_poster_once_and_keeps_navigation_working(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, fixture, scrolled = self.clip(root), root / 'posts.json', root / 'scrolled.json'
            fixture.write_text(json.dumps([
                {'title': 'Owned local video', 'video': str(source),
                 'body': '\n'.join('LOCAL_POSTER_SCROLL_' + str(index) for index in range(80))},
                {'title': 'Plain post', 'body': 'LOCAL_POSTER_PLAIN_BODY'},
            ]))
            original = (fixture.read_bytes(), source.read_bytes())
            bootstrap = f'''
import dashboard,json,sys
from pathlib import Path
commands,workers,prepared=[],[],[]
stats={{'scroll':0,'errors':0}}
native_run=dashboard.PreviewProcesses.run
native_init=dashboard.BackgroundWorker.__init__
native_show=dashboard.InlineImage.show
native_draw=dashboard.draw
def run(self,command,**kwargs):
    commands.append(command[0])
    return native_run(self,command,**kwargs)
def initialize(self,*args,**kwargs):
    native_init(self,*args,**kwargs)
    workers.append(self)
def show(self,path,pane):
    prepared.append((path,dashboard.png_dimensions(path)))
    return native_show(self,path,pane)
def draw(*args,**kwargs):
    state=vars(sys._getframe(1).f_locals['self'])
    stats['errors']=max(stats['errors'],len(state['image_errors']))
    stats['scroll']=max(stats['scroll'],state['preview_scroll'])
    if state['focus']=='preview' and state['preview_scroll']>0:
        Path({str(scrolled)!r}).write_text(json.dumps({{'scrolled':True}}))
    return native_draw(*args,**kwargs)
dashboard.PreviewProcesses.run=run
dashboard.BackgroundWorker.__init__=initialize
dashboard.InlineImage.show=show
dashboard.draw=draw
dashboard.main()
for worker in workers:
    for thread in worker.threads:
        thread.join(2)
stats.update(commands=commands,dimensions=[shape for _,shape in prepared],
             previews_removed=bool(prepared) and all(not Path(path).exists() for path,_ in prepared),
             workers_closed=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers))
print('LOCAL_POSTER_METRICS='+json.dumps(stats))
'''
            with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=bootstrap) as terminal:
                terminal.read_until(b'Pane')
                terminal.select_source('json')
                terminal.read_until(b'\x1b_Ga=T', timeout=5)
                terminal.output.clear()
                terminal.write(b'\t\x1b[B')
                terminal.read_until(b'LOCAL_POSTER_PLAIN_BODY')
                terminal.output.clear()
                terminal.write(b'\x1b[A')
                terminal.read_until(b'\x1b_Ga=T')
                terminal.write(b'\x1b[C\x1b[<65;120;18M')
                wait_for_file(scrolled)
                terminal.write(b'q')
                terminal.read_until(b'LOCAL_POSTER_METRICS=')
                self.assertEqual(terminal.wait(), 0)
                stats = json.loads(terminal.output.split(b'LOCAL_POSTER_METRICS=', 1)[1].splitlines()[0])
                self.assertNotIn(b'ResourceWarning', terminal.output)
            self.assertEqual(stats['commands'].count('ffmpeg'), 1)
            self.assertNotIn('yt-dlp', stats['commands'])
            self.assertTrue(all(command in {'ffmpeg', 'sips'} for command in stats['commands']))
            self.assertTrue(stats['dimensions'])
            self.assertTrue(all(shape == [160, 90] for shape in stats['dimensions']))
            self.assertGreater(stats['scroll'], 0)
            self.assertEqual(stats['errors'], 0)
            self.assertTrue(stats['workers_closed'] and stats['previews_removed'])
            self.assertEqual((fixture.read_bytes(), source.read_bytes()), original)


if __name__ == '__main__':
    unittest.main()
