"""Bound prepared image files, not process RSS or native terminal memory.

Conversion runs only in the image workers. The UI owns the small file LRU;
the session's temporary directory owns in-flight files and final cleanup.
"""
from collections import OrderedDict
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import struct
import subprocess
import threading
import time
import urllib.parse
import child_status

MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_SOURCE_PIXELS = 24_000_000
MAX_PREVIEW_EDGE = 1600
MAX_PREVIEW_BYTES = 8 * 1024 * 1024
MAX_CACHE_BYTES = 24 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
MAX_PROCESS_STDERR_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 16 * 1024


class PreviewCancelled(RuntimeError):
    pass


class PreviewJob:
    """One admitted image preparation; supersession is not a renderer failure."""
    def __init__(self, owner, identity):
        self.owner, self.identity = owner, identity
        self.cancelled = threading.Event()

    def check(self):
        self.owner.check()
        if self.cancelled.is_set():
            raise PreviewCancelled('image is no longer near the selected post')

    def __call__(self, command, **kwargs):
        return self.owner.run(command, _job=self, **kwargs)


class PreviewProcesses:
    """Own short-lived pipe-based helpers without blocking selection on launch.

    Readers drain bounded binary pipes in their existing worker, not extra
    reader threads. Each helper has its own POSIX group so timeout/cancellation
    also stops descendants. This is not the video player's process owner.
    Close signals without waiting for pipe cleanup/reaping, but must account
    for an in-progress process constructor before returning.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._process_lock = threading.Lock()
        self._closed = threading.Event()
        self._active = {}
        self._jobs = set()
        self._wanted = None

    def keep(self, identities):
        """Cancel only admitted preparations outside the current prefetch window."""
        with self._lock:
            self._wanted = frozenset(identities)
            for job in self._jobs:
                if job.identity not in self._wanted:
                    job.cancelled.set()
        # Workers check cancellation between pipe polls (waits are at most 50 ms).
        # Do not acquire the process lock: an OS launch can block independently
        # of the helper's timeout and must not hold up selection changes.

    def prepare(self, identity, function, url, directory):
        """Create tokens when an existing worker starts, not on every UI turn."""
        with self._lock:
            self.check()
            if self._wanted is not None and identity not in self._wanted:
                raise PreviewCancelled('image is no longer near the selected post')
            job = PreviewJob(self, identity)
            self._jobs.add(job)
        try:
            return function(url, directory, job)
        finally:
            with self._lock:
                self._jobs.discard(job)

    @staticmethod
    def _stop(process):
        if getattr(process, '_preview_stop_requested', False) is True:
            return
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS/sandbox may deny a signal to a group containing only an
            # exiting, unreaped owner. Confirm that transition, but never retry
            # the denied signal or suppress a still-live owner's denial.
            if not PreviewProcesses._confirm_exit(process):
                raise
        process._preview_stop_requested = True

    @staticmethod
    def _confirm_exit(process):
        if PreviewProcesses._exit_status(process) is not None:
            return True
        # Error path only: preserve the PID with non-reaping status checks.
        # The deadline clamps the last pause; the iteration cap also bounds a
        # frozen clock. OS scheduling can overrun this 25 ms grace target.
        deadline = time.monotonic() + .025
        for _ in range(25):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.001, remaining))
            if PreviewProcesses._exit_status(process) is not None:
                return True
        return False

    def close(self):
        with self._lock:
            self._closed.set()
            for job in self._jobs:
                job.cancelled.set()
        # Keep ownership serialized with launch. Returning while a constructor
        # is still running could leave an untracked child when workers exit.
        failure = None
        with self._process_lock:
            for process in tuple(self._active):
                try:
                    self._stop(process)
                except OSError as error:
                    # One denied group must not prevent stopping other helpers.
                    # Keep every handle owned; only its worker may unregister
                    # and reap it. Preserve the first error after all attempts.
                    if failure is None:
                        failure = error
        if failure is not None:
            raise failure

    def check(self):
        if self._closed.is_set():
            raise PreviewCancelled('image preparation cancelled')

    @staticmethod
    def _exit_status(process):
        # Peek without reaping: keep the owned PID reserved until its group is
        # stopped, so close cannot signal a recycled PID/group after poll().
        return child_status.peek(process.pid)

    def run(self, command, *, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout, check=False, input=None, max_stdout_bytes=MAX_METADATA_BYTES, _job=None):
        child_status.ensure_available()
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError('image process timeout must be finite and positive')
        if stdout not in {subprocess.PIPE, subprocess.DEVNULL} or stderr != subprocess.PIPE:
            raise ValueError('image helpers require bounded pipes or discarded stdout')
        if input is not None and (not isinstance(input, bytes) or len(input) > MAX_REQUEST_BYTES):
            raise ValueError('image helper input exceeds its byte limit or is not bytes')
        if type(max_stdout_bytes) is not int or not 1 <= max_stdout_bytes <= MAX_SOURCE_BYTES:
            raise ValueError('image helper stdout limit must be between one byte and 8 MiB')
        deadline = time.monotonic() + timeout
        self.check()
        with self._process_lock:
            self.check()
            if _job is not None:
                _job.check()
            process = subprocess.Popen(command, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL, stdout=stdout,
                                       stderr=stderr, start_new_session=True)
            self._active[process] = _job
        output, errors = bytearray(), bytearray()
        returncode = None
        written = 0
        try:
            self.check()
            if _job is not None:
                _job.check()
            with selectors.DefaultSelector() as selector:
                if process.stdin is not None:
                    if input:
                        os.set_blocking(process.stdin.fileno(), False)
                        selector.register(process.stdin, selectors.EVENT_WRITE, None)
                    else:
                        process.stdin.close()
                for stream, buffer, limit in ((process.stdout, output, max_stdout_bytes),
                                               (process.stderr, errors, MAX_PROCESS_STDERR_BYTES)):
                    if stream is not None:
                        selector.register(stream, selectors.EVENT_READ, (buffer, limit))
                while selector.get_map() or returncode is None:
                    if self._closed.is_set():
                        raise PreviewCancelled('image preparation cancelled')
                    if _job is not None:
                        _job.check()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    for key, _ in selector.select(min(.05, remaining)):
                        if key.fileobj is process.stdin:
                            try:
                                written += os.write(process.stdin.fileno(), input[written:written + 16384])
                            except BrokenPipeError:
                                written = len(input)
                            if written == len(input):
                                selector.unregister(process.stdin)
                                process.stdin.close()
                            continue
                        payload = os.read(key.fileobj.fileno(), 16 * 1024)
                        if not payload:
                            selector.unregister(key.fileobj)
                            continue
                        buffer, limit = key.data
                        if len(buffer) + len(payload) > limit:
                            raise ValueError('image helper output exceeds its byte limit')
                        buffer.extend(payload)
                    returncode = self._exit_status(process)
            if self._closed.is_set():
                raise PreviewCancelled('image preparation cancelled')
            if _job is not None:
                _job.check()
            out = bytes(output) if process.stdout is not None else None
            err = bytes(errors)
            if text:
                out = out.decode('utf-8', errors='replace') if out is not None else None
                err = err.decode('utf-8', errors='replace')
            result = subprocess.CompletedProcess(command, returncode, out, err)
            if check and result.returncode:
                raise subprocess.CalledProcessError(result.returncode, command, out, err)
            return result
        finally:
            # Helpers have no useful background work after their request ends.
            # Remove under the same lock as signalling, then reap in the worker.
            # close never waits for a worker's process.wait or pipe cleanup.
            with self._process_lock:
                self._stop(process)
                self._active.pop(process, None)
            try:
                process.wait(timeout=2)
            finally:
                for stream in (process.stdin, process.stdout, process.stderr):
                    if stream is not None:
                        stream.close()

    def __call__(self, *args, **kwargs):
        return self.run(*args, **kwargs)


def check_preview_cancelled(run):
    if isinstance(run, (PreviewProcesses, PreviewJob)):
        run.check()


def thumbnail_url(payload: str) -> str:
    """Select the extractor's preferred poster, never video/media payloads."""
    if not isinstance(payload, str):
        raise ValueError('video thumbnail metadata must be JSON text')
    if len(payload.encode('utf-8')) > MAX_METADATA_BYTES:
        raise ValueError('video thumbnail metadata exceeds 1 MiB limit')
    data = json.loads(payload)
    if not isinstance(data, dict) or 'entries' in data or data.get('_type') in {'playlist', 'multi_video'}:
        raise ValueError('video thumbnail metadata is not a single video')
    candidates = [data.get('thumbnail')]
    supplied = data.get('thumbnails')
    if isinstance(supplied, list):
        candidates.extend(row.get('url') for row in reversed(supplied[-32:]) if isinstance(row, dict))
    for url in candidates:
        if not isinstance(url, str) or not 1 <= len(url) <= 8192 or any(ord(char) < 32 for char in url):
            continue
        try:
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme in {'http', 'https'} and parsed.hostname and not parsed.username and not parsed.password:
                return url
        except ValueError:
            continue
    raise ValueError('video thumbnail unavailable')


def png_dimensions(path: str | Path) -> tuple[int, int]:
    with open(path, 'rb') as image:
        header = image.read(24)
    if len(header) != 24 or header[:8] != b'\x89PNG\r\n\x1a\n' or header[12:16] != b'IHDR':
        raise ValueError('image renderer produced an invalid PNG')
    width, height = struct.unpack('>II', header[16:24])
    if not width or not height:
        raise ValueError('image has invalid dimensions')
    return width, height


def source_dimensions(path: Path, run=None) -> tuple[int, int]:
    # Reading the PNG header avoids launching a metadata process. A corrupt
    # payload is still rejected by the converter, not sent to the terminal.
    with path.open('rb') as image:
        is_png = image.read(8) == b'\x89PNG\r\n\x1a\n'
    if is_png:
        return png_dimensions(path)
    result = (run or subprocess.run)(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, timeout=3, check=False)
    properties = dict(re.findall(r'^\s*(pixelWidth|pixelHeight):\s*([0-9]+)\s*$', result.stdout, re.M))
    if result.returncode or set(properties) != {'pixelWidth', 'pixelHeight'}:
        raise ValueError('image dimensions unavailable')
    width, height = int(properties['pixelWidth']), int(properties['pixelHeight'])
    if not width or not height:
        raise ValueError('image has invalid dimensions')
    return width, height


def prepare_preview(source: Path, target: Path, run=None) -> None:
    """Validate and downsize before PNG encoding; target is a staging file."""
    check_preview_cancelled(run)
    if source.stat().st_size > MAX_SOURCE_BYTES:
        raise ValueError('image exceeds 8 MiB input limit')
    width, height = source_dimensions(source, run)
    if width * height > MAX_SOURCE_PIXELS:
        raise ValueError('image exceeds 24 megapixel preview limit; open original')
    resize = ['--resampleHeightWidthMax', str(MAX_PREVIEW_EDGE)] if max(width, height) > MAX_PREVIEW_EDGE else []
    result = (run or subprocess.run)(['sips', '-s', 'format', 'png', *resize, str(source), '--out', str(target)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, timeout=10, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'image conversion failed')
    if target.stat().st_size > MAX_PREVIEW_BYTES:
        raise ValueError('prepared image exceeds 8 MiB preview limit; open original')
    if max(png_dimensions(target)) > MAX_PREVIEW_EDGE:
        raise ValueError('image converter did not respect preview dimensions')


def prepare_local_video_poster(source: Path, target: Path, run=None) -> None:
    """Extract the first frame in a worker, not via the web-video extractor."""
    check_preview_cancelled(run)
    command = [
        'ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
        '-protocol_whitelist', 'file', '-probesize', str(MAX_SOURCE_BYTES),
        '-analyzeduration', '1000000', '-max_pixels', str(MAX_SOURCE_PIXELS),
        '-threads', '1', '-i', str(source), '-map', '0:v:0', '-an', '-sn', '-dn',
        '-frames:v', '1', '-filter_threads', '1', '-vf',
        f"scale=w='min({MAX_PREVIEW_EDGE},iw)':h='min({MAX_PREVIEW_EDGE},ih)'"
        ':force_original_aspect_ratio=decrease:reset_sar=1',
        '-c:v', 'png', '-pix_fmt', 'rgb24', '-threads', '1',
        '-f', 'image2', '-update', '1', '-y', str(target),
    ]
    try:
        result = (run or subprocess.run)(command, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.PIPE, text=True, timeout=5, check=False)
    except FileNotFoundError as error:
        raise RuntimeError('Local video posters need ffmpeg; install it with brew install ffmpeg.') from error
    check_preview_cancelled(run)
    if result.returncode:
        raise RuntimeError(result.stderr.strip().splitlines()[-1] if result.stderr.strip()
                           else 'local video frame unavailable')
    if not target.is_file() or not target.stat().st_size:
        raise ValueError('local video has no readable frame')


class PreviewCache:
    """LRU for session-owned files, bounded by both entries and encoded bytes."""
    def __init__(self, directory: Path, *, max_entries: int = 8, max_bytes: int = MAX_CACHE_BYTES):
        if max_entries < 1 or max_bytes < 1:
            raise ValueError('image cache bounds must be positive')
        self.directory = directory.resolve()
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self.entries: OrderedDict[str, tuple[Path, int]] = OrderedDict()
        self.byte_count = 0

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)

    def get(self, key: str) -> str | None:
        if entry := self.entries.get(key):
            self.entries.move_to_end(key)
            return str(entry[0])
        return None

    def put(self, key: str, value: str, *, protected_path: str | None = None) -> None:
        path = Path(value)
        # Never delete outside the directory this cache was explicitly given.
        if path.parent.resolve() != self.directory or path.is_symlink() or not path.is_file():
            raise ValueError('image result is not a session-owned preview')
        path = self.directory / path.name
        protected = Path(protected_path).resolve() if protected_path else None
        if any(identity != key and entry[0] == path for identity, entry in self.entries.items()):
            raise ValueError('image result is already owned by another cache key')
        size = path.stat().st_size
        if size > self.max_bytes:
            if not any(entry[0] == path for entry in self.entries.values()):
                path.unlink(missing_ok=True)
            raise ValueError('image exceeds preview cache budget')
        previous = self.entries.pop(key, None)
        if previous:
            self.byte_count -= previous[1]
            if previous[0] != path:
                previous[0].unlink(missing_ok=True)
        self.entries[key] = path, size
        self.byte_count += size
        while len(self.entries) > self.max_entries or self.byte_count > self.max_bytes:
            # The displayed image must not be evicted by a completed prefetch.
            victim = next((identity for identity, (candidate, _) in self.entries.items()
                           if identity != key and candidate != protected), key)
            removed, cost = self.entries.pop(victim)
            self.byte_count -= cost
            removed.unlink(missing_ok=True)
            if victim == key:
                raise ValueError('preview cache budget cannot fit the displayed image and this preview')

