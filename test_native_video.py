"""GPU-window routing and terminal ownership, not native GPU/window proof."""
from contextlib import ExitStack
import curses
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import dashboard
import terminal_video
from test_dashboard import GridWindow, TerminalHarness
from test_video_playback import drain


class NativeCommandTests(unittest.TestCase):
    def test_native_uses_gpu_and_safe_decode_without_terminal_frame_processing(self):
        command = dashboard.video_command('clip.mp4', 'native')
        for option in ('--vo=gpu-next', '--hwdec=auto-safe', '--input-terminal=yes',
                       '--no-config', '--really-quiet', '--osc=yes', '--osd-level=1'):
            self.assertIn(option, command)
        for prefix in ('--vf=', '--vo-kitty-', '--vo-tct-', '--profile=sw-'):
            self.assertFalse(any(option.startswith(prefix) for option in command))
        self.assertFalse(any(option.startswith(('--ao=', '--mute=', '--speed=')) for option in command))

    def test_native_window_size_and_title_are_explicit(self):
        command = dashboard.video_command('clip.mp4', 'native')
        self.assertIn('--autofit=80%x80%', command)
        self.assertIn('--title=Signal Dash video', command)

    def test_path_is_one_argument_and_cannot_be_an_option(self):
        for path in ('--script=not-a-video', '/tmp/clip with spaces.mp4', 'https://example.invalid/v'):
            with self.subTest(path=path):
                command = dashboard.video_command(path, 'native')
                self.assertEqual(command[-2:], ['--', path])

    def test_unknown_renderer_is_not_silently_interpreted_as_tct(self):
        with self.assertRaises(ValueError):
            dashboard.video_command('clip.mp4', 'unknown')

    def test_native_has_no_kitty_adapter_or_additional_controlling_pty(self):
        command = dashboard.video_command('clip.mp4', 'native')
        expected = subprocess.CompletedProcess(command, 0)
        with mock.patch.object(terminal_video.subprocess, 'run', return_value=expected) as run, \
             mock.patch.object(terminal_video.pty, 'openpty') as pty:
            self.assertIs(terminal_video.run_video(command), expected)
        run.assert_called_once_with(command, check=False, stderr=subprocess.DEVNULL)
        pty.assert_not_called()


class NativeHandoffTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='sd-native-handoff-')
        self.addCleanup(self.directory.cleanup)
        self.clip = Path(self.directory.name)/'local clip.mp4'
        self.clip.write_bytes(b'fixture')
        self.window = mock.Mock()
        self.window.getmaxyx.return_value = (40, 180)

    def play(self, *, code=0, error=None):
        with ExitStack() as stack:
            methods = {name: stack.enter_context(mock.patch.object(dashboard.curses, name))
                       for name in ('def_prog_mode', 'reset_prog_mode', 'endwin', 'curs_set')}
            mouse = stack.enter_context(mock.patch.object(dashboard, 'set_terminal_mouse'))
            clear = stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics'))
            stack.enter_context(mock.patch.object(dashboard, 'terminal_pixel_size', return_value=(1800,800)))
            stack.enter_context(mock.patch.object(dashboard.shutil, 'which', return_value='/fixture/mpv'))
            run = stack.enter_context(mock.patch.object(dashboard, 'run_video', side_effect=error,
                                                       return_value=subprocess.CompletedProcess([], code)))
            message = dashboard.play_video(self.window, str(self.clip), 'native')
        return message, run, methods, mouse, clear

    def restored(self, methods, mouse, clear):
        methods['def_prog_mode'].assert_called_once_with()
        methods['reset_prog_mode'].assert_called_once_with()
        methods['endwin'].assert_not_called()
        methods['curs_set'].assert_called_once_with(0)
        self.assertEqual(mouse.call_args_list, [mock.call(False), mock.call(True)])
        self.window.keypad.assert_called_once_with(False)
        self.window.clearok.assert_called_once_with(True)
        self.window.clear.assert_called_once_with()
        clear.assert_called_once_with()

    def test_native_keeps_dashboard_visible_and_restores_modes(self):
        message, run, methods, mouse, clear = self.play()
        self.assertEqual(message, 'Returned from NATIVE playback.')
        self.assertIsNone(run.call_args.args[1], 'native GPU frames must not enter the Kitty relay')
        self.assertEqual(run.call_args.args[0][-1], str(self.clip.resolve()))
        self.restored(methods, mouse, clear)

    def test_native_failure_shows_recovery_and_never_replays_automatically(self):
        message, run, methods, mouse, clear = self.play(code=2)
        self.assertIn('mpv exit 2', message)
        self.assertIn('1 Kitty / 2 TCT, then v to retry.', message)
        self.assertNotIn('Returned from', message)
        run.assert_called_once()
        self.restored(methods, mouse, clear)

    def test_complete_gpu_failure_recovery_is_visible_at_the_minimum_size(self):
        message,*_ = self.play(code=2)
        window = GridWindow(96,12)
        source = {'id':'local','title':'Local media','type':'local'}
        item = {'title':'Local clip','body':'Own video context','video':str(self.clip),'_kind':'local'}
        with mock.patch.object(curses,'ACS_HLINE',0,create=True), \
             mock.patch.object(curses,'ACS_VLINE',0,create=True):
            dashboard.draw(window,[source],0,[item],0,0,message,'items','post',None)
        self.assertIn(message,window.line(10), 'GPU failure hint was truncated by the position counter')

    def test_spawn_failure_and_interrupt_restore_terminal(self):
        for error, marker in ((OSError('failed'), 'Could not launch mpv'),
                              (KeyboardInterrupt(), 'Video stopped.')):
            with self.subTest(error=type(error).__name__):
                self.window.reset_mock()
                message, run, methods, mouse, clear = self.play(error=error)
                self.assertIn(marker, message)
                self.restored(methods, mouse, clear)

    def test_missing_native_file_never_starts_player(self):
        self.clip.unlink()
        with mock.patch.object(dashboard, 'run_video') as run, \
             mock.patch.object(dashboard, 'set_terminal_mouse') as mouse:
            self.assertIn('Video file missing', dashboard.play_video(self.window,str(self.clip),'native'))
        run.assert_not_called()
        mouse.assert_not_called()

    def test_unknown_mode_does_not_take_the_terminal(self):
        with mock.patch.object(dashboard, 'run_video') as run, \
             mock.patch.object(dashboard, 'set_terminal_mouse') as mouse:
            self.assertIn('Unknown video mode', dashboard.play_video(self.window,str(self.clip),'unknown'))
        run.assert_not_called()
        mouse.assert_not_called()

    def test_native_status_and_controls_fit_without_clearing_post_or_sources(self):
        for width, height in ((96,12),(180,40)):
            with self.subTest(size=(width,height)):
                window = GridWindow(width,height)
                window.clearok = lambda flag: None
                window.keypad = lambda flag: None
                window.clear = window.erase
                window.addnstr(4,2,'KEEP_SOURCE',20)
                window.addnstr(4,width-20,'KEEP_POST',19)
                captured = []
                def player(*args,**kwargs):
                    captured.extend(window.line(row) for row in range(height))
                    return subprocess.CompletedProcess([],0)
                with mock.patch.object(dashboard.curses,'def_prog_mode'), \
                     mock.patch.object(dashboard.curses,'reset_prog_mode'), \
                     mock.patch.object(dashboard.curses,'curs_set'), \
                     mock.patch.object(dashboard,'terminal_pixel_size',return_value=(1800,800)), \
                     mock.patch.object(dashboard.shutil,'which',return_value='/fixture/mpv'), \
                     mock.patch.object(dashboard,'clear_terminal_graphics'), \
                     mock.patch.object(dashboard,'set_terminal_mouse'), \
                     mock.patch.object(dashboard,'run_video',side_effect=player):
                    self.assertEqual(dashboard.play_video(window,str(self.clip),'native'),
                                     'Returned from NATIVE playback.')
                self.assertIn('KEEP_SOURCE',captured[4])
                self.assertIn('KEEP_POST',captured[4])
                self.assertIn('Playing in a GPU window',captured[-2])
                self.assertIn('q Stop and return',captured[-1])


class NativeControlRoutingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='sd-native-routing-')
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        clip = root/'not-played.mp4'
        clip.write_bytes(b'fixture')
        self.fixture = root/'items.json'
        self.fixture.write_text(json.dumps([{'title':'VIDEO_MODE_TEST','body':'OWN_VIDEO_BODY','video':str(clip)},
                                             {'title':'AFTER_VIDEO','body':'OWN_NEXT_BODY'}]))

    def route(self, keys, expected):
        bootstrap = (
            'import subprocess,json,dashboard\n'
            'def run(command,pane=None,**kwargs):\n'
            '    mode=next(arg for arg in command if arg.startswith("--vo="))\n'
            '    print("OWN_PLAYER_MODE="+mode,flush=True)\n'
            '    return subprocess.CompletedProcess(command,0)\n'
            'dashboard.run_video=run\n'
            'dashboard.main()\n'
        )
        with TerminalHarness('--json',str(self.fixture),'--cache',':memory:',bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_VIDEO_BODY')
            terminal.select_source('json')
            terminal.write(b'\t'+keys)
            terminal.read_until(b'OWN_PLAYER_MODE=--vo='+expected.encode())
            terminal.read_until(b'Returned from ')
            terminal.write(b'\x1b[<65;45;10M\x1b[B')
            terminal.read_until(b'OWN_NEXT_BODY')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(),0)
            self.assertNotIn(b'Traceback',terminal.output)
            self.assertNotIn(b'ResourceWarning',terminal.output)
            modes = re.findall(rb'OWN_PLAYER_MODE=--vo=([^\r\n]+)',terminal.output)
            self.assertEqual(modes,[expected.encode()])

    def test_three_then_enter_selects_native_explicitly(self):
        self.route(b'3\r','gpu-next')

    def test_three_then_v_selects_native_explicitly(self):
        self.route(b'3v','gpu-next')

    def test_existing_inline_default_is_unchanged(self):
        self.route(b'v','kitty')

    def test_uppercase_v_opens_gpu_without_selecting_the_renderer_first(self):
        self.route(b'V','gpu-next')

    def test_direct_tct_shortcut_is_unchanged(self):
        self.route(b'2v','tct')

    def test_t_cycles_through_all_modes_and_back(self):
        for keys,expected in ((b'tv','tct'),(b'ttv','gpu-next'),(b'tttv','kitty'),(b'3tv','kitty')):
            with self.subTest(keys=keys):
                self.route(keys,expected)

    def test_help_explains_the_explicit_window_mode_and_return(self):
        text = '\n'.join(dashboard.help_lines('native'))
        for marker in ('1 / 2 / 3','GPU window','q closes and returns'):
            self.assertIn(marker,text)


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg'), 'requires real mpv and ffmpeg')
class NativeHeadlessPlayerTests(unittest.TestCase):
    """Exercise real player/input with null video; never open a native window."""
    def test_real_mpv_native_command_controls_without_terminal_raster(self):
        with tempfile.TemporaryDirectory(prefix='sd-ng-',dir='/tmp') as directory:
            root = Path(directory)
            clip,fixture,ipc = root/'video.mkv',root/'items.json',root/'player.sock'
            subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi',
                            '-i','testsrc2=size=160x90:rate=30','-t','12','-c:v','ffv1','-an',str(clip)],
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=15)
            fixture.write_text(json.dumps([{'title':'NATIVE_CONTROL','body':'OWN_NATIVE_BODY','video':str(clip)},
                                           {'title':'AFTER_NATIVE','body':'OWN_AFTER_NATIVE'}]))
            # The test override discards decoded video and audio. It verifies
            # keyboard/child/mode ownership, not gpu-next, pixels, FPS or sound.
            overrides = ['--vo=null','--ao=null','--input-ipc-server='+str(ipc),
                         '--config-dir='+directory]
            bootstrap = (
                'import os,fcntl,termios; os.setsid(); fcntl.ioctl(0,termios.TIOCSCTTY,0)\n'
                'import dashboard\n'
                'original_run=dashboard.run_video\n'
                'def run(command,*args,**kwargs):\n'
                f'    command=command[:1]+{overrides!r}+[arg for arg in command[1:] if not arg.startswith("--vo=")]\n'
                '    result=original_run(command,*args,**kwargs)\n'
                '    print("VIDEO_PLAYER_EXIT="+str(result.returncode),flush=True)\n'
                '    return result\n'
                'dashboard.run_video=run\n'
                'dashboard.main()\n'
            )
            with TerminalHarness('--json',str(fixture),'--cache',':memory:',bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_NATIVE_BODY')
                terminal.select_source('json')
                terminal.write(b'\t3v')
                terminal.read_until(b'Playing in a GPU window')
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(2)
                    deadline = time.monotonic()+4
                    while not ipc.exists():
                        self.assertLess(time.monotonic(),deadline,
                                        'mpv did not open its owned test socket: '+
                                        repr(bytes(terminal.output[-4000:])))
                        drain(terminal,.02)
                    client.connect(str(ipc))
                    with client.makefile('rb') as replies:
                        def property_value(name):
                            client.sendall(json.dumps({'command':['get_property',name],'request_id':17}).encode()+b'\n')
                            for _ in range(100):
                                reply=json.loads(replies.readline())
                                if reply.get('request_id')==17:
                                    self.assertEqual(reply.get('error'),'success')
                                    return reply['data']
                            self.fail('mpv did not answer the owned control probe')
                        terminal.write(b' ')
                        drain(terminal,.15)
                        self.assertTrue(property_value('pause'))
                        before=property_value('time-pos')
                        terminal.write(b'\x1b[')
                        drain(terminal,.01)
                        terminal.write(b'C')
                        drain(terminal,.15)
                        self.assertGreater(property_value('time-pos'),before+4)
                        terminal.write(b' ')
                        drain(terminal,.15)
                        self.assertFalse(property_value('pause'))
                started=time.monotonic()
                terminal.write(b'q')
                terminal.read_until(b'VIDEO_PLAYER_EXIT=0',timeout=2)
                terminal.read_until(b'Returned from NATIVE playback.')
                self.assertLess(time.monotonic()-started,2)
                self.assertNotIn(b'\x1b_Ga=T,f=24',terminal.output)
                terminal.write(b'\x1b[<65;45;10M\x1b[<0;45;5M')
                terminal.read_until(b'OWN_AFTER_NATIVE')
                terminal.write(b'q')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
                self.assertNotIn(b'ResourceWarning',terminal.output)


if __name__ == '__main__':
    unittest.main()
