"""Complete-frame backpressure and real-player controls, not native paint/FPS."""
import base64
import curses
from contextlib import closing
import fcntl
import itertools
import json
import os
from pathlib import Path
import re
import select
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

import dashboard
import terminal_video as video
from test_dashboard import TerminalHarness
from test_video_playback import video_bootstrap
import test_video_playback as playback


START,END=b'\x1b_G',b'\x1b\\'


def frame(number=1, *, prefix=b'', width=160, height=90, raw=None):
    raw=bytes([number%256])*(width*height*3) if raw is None else raw
    payload=base64.b64encode(raw)
    chunks=[payload[offset:offset+4096] for offset in range(0,len(payload),4096)] or [b'']
    packets=[]
    for index,chunk in enumerate(chunks):
        more=int(index+1<len(chunks))
        header=(f'a=T,f=24,s={width},v={height},i={number},C=1,q=2,m={more}' if index==0 else f'm={more}').encode()
        packets.append(START+header+b';'+chunk+END)
    return prefix+b''.join(packets)


def writer_command(raw,directory,*,hold=False):
    # Keep binary test data out of argv and failure logs. The exact large
    # stream remains unchanged; only its delivery to the owned writer differs.
    path=Path(directory)/'generated-stream.bin'
    path.write_bytes(raw)
    code=('import os,sys,time\n'
          'with open(sys.argv[1],"rb") as stream: payload=stream.read()\n'
          'os.write(1,payload)\n'+('time.sleep(20)\n' if hold else ''))
    return [sys.executable,'-c',code,str(path)]


class CompleteFrameTests(unittest.TestCase):
    def test_every_packet_split_keeps_exact_payload_and_position(self):
        raw=frame(prefix=b'\x1b[4;74H',raw=b'ABCDEF')
        for split in range(len(raw)+1):
            with self.subTest(split=split):
                frames=video.KittyFrames()
                frames.feed(raw[:split]);frames.feed(raw[split:])
                actual=frames.take()
                self.assertIsNotNone(actual)
                self.assertEqual(b''.join(actual),raw)
                self.assertEqual(frames.finish(),b'')

    def test_bytewise_chunks_form_one_upload_and_no_plain_raster(self):
        raw=frame(raw=b'hello'*1500)
        frames=video.KittyFrames()
        for value in raw:
            frames.feed(bytes([value]))
            self.assertLessEqual(len(frames.pending),video.MAX_PACKET_BYTES)
        self.assertEqual(b''.join(frames.take()),raw)
        self.assertEqual(frames.finish(),b'')

    def test_only_newest_complete_frame_is_kept_while_new_partial_frame_is_building(self):
        frames=video.KittyFrames()
        frames.feed(frame(1))
        frames.feed(frame(2))
        third=frame(3)
        frames.feed(third[:-10])
        queued=frames.take()
        self.assertIn(b'i=2,',queued.payload)
        self.assertIsNone(frames.ready)
        frames.feed(third[-10:])
        self.assertIn(b'i=3,',frames.take().payload)
        self.assertEqual(frames.dropped,1)
        self.assertEqual(frames.finish(),b'')

    def test_dropped_frame_keeps_startup_and_reconfiguration_but_uses_latest_cursor(self):
        frames=video.KittyFrames()
        first=b'\x1b[?25l'+START+b'a=d;'+END
        second=b'\x1b[0m'+START+b'a=d;'+END
        frames.feed(frame(1,prefix=first+b'\x1b[4;74H'))
        frames.feed(frame(2,prefix=second+b'\x1b[5;80H'))
        current=frames.take()
        self.assertEqual(current.controls,b'\x1b[?25l\x1b[0m')
        self.assertEqual(current.cursor,b'\x1b[5;80H')
        self.assertIn(b'i=2,',current.payload)
        self.assertNotIn(b'i=1,',current.payload)
        self.assertEqual(frames.finish(),b'')

    def test_taken_inflight_frame_is_never_mutated_or_replaced(self):
        frames=video.KittyFrames()
        raw=frame(1)
        frames.feed(raw)
        inflight=frames.take()
        for number in range(2,100):
            frames.feed(frame(number))
        self.assertEqual(b''.join(inflight),raw)
        self.assertIn(b'i=99,',frames.take().payload)
        self.assertEqual(frames.dropped,97)

    def test_complete_frame_survives_plain_tail_and_known_mpv_unterminated_delete(self):
        for tail in (b'\x1b[?25h', START+b'a=d;\x1b[?25h'):
            with self.subTest(tail=tail):
                frames=video.KittyFrames()
                frames.feed(frame()+tail)
                expected=b'\x1b[?25h'
                self.assertEqual(frames.finish(),expected)
                self.assertEqual(b''.join(frames.take()),frame())

    def test_bad_continuation_interleaving_and_truncation_never_certify_an_upload(self):
        invalid=(START+b'm=0;QUJD'+END,
                 frame()[:-10]+START+b'a=d;'+END,
                 frame()[:-10]+frame(2),
                 START+b'a=T,f=24,s=160,v=90,m=2;QUJD'+END,
                 START+b'a=T,f=24,s=160,v=90,m=0;NOT!BASE64'+END,
                 frame()[:-2])
        for raw in invalid:
            with self.subTest(raw=raw[:80]), self.assertRaises(video.VideoOutputError):
                frames=video.KittyFrames()
                frames.feed(raw)
                frames.finish()

    def test_packet_frame_and_merged_control_limits_fail_without_unbounded_history(self):
        with self.assertRaises(video.VideoOutputError):
            video.KittyFrames().feed(START+b'a=T;'+b'A'*video.MAX_PACKET_BYTES)
        with mock.patch.object(video,'MAX_FRAME_BYTES',100), self.assertRaises(video.VideoOutputError):
            video.KittyFrames().feed(frame())
        with self.assertRaises(video.VideoOutputError):
            video.KittyFrames().feed(b'x'*(video.MAX_CONTROL_BYTES+1))
        frames=video.KittyFrames()
        frames.feed(frame(1,prefix=b'a'*(video.MAX_CONTROL_BYTES//2+1)))
        with self.assertRaises(video.VideoOutputError):
            frames.feed(frame(2,prefix=b'b'*(video.MAX_CONTROL_BYTES//2+1)))

    def test_ordinary_output_still_round_trips_without_becoming_a_frame(self):
        frames=video.KittyFrames()
        frames.feed(b'ordinary controls\x1b[?25h')
        self.assertIsNone(frames.take())
        self.assertEqual(frames.finish(),b'ordinary controls\x1b[?25h')


class RelayOwnershipTests(unittest.TestCase):
    def pane(self):
        return dashboard.MediaPane(73,3,180,40,2120,1440,106,35)

    def test_short_writes_and_spurious_readiness_preserve_every_selected_packet(self):
        raw=frame(raw=b'ABCDEF')
        source=iter((raw,b''))
        output=bytearray()
        calls=0
        def write(fd,data):
            nonlocal calls
            self.assertEqual(fd,9)
            calls+=1
            if calls%2:
                raise BlockingIOError()
            count=min(3,len(data))
            output.extend(data[:count])
            return count
        with mock.patch.object(video.os,'isatty',return_value=False), \
             mock.patch.object(video.os,'urandom',return_value=b'\0'*4), \
             mock.patch.object(video.os,'read',side_effect=lambda fd,size:next(source)), \
             mock.patch.object(video.os,'write',side_effect=write), \
             mock.patch.object(video.select,'select',side_effect=lambda readers,writers,errors,timeout:(readers,writers,[])):
            video._relay(7,9,0,video.KittyPlacement(self.pane()))
        expected=video.KittyPlacement(self.pane()).feed(raw)
        expected=re.sub(rb',i=1',b'',expected).replace(b',q=2',b'')
        expected=expected.replace(b',c=106;',b',c=106,i=2147483648,p=1,q=2;')
        self.assertEqual(bytes(output),expected+START+b'a=d,d=I,i=2147483649,q=2;'+END)

    def test_spurious_write_readiness_cannot_bypass_an_unproductive_sink_deadline(self):
        source=iter((frame(raw=b'ABCDEF'),b''))
        clock=itertools.count(0,.02)
        with mock.patch.object(video.os,'isatty',return_value=False), \
             mock.patch.object(video.os,'read',side_effect=lambda fd,size:next(source)), \
             mock.patch.object(video.os,'write',side_effect=BlockingIOError()), \
             mock.patch.object(video.time,'monotonic',side_effect=lambda:next(clock)), \
             mock.patch.object(video,'OUTPUT_STALL_SECONDS',.1), \
             mock.patch.object(video.select,'select',side_effect=lambda readers,writers,errors,timeout:(readers,writers,[])):
            with self.assertRaises(video.VideoOutputStalled):
                video._relay(7,9,0,video.KittyPlacement(self.pane()))

    def test_output_blocking_mode_is_restored_after_success_or_bad_frames(self):
        for blocking in (True,False):
            for invalid in (False,True):
                with self.subTest(blocking=blocking,invalid=invalid), tempfile.TemporaryFile() as output, \
                     tempfile.TemporaryFile() as input_file, tempfile.TemporaryDirectory(prefix='sd-mode-stream-') as directory:
                    os.set_blocking(output.fileno(),blocking)
                    raw=frame(width=900) if invalid else frame()
                    command=writer_command(raw,directory)
                    children=[]
                    original=video.subprocess.Popen
                    def reap(child):
                        if child.poll() is None:
                            child.terminate()
                        child.wait(timeout=2)
                    def spawn(*args,**kwargs):
                        child=original(*args,**kwargs)
                        children.append(child)
                        self.addCleanup(reap,child)
                        return child
                    original_signal=video.os.killpg
                    def cooperative_signal(pid,signum):
                        self.assertNotEqual(signum,signal.SIGKILL,
                            'a cooperative blocked writer was not drained during teardown')
                        return original_signal(pid,signum)
                    with mock.patch.object(video.subprocess,'Popen',side_effect=spawn), \
                         mock.patch.object(video.os,'killpg',side_effect=cooperative_signal):
                        if invalid:
                            with self.assertRaises(video.VideoOutputError):
                                video.run_video(command,self.pane(),output_fd=output.fileno(),input_fd=input_file.fileno())
                        else:
                            self.assertEqual(video.run_video(command,self.pane(),output_fd=output.fileno(),input_fd=input_file.fileno()).returncode,0)
                    self.assertEqual(len(children),1)
                    self.assertIsNotNone(children[0].poll(),'production relay left its owned player running')
                    self.assertEqual(os.get_blocking(output.fileno()),blocking)

    def test_permanently_full_sink_times_out_reaps_the_owned_player_and_restores_modes(self):
        output_read,output_write=os.pipe()
        children=[]
        original=video.subprocess.Popen
        def spawn(*args,**kwargs):
            child=original(*args,**kwargs)
            children.append(child)
            return child
        try:
            os.set_blocking(output_write,False)
            while True:
                try:os.write(output_write,b'X'*65536)
                except BlockingIOError:break
            os.set_blocking(output_write,True)
            raw=frame()
            started=time.monotonic()
            with tempfile.TemporaryDirectory(prefix='sd-stalled-stream-') as directory, \
                 tempfile.TemporaryFile() as input_file, mock.patch.object(video,'OUTPUT_STALL_SECONDS',.05), \
                 mock.patch.object(video.subprocess,'Popen',side_effect=spawn):
                command=writer_command(raw,directory,hold=True)
                with self.assertRaises(video.VideoOutputStalled):
                    video.run_video(command,self.pane(),output_fd=output_write,input_fd=input_file.fileno())
            self.assertLess(time.monotonic()-started,2)
            self.assertEqual(len(children),1)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(os.get_blocking(output_write))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill();child.wait(timeout=1)
            os.close(output_read);os.close(output_write)

    def test_closed_sink_reaps_the_player_without_leaking_a_relay_thread(self):
        output_read,output_write=os.pipe()
        os.close(output_read)
        children=[]
        original=video.subprocess.Popen
        def spawn(*args,**kwargs):
            child=original(*args,**kwargs)
            children.append(child)
            return child
        try:
            raw=frame()
            with tempfile.TemporaryDirectory(prefix='sd-closed-stream-') as directory, \
                 tempfile.TemporaryFile() as input_file, mock.patch.object(video.subprocess,'Popen',side_effect=spawn):
                command=writer_command(raw,directory,hold=True)
                with self.assertRaises(OSError):
                    video.run_video(command,self.pane(),output_fd=output_write,input_fd=input_file.fileno())
            self.assertEqual(len(children),1)
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(os.get_blocking(output_write))
        finally:
            for child in children:
                if child.poll() is None:
                    child.kill();child.wait(timeout=1)
            os.close(output_write)

    def test_repeated_replacements_keep_only_bounded_frame_and_control_storage(self):
        frames=video.KittyFrames()
        for number in range(1,201):
            raw=frame(number,width=320,height=180,prefix=b'\x1b[4;74H')
            frames.feed(raw[:-10])
            retained=(len(frames.pending)+len(frames.prefix)+len(frames.frame or b'')+
                      sum(map(len,frames.ready or ()))+len(frames.controls)+len(frames.cursor))
            self.assertLessEqual(retained,2*video.MAX_FRAME_BYTES+2*video.MAX_CONTROL_BYTES+video.MAX_PACKET_BYTES)
            frames.feed(raw[-10:])
        self.assertEqual(frames.dropped,199)
        self.assertIn(b'i=200,',frames.take().payload)
        self.assertEqual(frames.finish(),b'')


class VideoStallMessageTests(unittest.TestCase):
    def stalled(self):
        handoff=playback.VideoHandoffTests()
        handoff.setUp()
        self.addCleanup(handoff.doCleanups)
        message,run,methods,mouse,clear=handoff.play(error=video.VideoOutputStalled('owned stall'))
        handoff.assert_restored(methods,mouse,clear)
        run.assert_called_once()
        return message

    def test_output_stall_has_an_actionable_message_without_an_automatic_mode_change(self):
        message=self.stalled()
        self.assertIn('Terminal video stalled',message)
        self.assertIn('Press V',message)
        self.assertIn('2 then v',message)
        self.assertNotIn('Unsupported',message)
        self.assertNotIn('Returned from',message)

    def test_complete_recovery_hint_fits_the_narrow_status_row_with_controls(self):
        message=self.stalled()
        for width,height in ((96,12),(180,24)):
            window=playback.GridWindow(width,height)
            source={'id':'local','title':'Local media','type':'local'}
            item={'title':'Own local video','body':'OWN_RETURN_BODY','_kind':'local'}
            with mock.patch.multiple(curses,ACS_HLINE=0,ACS_VLINE=0,create=True):
                dashboard.draw(window,[source],0,[item],0,0,message,'items','post',None)
            self.assertIn(message,window.line(height-2))
            self.assertIn('q Quit',window.line(height-1))


class UploadAssertions:
    def assert_complete_uploads(self,raw,quit_at):
        # A payload-free dashboard delete has no semicolon. Do not let it
        # swallow a later frame header or any intervening terminal text.
        raw=raw.partition(b'VIDEO_PLAYER_EXIT=0')[0]
        packet=re.compile(rb'\x1b_G([^;\x1b]*)(?:;([^\x1b]*))?\x1b\\')
        packets=list(packet.finditer(raw))
        first_slot=None
        parts=[]
        completed=0
        width=height=0
        for index,match in enumerate(packets):
            header,payload=match.groups()
            fields=dict(field.split(b'=',1) for field in header.split(b',') if b'=' in field)
            if fields.get(b'a')==b'T' and fields.get(b'f')==b'24':
                self.assertFalse(parts,'a frame or control interrupted an upload')
                if first_slot is None:
                    first_slot=int(fields[b'i'])
                width,height=int(fields[b's']),int(fields[b'v'])
                compressed=fields.get(b'o')==b'z'
                parts=[payload]
            elif parts and b'm' in fields and set(fields)<={b'm',b'q'}:
                parts.append(payload)
            elif parts:
                # A slow Quit may cancel only the last frame at a packet
                # boundary. Require the exact two-slot teardown, after Quit.
                self.assertGreaterEqual(match.start(),quit_at)
                self.assertEqual(index,len(packets)-2)
                self.assertEqual(raw[packets[index-1].end():match.start()],END)
                cleanup=b''.join(START+f'a=d,d=I,i={slot},q=2;'.encode()+END
                                 for slot in (first_slot,first_slot^1))
                self.assertEqual(raw[match.start():packets[-1].end()],cleanup)
                for chunk in parts:
                    # Every nonfinal chunk from this player fills 4096 base64 bytes.
                    self.assertEqual(len(base64.b64decode(chunk,validate=True)),4096*3//4)
                parts=[]
                break
            if parts and fields.get(b'm')==b'0':
                decoded=base64.b64decode(b''.join(parts),validate=True)
                if compressed:decoded=zlib.decompress(decoded)
                self.assertEqual(len(decoded),width*height*3)
                parts=[]
                completed+=1
        self.assertFalse(parts,'the final upload was incomplete')
        self.assertGreater(completed,0)
        outside=packet.sub(b'',raw)
        self.assertIsNone(re.search(rb'[A-Za-z0-9+/=]{200}',outside),'raster escaped into terminal text')


class UploadBoundaryTests(UploadAssertions,unittest.TestCase):
    def test_only_the_final_scoped_cleanup_may_cancel_an_upload(self):
        first=frame(40,width=8,height=4)
        partial=frame(41).split(END,1)[0]+END
        cleanup=END+START+b'a=d,d=I,i=40,q=2;'+END+START+b'a=d,d=I,i=41,q=2;'+END
        stream=first+partial+cleanup
        self.assert_complete_uploads(stream,len(first))
        self.assert_complete_uploads(START+b'a=d,d=A'+END+first,0)
        for bad,offset in ((stream,len(stream)),(stream+first,len(first)),
                           (first+partial+cleanup[len(END):],len(first)),
                           (stream.replace(b'i=41,q=2',b'i=70,q=2'),len(first)),
                           (first+partial[:-6]+END+cleanup,len(first)),
                           (first+partial+START+b'a=d,d=A'+END+cleanup,len(first)),
                           (frame(40).split(END,1)[0]+END+cleanup,0)):
            with self.subTest(size=len(bad),offset=offset), self.assertRaises(AssertionError):
                self.assert_complete_uploads(bad,offset)


@unittest.skipUnless(shutil.which('mpv') and shutil.which('ffmpeg'),'requires real mpv and ffmpeg')
class RealBackpressureTests(UploadAssertions,unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory=tempfile.TemporaryDirectory(prefix='sd-real-flow-',dir='/tmp')
        cls.addClassCleanup(cls.directory.cleanup)
        cls.root=Path(cls.directory.name)
        cls.clip=cls.root/'generated.mkv'
        subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-f','lavfi',
                        '-i','testsrc2=size=160x90:rate=30','-t','12','-c:v','ffv1','-an',str(cls.clip)],
                       stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=15)
        cls.fixture=cls.root/'items.json'
        cls.fixture.write_text(json.dumps([{'title':'OWN_STALLED_VIDEO','body':'OWN_STALLED_BODY','video':str(cls.clip)},
                                            {'title':'OWN_AFTER_VIDEO','body':'OWN_AFTER_BODY'}]))

    def stalled_controls(self, *, seek=False):
        ipc=self.root/('seek.sock' if seek else 'pause.sock')
        with TerminalHarness('--json',str(self.fixture),'--cache',':memory:',bootstrap=video_bootstrap(ipc)) as terminal:
            terminal.read_until(b'OWN_STALLED_BODY')
            terminal.select_source('json')
            terminal.write(b'\t1\r')
            terminal.read_until(b'\x1b_Ga=T,f=24',timeout=5)
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.settimeout(.7)
                    client.connect(str(ipc))
                    with client.makefile('rb') as replies:
                        identity=0
                        def value(name):
                            nonlocal identity
                            identity+=1
                            client.sendall(json.dumps({'command':['get_property',name],'request_id':identity}).encode()+b'\n')
                            for _ in range(100):
                                reply=json.loads(replies.readline())
                                if reply.get('request_id')==identity:
                                    self.assertEqual(reply.get('error'),'success')
                                    return reply['data']
                            self.fail('owned player did not answer its property request')
                        # Leave the terminal unread until all acknowledgements
                        # finish. The player must be kept draining independently.
                        time.sleep(.15)
                        started=time.monotonic()
                        terminal.write(b' ')
                        deadline=time.monotonic()+.5
                        while not value('pause'):
                            self.assertLess(time.monotonic(),deadline,'Space was starved by pixel output')
                            time.sleep(.005)
                        self.assertLess(time.monotonic()-started,.7)
                        before=value('time-pos')
                        if seek:
                            terminal.write(b'\x1b[')
                            time.sleep(.01)
                            terminal.write(b'C')
                            deadline=time.monotonic()+.5
                            while value('time-pos') <= before+4:
                                self.assertLess(time.monotonic(),deadline,'seek was starved by pixel output')
                                time.sleep(.005)
                        else:
                            terminal.write(b' ')
                            deadline=time.monotonic()+.5
                            while value('pause'):
                                self.assertLess(time.monotonic(),deadline,'resume was starved by pixel output')
                                time.sleep(.005)
                # Only resume reading after all key acknowledgements. The first
                # slot release follows a whole frame, even on a very slow PTY.
                terminal.read_until(START+b'a=d,d=I,')
            finally:
                quit_at=len(terminal.output)
                # Also releases the saved pre-fix player after a failed pause
                # probe, avoiding orphaned playback during counterfactual runs.
                terminal.write(b'q')
                terminal.read_until(b'VIDEO_PLAYER_EXIT=0',timeout=3)
                terminal.read_until(b'Returned from KITTY playback.')
            terminal.write(b'\x1b[<65;45;10M\x1b[<0;45;4M')
            terminal.read_until(b'OWN_AFTER_BODY')
            terminal.write(b'q')
            self.assertEqual(terminal.wait(),0)
            self.assertNotIn(b'Traceback',terminal.output)
            self.assertNotIn(b'ResourceWarning',terminal.output)
            self.assert_complete_uploads(terminal.output,quit_at)

    def test_real_mpv_pauses_and_resumes_while_terminal_is_unread(self):
        self.stalled_controls()

    def test_real_mpv_accepts_fragmented_seek_while_terminal_is_unread(self):
        self.stalled_controls(seek=True)


if __name__ == '__main__':
    unittest.main()
