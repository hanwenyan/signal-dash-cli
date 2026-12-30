"""Local player failures and terminal handoff; no private media/accounts."""
from contextlib import ExitStack
import base64
import curses
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import zlib
from unittest import mock

import dashboard
from test_dashboard import GridWindow, TerminalHarness


class VideoCommandTests(unittest.TestCase):
    def test_kitty_caps_known_rate_without_upconverting_and_unknown_rate_falls_back(self):
        command = dashboard.video_command('clip.mp4', 'kitty')
        self.assertNotIn('--vf=fps=30', command)
        self.assertIn("--vf=lavfi=[fps=fps='if(gt(source_fps,0),min(30,source_fps),30)']", command)
        self.assertFalse(any(arg.startswith('--vf=') for arg in dashboard.video_command('clip.mp4', 'tct')))

    def test_kitty_coordinates_are_one_based(self):
        pane = dashboard.MediaPane(73, 7, 180, 40, 1040, 800, 52, 16)
        command = dashboard.video_command('clip.mp4', 'kitty', pane)
        self.assertIn('--vo-kitty-left=74', command)
        self.assertIn('--vo-kitty-top=8', command)
        self.assertIn('--vo-kitty-width=640', command)
        self.assertIn('--vo-kitty-height=360', command)
        self.assertIn('--vo-kitty-alt-screen=no', command)
        self.assertIn('--vo-kitty-config-clear=no', command)

    def test_both_renderers_suppress_interleaved_status_and_osd(self):
        for renderer in ('kitty', 'tct'):
            with self.subTest(renderer=renderer):
                command = dashboard.video_command('clip.mp4', renderer)
                for flag in ('--no-config', '--really-quiet', '--osc=no', '--osd-level=0'):
                    self.assertIn(flag, command)

    def test_input_cannot_be_interpreted_as_a_player_option(self):
        command = dashboard.video_command('--script=not-a-file', 'kitty')
        self.assertEqual(command[-2:], ['--', '--script=not-a-file'])

    def test_raster_does_not_exceed_a_small_pane_or_grow_with_retina_pixels(self):
        for width, height in ((160, 90), (1060, 720), (2120, 1440), (9000, 6000)):
            with self.subTest(width=width, height=height):
                pane = dashboard.MediaPane(73, 3, 180, 40, width, height, 106, 36)
                command = dashboard.video_command('clip.mp4', 'kitty', pane)
                self.assertIn(f'--vo-kitty-width={min(width, 640)}', command)
                self.assertIn(f'--vo-kitty-height={min(height, 360)}', command)


class VideoHandoffTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-video-test-')
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'clip with spaces.mp4'
        self.path.write_bytes(b'fixture')
        self.window = mock.Mock()
        self.window.getmaxyx.return_value = (40, 180)

    def play(self, renderer='kitty', *, code=0, error=None, size=None):
        if size:
            self.window.getmaxyx.return_value = size
        with ExitStack() as stack:
            methods = {name: stack.enter_context(mock.patch.object(dashboard.curses, name))
                       for name in ('def_prog_mode', 'reset_prog_mode', 'endwin', 'curs_set')}
            mouse = stack.enter_context(mock.patch.object(dashboard, 'set_terminal_mouse'))
            clear = stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
            stack.enter_context(mock.patch.object(dashboard, 'terminal_pixel_size', return_value=(1800, 800)))
            stack.enter_context(mock.patch.object(dashboard.shutil, 'which', return_value='/fixture/mpv'))
            run = stack.enter_context(mock.patch.object(
                dashboard, 'run_video', side_effect=error,
                return_value=subprocess.CompletedProcess([], code),
            ))
            message = dashboard.play_video(self.window, str(self.path), renderer)
        return message, run, methods, mouse, clear

    def assert_restored(self, methods, mouse, clear):
        methods['def_prog_mode'].assert_called_once_with()
        methods['reset_prog_mode'].assert_called_once_with()
        methods['curs_set'].assert_called_once_with(0)
        self.assertEqual(mouse.call_args_list, [mock.call(False), mock.call(True)])
        self.window.keypad.assert_called_once_with(False)
        self.window.clearok.assert_called_once_with(True)
        self.window.clear.assert_called_once_with()
        clear.assert_called_once_with()

    def test_missing_file_does_not_launch_or_take_over_terminal(self):
        self.path.unlink()
        with mock.patch.object(dashboard, 'run_video') as run, \
             mock.patch.object(dashboard, 'set_terminal_mouse') as mouse:
            message = dashboard.play_video(self.window, str(self.path), 'kitty')
        self.assertIn('Video file missing', message)
        run.assert_not_called()
        mouse.assert_not_called()

    def test_directory_is_not_a_local_video(self):
        with mock.patch.object(dashboard, 'run_video') as run:
            message = dashboard.play_video(self.window, self.directory.name, 'kitty')
        self.assertIn('Video file missing', message)
        run.assert_not_called()

    def test_malformed_video_url_does_not_crash(self):
        with mock.patch.object(dashboard, 'run_video') as run:
            message = dashboard.play_video(self.window, 'http://[invalid', 'kitty')
        self.assertIn('invalid or inaccessible', message)
        run.assert_not_called()

    def test_remote_file_uri_is_not_treated_as_a_local_path(self):
        with mock.patch.object(dashboard, 'run_video') as run:
            message = dashboard.play_video(self.window, 'file://server/clip.mp4', 'kitty')
        self.assertIn('not a remote file server', message)
        run.assert_not_called()

    def test_file_uri_with_encoded_spaces_is_resolved(self):
        with mock.patch.object(dashboard.curses, 'def_prog_mode'), \
             mock.patch.object(dashboard.curses, 'reset_prog_mode'), \
             mock.patch.object(dashboard.curses, 'curs_set'), \
             mock.patch.object(dashboard, 'terminal_pixel_size', return_value=(1800, 800)), \
             mock.patch.object(dashboard.shutil, 'which', return_value='/fixture/mpv'), \
             mock.patch.object(dashboard, 'clear_terminal_graphics'), \
             mock.patch.object(dashboard, 'set_terminal_mouse'), \
             mock.patch.object(dashboard, 'run_video', return_value=subprocess.CompletedProcess([], 0)) as run:
            message = dashboard.play_video(self.window, self.path.as_uri(), 'kitty')
        self.assertEqual(message, 'Returned from KITTY playback.')
        self.assertEqual(run.call_args.args[0][-1], str(self.path.resolve()))

    def test_missing_player_has_an_actionable_message(self):
        with mock.patch.object(dashboard.shutil, 'which', return_value=None), \
             mock.patch.object(dashboard, 'run_video') as run:
            message = dashboard.play_video(self.window, str(self.path), 'kitty')
        self.assertIn('brew install mpv', message)
        run.assert_not_called()

    def test_kitty_success_restores_mouse_cursor_and_curses(self):
        message, run, methods, mouse, clear = self.play()
        self.assertEqual(message, 'Returned from KITTY playback.')
        self.assertEqual(run.call_args.args[0][-1], str(self.path.resolve()))
        pane = run.call_args.args[1]
        self.assertEqual((pane.left, pane.top, pane.display_cols, pane.display_rows), (90, 3, 89, 35))
        self.assertEqual(run.call_args.kwargs, {})
        methods['endwin'].assert_not_called()
        self.assert_restored(methods, mouse, clear)

    def test_tct_success_restores_the_same_terminal_modes(self):
        message, _, methods, mouse, clear = self.play('tct')
        self.assertEqual(message, 'Returned from TCT playback.')
        methods['endwin'].assert_called_once_with()
        self.assert_restored(methods, mouse, clear)

    def test_video_placement_never_overlaps_the_status_or_controls(self):
        for height, width in ((12, 96), (24, 96), (40, 180)):
            with self.subTest(height=height, width=width):
                # Reset call histories because play() shares this mock window.
                self.window.reset_mock()
                _, run, _, _, _ = self.play(size=(height, width))
                pane = run.call_args.args[1]
                self.assertEqual(pane.top + pane.display_rows, height - 2)
                self.assertLessEqual(pane.left + pane.display_cols, width - 1)

    def test_nonzero_exit_is_not_a_success_message(self):
        message, _, methods, mouse, clear = self.play(code=2)
        self.assertNotIn('Returned from', message)
        self.assertIn('mpv exit 2', message)
        self.assertIn('Press V for a GPU window', message)
        self.assert_restored(methods, mouse, clear)

    def test_tct_failure_does_not_recommend_tct_again(self):
        message, _, methods, mouse, clear = self.play('tct', code=3)
        self.assertNotIn('Press 2', message)
        self.assertIn('playable video', message)
        self.assert_restored(methods, mouse, clear)

    def test_spawn_error_does_not_crash_the_dashboard(self):
        message, _, methods, mouse, clear = self.play(error=OSError('launch failed'))
        self.assertIn('Could not launch mpv', message)
        self.assert_restored(methods, mouse, clear)

    def test_incompatible_protocol_has_a_retry_message_and_restores_terminal(self):
        message, _, methods, mouse, clear = self.play(error=dashboard.VideoOutputError('unsupported'))
        self.assertIn('Press V for a GPU window', message)
        self.assert_restored(methods, mouse, clear)

    def test_interruption_restores_the_dashboard(self):
        message, _, methods, mouse, clear = self.play(error=KeyboardInterrupt())
        self.assertEqual(message, 'Video stopped.')
        self.assert_restored(methods, mouse, clear)

    def test_resize_error_has_a_retry_message_and_restores_terminal(self):
        self.window.addnstr.side_effect = curses.error('resized')
        message, run, methods, mouse, clear = self.play()
        self.assertIn('press v to retry', message)
        run.assert_not_called()
        self.assert_restored(methods, mouse, clear)

    def test_undersized_terminal_does_not_launch(self):
        message, run, methods, mouse, _ = self.play(size=(dashboard.MIN_ROWS - 1, 80))
        self.assertIn('Resize', message)
        run.assert_not_called()
        methods['def_prog_mode'].assert_not_called()
        mouse.assert_not_called()

    def test_cursor_capability_failure_does_not_skip_mouse_restoration(self):
        with mock.patch.object(dashboard.curses, 'curs_set', side_effect=curses.error('unsupported')):
            # The inner helper overrides curs_set, so exercise the actual path.
            with mock.patch.object(dashboard.curses, 'def_prog_mode'), \
                 mock.patch.object(dashboard.curses, 'reset_prog_mode'), \
                 mock.patch.object(dashboard, 'terminal_pixel_size', return_value=(1800, 800)), \
                 mock.patch.object(dashboard.shutil, 'which', return_value='/fixture/mpv'), \
                 mock.patch.object(dashboard, 'clear_terminal_graphics'), \
                 mock.patch.object(dashboard, 'set_terminal_mouse') as mouse, \
                 mock.patch.object(dashboard, 'run_video', return_value=subprocess.CompletedProcess([], 0)):
                message = dashboard.play_video(self.window, str(self.path), 'kitty')
        self.assertEqual(message, 'Returned from KITTY playback.')
        self.assertEqual(mouse.call_args_list, [mock.call(False), mock.call(True)])

    def test_reader_text_is_cleared_before_playback_but_item_list_is_preserved(self):
        window = GridWindow(180, 40)
        window.clearok = lambda flag: None
        window.keypad = lambda flag: None
        window.clear = window.erase
        window.addnstr(8, 90, 'OLD_ARTICLE_BODY', 50)
        window.addnstr(8, 30, 'KEEP_ITEM_LIST', 30)
        window.addnstr(38, 1, 'OLD_STATUS_MESSAGE_THAT_IS_LONGER_THAN_THE_NEW_ONE', 100)
        captured = []
        def player(*args, **kwargs):
            captured.extend(window.line(row) for row in range(40))
            return subprocess.CompletedProcess([], 0)
        with mock.patch.object(dashboard.curses, 'def_prog_mode'), \
             mock.patch.object(dashboard.curses, 'reset_prog_mode'), \
             mock.patch.object(dashboard.curses, 'curs_set'), \
             mock.patch.object(dashboard, 'terminal_pixel_size', return_value=(1800, 800)), \
             mock.patch.object(dashboard.shutil, 'which', return_value='/fixture/mpv'), \
             mock.patch.object(dashboard, 'clear_terminal_graphics'), \
             mock.patch.object(dashboard, 'set_terminal_mouse'), \
             mock.patch.object(dashboard, 'run_video', side_effect=player):
            self.assertEqual(dashboard.play_video(window, str(self.path), 'kitty'), 'Returned from KITTY playback.')
        self.assertIn('KEEP_ITEM_LIST', captured[8])
        self.assertTrue(all(not line[89:179].strip() for line in captured[2:38]))
        self.assertNotIn('OLD_STATUS', captured[38])
        self.assertIn('Space Pause/Resume', captured[39])


def drain(terminal, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ready, _, _ = select.select([terminal.master], [], [], min(.03, max(0, deadline-time.monotonic())))
        if ready:
            try:
                terminal.output.extend(os.read(terminal.master, 65536))
            except OSError:
                return


def video_bootstrap(ipc=None):
    # This is an owned controlling PTY, not native Ghostty. mpv reads /dev/tty
    # on macOS; an ordinary output-only PTY cannot prove keyboard controls.
    options = ['--ao=null'] + (['--input-ipc-server=' + str(ipc)] if ipc else [])
    return (
        'import os,fcntl,termios; os.setsid(); fcntl.ioctl(0,termios.TIOCSCTTY,0)\n'
        'import dashboard\n'
        'original_run=dashboard.run_video\n'
        'def run(command,*args,**kwargs):\n'
        '    if command[0]=="mpv":\n'
        f'        command=command[:1]+{options!r}+command[1:]\n'
        '    result=original_run(command,*args,**kwargs)\n'
        '    if command[0]=="mpv":\n'
        '        print("VIDEO_PLAYER_EXIT="+str(result.returncode),flush=True)\n'
        '    return result\n'
        'dashboard.run_video=run\n'
        'dashboard.main()\n'
    )


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg') and os.name == 'posix',
                     'requires mpv, ffmpeg and managed POSIX pipes')
class KittyFrameBudgetTests(unittest.TestCase):
    """Actual packet cadence, not native Ghostty paint or playback FPS."""
    def check_rate(self, rate, max_updates):
        from contextlib import closing
        with tempfile.TemporaryDirectory(prefix='signal-dash-frame-budget-') as directory:
            clip = Path(directory)/'rate.mkv'
            subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi',
                            '-i','testsrc2=size=160x90:rate='+rate,'-t','2','-c:v','ffv1','-an',str(clip)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=10)
            pane = dashboard.MediaPane(73,3,180,40,160,90,106,36)
            command = dashboard.video_command(str(clip),'kitty',pane)
            boundary = command.index('--')
            # Only test geometry/rate: audio is discarded, defaults are isolated
            # in an owned directory, and binary raster data stays in bounded pipes.
            command = command[:boundary]+['--ao=null','--length=1','--input-terminal=no',
                                           '--config-dir='+directory]+command[boundary:]
            with closing(dashboard.PreviewProcesses()) as owner:
                result = owner.run(command,text=False,timeout=5,max_stdout_bytes=8*1024*1024)
            self.assertEqual(result.returncode,0)
            frames = re.findall(rb'\x1b_Ga=T,f=24,s=(\d+),v=(\d+)',result.stdout)
            self.assertTrue(frames,'no actual raster frames')
            # The VO can resend a frame on redraw; allow two extra updates.
            self.assertLessEqual(len(frames),max_updates)
            self.assertEqual({tuple(map(int,frame)) for frame in frames},{(160,90)})
            self.assertFalse(owner._active or owner._jobs)

    def test_15_fps_clip_is_not_duplicated_to_30(self):
        self.check_rate('15',18)

    def test_fractional_film_rate_is_not_duplicated_to_30(self):
        self.check_rate('24000/1001',26)

    def test_30_fps_clip_keeps_the_existing_cadence(self):
        self.check_rate('30',33)

    def test_60_fps_clip_stays_capped(self):
        self.check_rate('60',33)

    def test_actual_retina_packets_are_capped_and_keep_the_full_pane_placement(self):
        from terminal_video import run_video
        with tempfile.TemporaryDirectory(prefix='signal-dash-large-frame-') as directory:
            clip = Path(directory)/'large.mkv'
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
                            '-i', 'testsrc2=size=1280x720:rate=30', '-t', '0.2', '-c:v', 'ffv1', '-an', str(clip)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=10)
            pane = dashboard.MediaPane(73, 3, 180, 40, 2120, 1440, 106, 36)
            command = dashboard.video_command(str(clip), 'kitty', pane)
            boundary = command.index('--')
            command = command[:boundary] + ['--ao=null', '--frames=1', '--untimed', '--input-terminal=no',
                                           '--config-dir=' + directory] + command[boundary:]
            with tempfile.TemporaryFile() as output:
                self.assertEqual(run_video(command, pane, output_fd=output.fileno()).returncode, 0)
                output.seek(0)
                raw = output.read(3 * 1024 * 1024)
                self.assertEqual(output.read(1), b'', 'unbounded full-resolution frames')
            frames = re.findall(rb'\x1b_Ga=T,f=24,s=(\d+),v=(\d+)([^;]*);', raw)
            self.assertTrue(frames)
            self.assertEqual({(int(w), int(h)) for w, h, _ in frames}, {(640, 360)})
            self.assertTrue(all(b',c=106' in fields and b',r=' not in fields for _, _, fields in frames))
            self.assertLess(len(raw) / len(frames), 930000)
            # Every real RGB frame must remain a complete chunked APC. This
            # catches the earlier regression where base64 leaked into text.
            packets = re.findall(rb'\x1b_G([^;]*);(.*?)\x1b\\', raw, re.DOTALL)
            parts, completed = [], 0
            for header, payload in packets:
                fields = dict(field.split(b'=', 1) for field in header.split(b','))
                if fields.get(b'a') == b'T':
                    self.assertFalse(parts, 'a new frame interrupted the previous upload')
                    initial_fields = fields
                    parts = [payload]
                elif b'm' in fields:
                    self.assertTrue(parts, 'continuation without a frame header')
                    parts.append(payload)
                if parts and fields.get(b'm', b'0') == b'0':
                    decoded = base64.b64decode(b''.join(parts), validate=True)
                    if initial_fields.get(b'o') == b'z':
                        decoded = zlib.decompress(decoded)
                    self.assertEqual(len(decoded), 640 * 360 * 3)
                    completed += 1
                    parts = []
            self.assertFalse(parts, 'incomplete final upload')
            self.assertEqual(completed, len(frames))
            outside = re.sub(rb'\x1b_G[^;]*;.*?\x1b\\', b'', raw, flags=re.DOTALL)
            self.assertIsNone(re.search(rb'[A-Za-z0-9+/=]{200}', outside), 'raster data escaped into plain terminal text')


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg') and hasattr(__import__('termios'), 'TIOCSCTTY'),
                     'requires mpv, ffmpeg and a POSIX controlling PTY')
class RealLocalVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix='signal-dash-local-playback-')
        cls.addClassCleanup(cls.directory.cleanup)
        root = Path(cls.directory.name)
        cls.clip = root / 'local clip.mkv'
        subprocess.run([
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi',
            '-i', 'testsrc2=size=160x90:rate=30', '-t', '6', '-c:v', 'ffv1', '-an', str(cls.clip),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=15)
        cls.fixture = root / 'posts.json'
        cls.fixture.write_text(json.dumps([
            {'title': 'LOCAL_VIDEO_TEST', 'body': 'LOCAL_VIDEO_BODY', 'video': str(cls.clip)},
            {'title': 'AFTER_VIDEO_TEST', 'body': 'AFTER_VIDEO_BODY'},
        ]))
        cls.outputs = subprocess.run(['mpv', '--no-config', '--vo=help'],
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5).stdout

    def check_pause(self, terminal, ipc, marker):
        # A marker can arrive partway through a frame. Check the real player
        # state as well as the pixels, allowing the queued frame to drain.
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            client.connect(str(ipc))
            with client.makefile('rb') as replies:
                def paused():
                    client.sendall(b'{"command":["get_property","pause"],"request_id":73}\n')
                    for _ in range(100):
                        reply = json.loads(replies.readline())
                        if reply.get('request_id') == 73:
                            self.assertEqual(reply.get('error'), 'success')
                            return reply['data']
                    self.fail('No pause state from the local player')

                terminal.write(b' ')
                deadline = time.monotonic() + 1.5
                while True:
                    drain(terminal, .04)
                    self.assertLess(time.monotonic(), deadline, 'Space did not pause frames')
                    if not paused():
                        continue
                    count = terminal.output.count(marker)
                    drain(terminal, .2)
                    if count == terminal.output.count(marker):
                        self.assertTrue(paused())
                        break

                terminal.write(b' ')
                deadline = time.monotonic() + 1.5
                while True:
                    drain(terminal, .04)
                    self.assertLess(time.monotonic(), deadline, 'Space did not resume frames')
                    if terminal.output.count(marker) > count and not paused():
                        break

    def smoke(self, renderer, *, pause=False, trigger=b'\r'):
        if renderer.encode() not in self.outputs:
            self.skipTest(f'installed mpv lacks {renderer}')
        ipc = None
        if pause:
            # Keep the Unix socket short enough for macOS.
            directory = tempfile.TemporaryDirectory(prefix='sd-v-', dir='/tmp')
            self.addCleanup(directory.cleanup)
            ipc = Path(directory.name) / 'player.sock'
        with TerminalHarness('--json', str(self.fixture), '--cache', ':memory:', bootstrap=video_bootstrap(ipc)) as terminal:
            terminal.read_until(b'LOCAL_VIDEO_BODY')
            terminal.select_source('json')
            terminal.write(b'\t' + (b'1' if renderer == 'kitty' else b'2') + trigger)
            frame_marker = b'\x1b_Ga=T,f=24' if renderer == 'kitty' else b'48;2'
            terminal.read_until(frame_marker, timeout=5)
            if pause:
                self.check_pause(terminal, ipc, frame_marker)
            stop = time.monotonic()
            terminal.write(b'q')
            terminal.read_until(b'VIDEO_PLAYER_EXIT=0', timeout=2)
            terminal.read_until(f'Returned from {renderer.upper()} playback.'.encode())
            self.assertLess(time.monotonic() - stop, 2, 'q waited for the movie to end')
            after = terminal.output.split(b'VIDEO_PLAYER_EXIT=0', 1)[1]
            self.assertIn(b'\x1b[?1000h', after)
            self.assertIn(b'\x1b[?1006h', after)
            if renderer == 'tct':
                self.assertIn(b'\x1b[?1049h', after, 'TCT did not restore the dashboard alternate screen')
            terminal.write(b'\x1b[<65;45;10M\x1b[<0;45;5M')
            terminal.read_until(b'AFTER_VIDEO_BODY')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)
            self.assertNotIn(b'Traceback', terminal.output)
            self.assertNotIn(b'ResourceWarning', terminal.output)
            if renderer == 'kitty':
                origin = re.search(rb'\x1b\[(\d+);(\d+)[Hf]\x1b_Ga=T,f=24,s=(\d+),v=(\d+)([^;]*);', terminal.output)
                self.assertIsNotNone(origin)
                top, left, width, height = map(int, origin.groups()[:4])
                self.assertEqual((top, left), (4, 91))
                self.assertLess(abs(width / height - 16/9), .02)
                self.assertLessEqual(width, 640)
                self.assertLessEqual(height, 360)
                self.assertIn(b',c=89', origin.group(5))
                self.assertNotIn(b',r=', origin.group(5))

    def test_kitty_enter_starts_and_space_and_q_work(self):
        self.smoke('kitty', pause=True)

    def test_tct_enter_starts_and_q_returns(self):
        self.smoke('tct', pause=True)

    def test_v_starts_local_video_directly(self):
        self.smoke('kitty', trigger=b'v')

    def test_fragmented_arrows_seek_both_directions_while_paused(self):
        # macOS Unix-domain socket paths have a small length limit; the system
        # default temporary directory can already consume most of that limit.
        ipc_directory = tempfile.TemporaryDirectory(prefix='sd-v-', dir='/tmp')
        self.addCleanup(ipc_directory.cleanup)
        ipc = Path(ipc_directory.name)/'player.sock'
        with TerminalHarness('--json', str(self.fixture), '--cache', ':memory:', bootstrap=video_bootstrap(ipc)) as terminal:
            terminal.read_until(b'LOCAL_VIDEO_BODY')
            terminal.select_source('json')
            terminal.write(b'\t1\r')
            terminal.read_until(b'\x1b_Ga=T,f=24', timeout=5)
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(1)
                client.connect(str(ipc))
                with client.makefile('rb') as replies:
                    def position():
                        client.sendall(b'{"command":["get_property","time-pos"],"request_id":71}\n')
                        for _ in range(100):
                            reply = json.loads(replies.readline())
                            if reply.get('request_id') == 71:
                                self.assertEqual(reply.get('error'), 'success')
                                return reply['data']
                        self.fail('mpv did not answer the owned seek probe')
                    terminal.write(b' ')
                    drain(terminal, .2)
                    before = position()
                    terminal.write(b'\x1b[')
                    drain(terminal, .01)
                    terminal.write(b'C')
                    drain(terminal, .15)
                    ahead = position()
                    self.assertGreater(ahead, before + 4, 'right arrow did not seek forward')
                    terminal.write(b'\x1b[')
                    drain(terminal, .01)
                    terminal.write(b'D')
                    drain(terminal, .15)
                    behind = position()
                    self.assertLess(behind, ahead - 4, 'left arrow did not seek backward')
            terminal.write(b'q')
            terminal.read_until(b'VIDEO_PLAYER_EXIT=0', timeout=2)
            terminal.read_until(b'Returned from KITTY playback.')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)

    def test_cached_local_path_is_updated_before_enter_without_a_manual_refresh(self):
        root = Path(self.directory.name)
        cache = root/'local-startup.sqlite3'
        old = {'id':'local','title':'Local video','type':'local',
               'video':str(root/'missing-old.mkv'),'body':'STALE_LOCAL_BODY'}
        from contextlib import closing
        with closing(dashboard.open_cache(cache)) as connection:
            dashboard.commit_source_refresh(connection,old,dashboard.SourceRefresh(dashboard.source_items(old)))
        config = root/'local-startup.toml'
        config.write_text('[[sources]]\nid="local"\ntitle="Local video"\ntype="local"\n'
                          'video='+json.dumps(str(self.clip))+'\nbody="CURRENT_LOCAL_BODY"\n')
        with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=video_bootstrap()) as terminal:
            terminal.read_until(b'Cached content ready.')
            terminal.select_source('local')
            terminal.read_until(b'CURRENT_LOCAL_BODY')
            terminal.write(b'\t1\r')
            terminal.read_until(b'\x1b_Ga=T,f=24',timeout=5)
            terminal.write(b'q')
            terminal.read_until(b'VIDEO_PLAYER_EXIT=0',timeout=2)
            terminal.read_until(b'Returned from KITTY playback.')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(),0)
            self.assertNotIn(b'Video file missing.',terminal.output)
            self.assertNotIn(b'Traceback',terminal.output)
            self.assertNotIn(b'ResourceWarning',terminal.output)
        with closing(dashboard.open_cache(cache)) as connection:
            rows = dashboard.cached_items(connection,'local')
            self.assertEqual(len(rows),1)
            self.assertEqual(rows[0]['video'],str(self.clip))
            self.assertEqual(rows[0]['body'],'CURRENT_LOCAL_BODY')

    def test_corrupt_local_file_returns_a_visible_error(self):
        invalid = Path(self.directory.name) / 'invalid.mp4'
        invalid.write_bytes(b'not a video')
        fixture = Path(self.directory.name) / 'invalid.json'
        fixture.write_text(json.dumps([{'title': 'INVALID_VIDEO', 'body': 'INVALID_BODY', 'video': str(invalid)}]))
        with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=video_bootstrap()) as terminal:
            terminal.read_until(b'INVALID_BODY')
            terminal.select_source('json')
            terminal.write(b'\t\r')
            terminal.read_until(b'Video did not start or failed (mpv exit 2).', timeout=5)
            self.assertNotIn(b'Returned from KITTY playback.', terminal.output)
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)

    def test_missing_local_file_has_a_visible_error_without_starting_mpv(self):
        fixture = Path(self.directory.name) / 'missing.json'
        fixture.write_text(json.dumps([{'title': 'MISSING_VIDEO', 'body': 'MISSING_BODY',
                                       'video': str(Path(self.directory.name) / 'missing.mp4')}]))
        with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=video_bootstrap()) as terminal:
            terminal.read_until(b'MISSING_BODY')
            terminal.select_source('json')
            terminal.write(b'\t\r')
            terminal.read_until(b'Video file missing.', timeout=5)
            self.assertNotIn(b'VIDEO_PLAYER_EXIT=', terminal.output)
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)

    def test_double_click_propagates_the_player_failure_message(self):
        invalid = Path(self.directory.name) / 'double-click-invalid.mp4'
        invalid.write_bytes(b'not a video')
        fixture = Path(self.directory.name) / 'double-click.json'
        fixture.write_text(json.dumps([{'title': 'DOUBLE_CLICK_VIDEO', 'body': 'DOUBLE_CLICK_BODY', 'video': str(invalid)}]))
        with TerminalHarness('--json', str(fixture), '--cache', ':memory:', bootstrap=video_bootstrap()) as terminal:
            terminal.read_until(b'DOUBLE_CLICK_BODY')
            terminal.select_source('json')
            terminal.write(b'\x1b[<0;45;3M' * 2)
            terminal.read_until(b'Video did not start or failed (mpv exit 2).', timeout=5)
            terminal.write(b'q')
            self.assertEqual(terminal.wait(), 0)


if __name__ == '__main__':
    unittest.main()
