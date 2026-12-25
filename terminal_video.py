"""Bound mpv's Kitty raster traffic without shrinking its terminal placement."""
from __future__ import annotations

import base64
import binascii
import errno
from collections import deque
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from typing import TYPE_CHECKING, NamedTuple
import zlib

if TYPE_CHECKING:
    from dashboard import MediaPane

MAX_RASTER_WIDTH = 640
MAX_RASTER_HEIGHT = 360
READ_BYTES = 64 * 1024
MAX_HEADER_BYTES = 256
MAX_PACKET_BYTES = MAX_HEADER_BYTES + 4096 + 8
MAX_FRAME_BYTES = 1024 * 1024
MAX_CONTROL_BYTES = 16 * 1024
OUTPUT_STALL_SECONDS = 1.0
FINISH_DRAIN_SECONDS = 0.1
MIN_COMPRESS_BYTES = 16 * 1024
_START = b"\x1b_G"
_END = b"\x1b\\"
_CURSOR = re.compile(rb'\x1b\[[0-9]+;[0-9]+[Hf]$')
_MOUSE_MODE = re.compile(rb'\x1b\[\?100[0236][hl]')
_MOUSE_PREFIXES = frozenset(mode[:size] for code in b'0236' for suffix in b'hl'
                            for mode in (b'\x1b[?100' + bytes((code, suffix)),)
                            for size in range(1, len(mode)))
_CHILD_BOOTSTRAP = (
    "import fcntl,os,sys,termios; "
    "fcntl.ioctl(0,termios.TIOCSCTTY,0); "
    "os.execvp(sys.argv[1],sys.argv[1:])"
)


class VideoOutputError(Exception):
    """The player emitted output this bounded adapter cannot safely place."""


class VideoOutputStalled(VideoOutputError):
    """The terminal stopped accepting bytes, rather than an unsupported clip."""


class KittyPlacement:
    """Rewrite small frame headers; never decode, retain or queue video frames."""

    def __init__(self, pane: MediaPane) -> None:
        self.pane = pane
        self.pending = b""
        self.mouse_prefix = b""

    def header(self, header: bytes) -> bytes:
        if not header.startswith(b"a=T,"):
            return header
        if not re.fullmatch(rb"[A-Za-z]=[-A-Za-z0-9]+(?:,[A-Za-z]=[-A-Za-z0-9]+)*", header):
            raise VideoOutputError("Invalid Kitty video header.")
        fields = dict(field.split(b"=", 1) for field in header.split(b","))
        try:
            width, height = int(fields[b"s"]), int(fields[b"v"])
        except (KeyError, ValueError) as exc:
            raise VideoOutputError("Missing Kitty video dimensions.") from exc
        if (fields.get(b"f") != b"24" or fields.get(b"t", b"d") != b"d"
                or not 0 < width <= MAX_RASTER_WIDTH or not 0 < height <= MAX_RASTER_HEIGHT):
            raise VideoOutputError("Unsupported or oversized Kitty video frame.")
        # One display constraint preserves aspect ratio. Changing only mpv's
        # pixel viewport would instead make a low-traffic video appear tiny.
        pane = self.pane
        constraint = (b"c=" + str(pane.display_cols).encode()
                      if width * pane.height_px >= height * pane.width_px
                      else b"r=" + str(pane.display_rows).encode())
        fields_without_size = [field for field in header.split(b",")
                               if not field.startswith((b"c=", b"r="))]
        return b",".join([*fields_without_size, constraint])

    def feed(self, data: bytes) -> bytes:
        # mpv's terminal input thread can toggle mouse reporting inside an
        # RGB upload. Strip only these player controls before parsing APC.
        # The dashboard owns the mouse and still relays playback keystrokes.
        data = self.mouse_prefix + data
        self.mouse_prefix = b""
        escape = data.rfind(b'\x1b', max(0, len(data) - 7))
        if escape >= 0 and data[escape:] in _MOUSE_PREFIXES:
            self.mouse_prefix = data[escape:]
            data = data[:escape]
        data = _MOUSE_MODE.sub(b"", data)
        data = self.pending + data
        self.pending = b""
        output = []
        offset = 0
        while True:
            start = data.find(_START, offset)
            if start < 0:
                # Retain only a possible split escape prefix, not its payload.
                keep = 2 if data.endswith(_START[:2]) else 1 if data.endswith(_START[:1]) else 0
                end = len(data) - keep
                output.append(data[offset:end])
                self.pending = data[end:]
                break
            output.append(data[offset:start])
            end = data.find(b";", start + len(_START))
            if end < 0:
                self.pending = data[start:]
                if len(self.pending) > MAX_HEADER_BYTES:
                    raise VideoOutputError("Kitty video header exceeded its size limit.")
                break
            if end - start > MAX_HEADER_BYTES:
                raise VideoOutputError("Kitty video header exceeded its size limit.")
            output.extend((_START, self.header(data[start + len(_START):end]), b";"))
            offset = end + 1
        return b"".join(output)

    def finish(self) -> bytes:
        self.mouse_prefix = b""  # An unfinished pointer toggle has no effect.
        if self.pending.startswith(_START):
            raise VideoOutputError("Incomplete Kitty video header.")
        pending, self.pending = self.pending, b""
        return pending


class _Frame(NamedTuple):
    controls: bytes
    cursor: bytes
    payload: bytes


class CompressionState:
    """One playback-local retry deadline, never a retained raster."""
    def __init__(self):
        self.retry_at = 0.0


def compress_frame(frame, *, state=None):
    """Losslessly compress only dispatched, worthwhile direct RGB uploads.

    Complete frames have already passed the bounded packet parser. Sample
    several chunks before decoding/compressing the full raster, so noisy video
    usually keeps the original upload without paying full deflate CPU cost.
    A misleading sample can fail a full trial; a playback-local deadline then
    avoids repeating that wasted work for one second. There is no compressor
    history, background job or additional frame queue.
    """
    if state is not None and time.monotonic() < state.retry_at:
        return frame
    if len(frame.payload) < MIN_COMPRESS_BYTES * 4 // 3:
        return frame
    header = frame.payload[len(_START):frame.payload.index(b';')]
    fields = dict(field.split(b'=', 1) for field in header.split(b','))
    if fields.get(b'f') != b'24' or fields.get(b't', b'd') != b'd' or b'o' in fields:
        return frame
    chunks = [packet.partition(b';')[2] for packet in frame.payload.split(_END)[:-1]]
    try:
        selected = chunks[::max(1, len(chunks) // 8)]
        sample = base64.b64decode(b''.join(selected), validate=True)
        if len(zlib.compress(sample, 1)) * 10 >= len(sample) * 9:
            return frame
        raw = base64.b64decode(b''.join(chunks), validate=True)
        width, height = int(fields[b's']), int(fields[b'v'])
    except (binascii.Error, KeyError, ValueError) as error:
        raise VideoOutputError('Invalid Kitty RGB upload.') from error
    if (not 0 < width <= MAX_RASTER_WIDTH or not 0 < height <= MAX_RASTER_HEIGHT
            or len(raw) != width * height * 3):
        raise VideoOutputError('Invalid Kitty RGB dimensions or length.')
    packed = zlib.compress(raw, 1)
    if len(packed) * 10 >= len(raw) * 9:
        if state is not None:
            state.retry_at = time.monotonic() + 1.0
        return frame
    header = b','.join(field for field in header.split(b',') if not field.startswith(b'm=')) + b',o=z'
    if len(header) + len(b',m=1') > MAX_HEADER_BYTES:
        return frame
    encoded = base64.b64encode(packed)
    payload = b''.join(_START + (header + b',' if index == 0 else b'') +
                       (b'm=1;' if index + 4096 < len(encoded) else b'm=0;') +
                       encoded[index:index + 4096] + _END
                       for index in range(0, len(encoded), 4096))
    return _Frame(frame.controls, frame.cursor, payload)


class KittyImageSlots:
    """Keep only the displayed frame and its replacement in terminal storage.

Choose slots at dispatch, not decode: queued frames can be dropped. The old
image stays displayed until the entire replacement has arrived. Explicitly
free its placements/data before reuse, including terminals which do not remove
old placements when image data is replaced. Never clear unrelated image IDs.
"""
    def __init__(self):
        # A fresh high-bit namespace avoids the dashboard's preview IDs and
        # makes collisions with other clients unlikely, not impossible.
        first = int.from_bytes(os.urandom(4), 'big') | (1 << 31)
        self.ids = (first, first ^ 1)
        self.deletions = tuple(_START + f'a=d,d=I,i={value},q=2;'.encode() + _END
                               for value in self.ids)
        self.slot = 0
        self.started = False

    def parts(self, frame):
        separator = frame.payload.index(b';')
        fields = [field for field in frame.payload[len(_START):separator].split(b',')
                  if not field.startswith((b'i=', b'I=', b'p=', b'q='))]
        header = b','.join([*fields, f'i={self.ids[self.slot]},p=1,q=2'.encode()])
        if len(header) > MAX_HEADER_BYTES:
            raise VideoOutputError('Kitty image slot header exceeded its size limit.')
        self.started = True
        self.slot ^= 1
        # Slice a view of the large payload; only its small header is copied.
        return (frame.controls, frame.cursor, _START + header + b';',
                memoryview(frame.payload)[separator + 1:], self.deletions[self.slot])

    def finish(self):
        # End a partial APC before deleting the two slots on failure/stop.
        return _END + (b''.join(self.deletions) if self.started else b'')


class KittyFrames:
    """One newest complete upload, one assembling upload; no frame history.

The relay owns at most one additional in-flight frame. Never replace a frame
after any of its bytes have been sent: Kitty forbids interleaved image chunks.
Reliable startup/reconfiguration controls survive replacement of queued frames.
After player EOF, the relay may cancel its upload at a complete packet boundary.
"""
    def __init__(self):
        self.pending = b''
        self.prefix = bytearray()
        self.frame = None
        self.controls = self.cursor = b''
        self.ready = None
        self.dropped = 0

    def _prefix(self, data):
        if self.frame is not None and data:
            raise VideoOutputError('Text interrupted a Kitty video upload.')
        self.prefix.extend(data)
        if len(self.prefix) > MAX_CONTROL_BYTES:
            raise VideoOutputError('Player controls exceeded the video buffer limit.')

    def _packet(self, packet):
        header, separator, payload = packet[len(_START):-len(_END)].partition(b';')
        if (not separator or len(header) > MAX_HEADER_BYTES
                or not re.fullmatch(rb'[A-Za-z]=[-A-Za-z0-9]+(?:,[A-Za-z]=[-A-Za-z0-9]+)*', header)):
            raise VideoOutputError('Invalid Kitty video packet.')
        fields = dict(field.split(b'=', 1) for field in header.split(b','))
        if fields.get(b'a') == b'd':
            if self.frame is not None:
                raise VideoOutputError('Player cleanup interrupted a video upload.')
            # The adapter assigns its own image IDs. Player deletions still
            # refer to the original IDs, or remove every terminal placement.
            # KittyImageSlots owns cleanup for the two actual video images.
            return
        first = fields.get(b'a') == b'T'
        continuation = b'm' in fields and set(fields) <= {b'm', b'q'}
        if not first and not continuation:
            self._prefix(packet)
            return
        if fields.get(b'm', b'0') not in {b'0', b'1'} or len(payload) > 4096 or not re.fullmatch(rb'[A-Za-z0-9+/=]*', payload):
            raise VideoOutputError('Invalid Kitty video chunk.')
        if first:
            if self.frame is not None:
                raise VideoOutputError('A new video frame interrupted an unfinished upload.')
            prefix = bytes(self.prefix)
            cursor = _CURSOR.search(prefix)
            self.controls = prefix[:cursor.start()] if cursor else prefix
            self.cursor = cursor[0] if cursor else b''
            self.prefix.clear()
            self.frame = bytearray()
        elif self.frame is None:
            raise VideoOutputError('Video continuation has no frame.')
        self.frame.extend(packet)
        if len(self.frame) > MAX_FRAME_BYTES:
            raise VideoOutputError('Kitty video frame exceeded its buffer limit.')
        if fields.get(b'm', b'0') == b'0':
            controls = (self.ready.controls if self.ready else b'') + self.controls
            if len(controls) > MAX_CONTROL_BYTES:
                raise VideoOutputError('Queued player controls exceeded the video buffer limit.')
            if self.ready is not None:
                self.dropped += 1
            self.ready = _Frame(controls, self.cursor, bytes(self.frame))
            self.frame = None
            self.controls = self.cursor = b''

    def feed(self, data):
        data = self.pending + data
        self.pending = b''
        offset = 0
        while offset < len(data):
            start = data.find(_START, offset)
            if start < 0:
                keep = 2 if data.endswith(_START[:2]) else 1 if data.endswith(_START[:1]) else 0
                end = len(data) - keep
                self._prefix(data[offset:end])
                self.pending = data[end:]
                return
            self._prefix(data[offset:start])
            end = data.find(_END, start + len(_START))
            if end < 0:
                self.pending = data[start:]
                if len(self.pending) > MAX_PACKET_BYTES:
                    raise VideoOutputError('Kitty video packet exceeded its buffer limit.')
                return
            if end + len(_END) - start > MAX_PACKET_BYTES:
                raise VideoOutputError('Kitty video packet exceeded its buffer limit.')
            self._packet(data[start:end + len(_END)])
            offset = end + len(_END)

    def take(self):
        frame, self.ready = self.ready, None
        return frame

    def finish(self):
        if self.frame is not None:
            raise VideoOutputError('Player ended with an unfinished video upload.')
        if self.pending.startswith(_START):
            # mpv 0.41's uninit writes a=d plus terminal restore controls but
            # omits ST. Recognize only this known teardown packet at EOF;
            # never certify a truncated image as a complete frame.
            if not self.pending.startswith(_START + b'a=d;'):
                raise VideoOutputError('Player ended with an incomplete Kitty packet.')
            # mpv omitted ST, so its terminal restoration follows the
            # semicolon. Preserve those controls without forwarding a global
            # image deletion or leaving the terminal inside an APC packet.
            self.pending = self.pending[len(_START + b'a=d;'):]
        tail = bytes(self.prefix) + self.pending
        self.prefix.clear()
        self.pending = b''
        return tail


def _write_all(fd: int, data: bytes, *, timeout: float | None = None) -> None:
    remaining = memoryview(data)
    deadline = time.monotonic() + timeout if timeout is not None else None
    while remaining:
        if deadline is not None:
            wait = deadline - time.monotonic()
            if wait <= 0 or not select.select([], [fd], [], wait)[1]:
                raise VideoOutputStalled('The terminal stopped accepting video bytes.')
        try:
            written = os.write(fd, remaining)
        except BlockingIOError:
            if deadline is None:
                raise
            continue
        if written <= 0:
            raise OSError("Video output closed before the frame was written.")
        remaining = remaining[written:]


def _relay(master, output_fd, input_fd, placement, images=None):
    frames = KittyFrames()
    compression = CompressionState()
    images = images or KittyImageSlots()
    active = deque()
    keys = memoryview(b'')
    input_open = os.isatty(input_fd)
    eof, tail, deadline = False, b'', None
    finish_at, packet_boundary = None, True
    while True:
        now = time.monotonic()
        finishing = finish_at is not None and now >= finish_at
        if finishing and packet_boundary:
            # The player has ended. Do not keep the dashboard waiting for
            # stale pixels; finish() cancels an upload with scoped deletions.
            # Never cancel in the middle of an APC/base64 packet.
            break
        if not active:
            frame = frames.take()
            if frame is not None:
                frame = compress_frame(frame, state=compression)
                active.extend(memoryview(part) for part in images.parts(frame) if part)
            elif eof and tail:
                active.append(memoryview(tail))
                tail = b''
            elif eof:
                break
            if active:
                deadline = time.monotonic() + OUTPUT_STALL_SECONDS
        # Always drain mpv, even while the terminal is backed up. Merely
        # forwarding keys cannot unblock controls inside a blocked player.
        readers = ([] if eof else [master]) + ([input_fd] if input_open and not keys else [])
        writers = ([output_fd] if active else []) + ([master] if keys else [])
        timeout = max(0, deadline - time.monotonic()) if deadline is not None else None
        if finish_at is not None:
            remaining = finish_at + OUTPUT_STALL_SECONDS - time.monotonic()
            if remaining <= 0:
                raise VideoOutputStalled('The terminal could not finish its last video packet.')
            if not finishing:
                remaining = min(remaining, max(0, finish_at - time.monotonic()))
            timeout = remaining if timeout is None else min(timeout, remaining)
        readable, writable, _ = select.select(readers, writers, [], timeout)
        if deadline is not None and time.monotonic() >= deadline:
            raise VideoOutputStalled('The terminal stopped accepting video bytes.')
        if input_fd in readable:
            try:
                data = os.read(input_fd, 256)
            except BlockingIOError:
                pass
            else:
                keys = memoryview(data)
                input_open = bool(data)
        if master in writable:
            try:
                count = os.write(master, keys)
            except BlockingIOError:
                pass
            else:
                if count <= 0:
                    raise OSError('Video input closed before the key was written.')
                keys = keys[count:]
        if output_fd in writable:
            part = active[0]
            if finishing:
                # Each part is a suffix of its bytes owner. Limit only this
                # final write to the next ST; normal playback keeps bulk I/O.
                start = len(part.obj) - len(part)
                end = part.obj.find(_END, max(0, start - 1))
                if end >= 0:
                    part = part[:end + len(_END) - start]
            try:
                count = os.write(output_fd, part[:READ_BYTES])
            except BlockingIOError:
                pass
            else:
                if count <= 0:
                    raise OSError('Video output closed before the frame was written.')
                end = len(active[0].obj) - len(active[0]) + count
                packet_boundary = active[0].obj[max(0, end - len(_END)):end] == _END
                active[0] = active[0][count:]
                if not active[0]:
                    active.popleft()
                deadline = time.monotonic() + OUTPUT_STALL_SECONDS if active else None
        if master in readable:
            try:
                data = os.read(master, READ_BYTES)
            except BlockingIOError:
                continue
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b''
            if data:
                frames.feed(placement.feed(data))
            else:
                frames.feed(placement.finish())
                tail = frames.finish()
                eof, input_open, keys = True, False, memoryview(b'')
                finish_at = time.monotonic() + FINISH_DRAIN_SECONDS


def _wait_draining(child, master, timeout):
    """Let a terminated writer finish its blocked PTY write before waiting.

Discard only owned player output on teardown; never send rejected/partial
frames to the terminal. A non-cooperating player still has the same deadline.
"""
    deadline = time.monotonic() + timeout
    while child.poll() is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if not select.select([master], [], [], min(.02, remaining))[0]:
            continue
        try:
            data = os.read(master, READ_BYTES)
        except BlockingIOError:
            continue
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            data = b''
        if not data:
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                return False
    return True


def run_video(command: list[str], pane: MediaPane | None = None, *, output_fd: int = 1,
              input_fd: int = 0) -> subprocess.CompletedProcess:
    if pane is None:
        return subprocess.run(command, check=False, stderr=subprocess.DEVNULL)
    placement = KittyPlacement(pane)
    images = KittyImageSlots()
    # mpv disables keyboard input when stdout is a pipe, even with /dev/tty.
    # Give it an owned controlling PTY and relay keys unchanged. The bootstrap
    # immediately execs mpv; no preexec_fn runs in this multithreaded app, and
    # all player output (including /dev/tty control escapes) has one writer.
    master, slave = pty.openpty()
    child = None
    output_flags = None
    try:
        settings = termios.tcgetattr(slave)
        settings[1] &= ~termios.OPOST
        termios.tcsetattr(slave, termios.TCSANOW, settings)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', pane.terminal_rows, pane.terminal_cols, 0, 0))
        child = subprocess.Popen([sys.executable, '-c', _CHILD_BOOTSTRAP, *command],
                                 stdin=slave, stdout=slave, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
        os.close(slave)
        slave = -1
        os.set_blocking(master, False)
        try:
            output_flags = fcntl.fcntl(output_fd, fcntl.F_GETFL)
        except ValueError as exc:
            raise OSError(errno.EBADF, 'Invalid video output descriptor.') from exc
        fcntl.fcntl(output_fd, fcntl.F_SETFL, output_flags | os.O_NONBLOCK)
        _relay(master, output_fd, input_fd, placement, images)
        try:
            code = child.wait(timeout=1)
        except subprocess.TimeoutExpired as exc:
            raise VideoOutputError("mpv closed its output but did not exit.") from exc
        return subprocess.CompletedProcess(command, code)
    finally:
        # A failed sink, malformed header or Ctrl-C must not strand the player.
        try:
            if child is not None and child.poll() is None:
                # This new session belongs only to this playback, including
                # helpers. Never signal the dashboard's process group.
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                if not _wait_draining(child, master, .5):
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait()
        finally:
            os.close(master)
            if slave >= 0:
                os.close(slave)
            # End any partial packet before curses repaints after failure.
            try:
                _write_all(output_fd, images.finish(), timeout=.1)
            except (OSError, ValueError, VideoOutputStalled):
                pass
            finally:
                if output_flags is not None:
                    fcntl.fcntl(output_fd, fcntl.F_SETFL, output_flags)
