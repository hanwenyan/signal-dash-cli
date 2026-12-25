"""One cancellable large-body preparation, never a second article-history cache.

Jobs contain immutable addresses or an already-owned in-memory body, not a UI
SQLite connection. Worker reads close before parsing; derived global caches and
terminal state are never touched. Only the current/latest request is admitted.
"""
import contextlib
from dataclasses import dataclass, field
import re
import sqlite3
import textwrap
import threading
import time
import cell_text
import read_priority

from item_store import BodyReference, BodyStore, BodyUnavailable, body_digest, item_body


ASYNC_RECORD_BYTES = 32 * 1024
_SCAN_CHARS = 8192
_WORK_BURST_SECONDS = .002
_WORK_PAUSE_SECONDS = .00025
_SPACES = re.compile(' +')
_DASHES = re.compile('-+')
_WORD_PUNCT = re.compile(r'''[\w!"'&.,?]\Z''')
# TextWrapper's single-hyphen boundary: fixed lookbehind and at most three
# lookahead characters, never a regex search over the whole long token.
_HYPHEN_BREAK = re.compile(r'(?:(?<=[^\d\W]{2}-)|(?<=[^\d\W]-[^\d\W]-))(?=[^\d\W]-?[^\d\W])')


class ReaderCancelled(RuntimeError):
    pass


@dataclass
class BodyJob:
    width: int
    uri: str = ''
    source_id: str = ''
    item_id: str = ''
    digest: str = ''
    body: str | None = None
    hint: str = ''
    cancelled: threading.Event = field(default_factory=threading.Event)

    def check(self):
        if self.cancelled.is_set():
            raise ReaderCancelled('article preparation superseded')


@dataclass(frozen=True)
class BodyOutcome:
    lines: tuple
    reusable: bool = True
    readable: bool = True


class _ReaderCheck:
    """Keep a busy reader from repeatedly winning foreground SQLite handoffs.

    This is used only by off-thread preparation, not synchronous small layouts.
    Checkpoints are a cooperative CPU budget, not a hard latency deadline.
    """
    def __init__(self, job):
        self.job = job
        self.next_yield = time.monotonic() + _WORK_BURST_SECONDS

    def __call__(self):
        self.job.check()
        if time.monotonic() >= self.next_yield:
            read_priority.checkpoint()
            self.job.check()
            time.sleep(_WORK_PAUSE_SECONDS)
            self.job.check()  # Navigation/quit may arrive while yielding.
            self.next_yield = time.monotonic() + _WORK_BURST_SECONDS


class _Wrapper(textwrap.TextWrapper):
    """Default wrap semantics, with bounded tokenization and cancellation.

    Standard tokenization handles short, whitespace-bounded batches. Long tokens
    use the same hyphen boundaries without one uninterruptible paragraph regex.
    Only reader defaults are supported, not indent/max-lines/custom options.
    """
    def __init__(self, width, check):
        super().__init__(width=width)
        self.check = check

    def _run_end(self, pattern, text, start, end):
        while start < end:
            self.check()
            stop = min(start + _SCAN_CHARS, end)
            match = pattern.match(text, start, stop)
            if not match:
                break
            start = match.end()
            if start < stop:
                break
        return start

    def _split_word(self, text, start, end, chunks):
        """Split one long non-space token using TextWrapper's default rules."""
        head = cursor = start
        while cursor < end:
            self.check()
            stop = min(cursor + _SCAN_CHARS, end)
            hyphen = text.find('-', cursor, stop)
            if hyphen < 0:
                cursor = stop
                continue
            tail = self._run_end(_DASHES, text, hyphen, end)
            if tail - hyphen > 1:
                if (hyphen > start and tail < end and
                        _WORD_PUNCT.fullmatch(text[hyphen-1]) and
                        (text[tail].isalnum() or text[tail] == '_')):
                    if head < hyphen:
                        chunks.append(text[head:hyphen])
                    chunks.append(text[hyphen:tail])
                    head = tail
            elif hyphen > head and _HYPHEN_BREAK.match(text, tail, min(tail+3, end)):
                chunks.append(text[head:tail])
                head = tail
            cursor = tail
        if head < end:
            chunks.append(text[head:end])

    def _split(self, text):
        # TextWrapper calls this after default whitespace normalization, so its
        # six recognized whitespace characters have all become ASCII spaces.
        if len(text) <= _SCAN_CHARS:
            return super()._split(text)
        chunks, cursor, end = [], 0, len(text)
        while cursor < end:
            self.check()
            if text[cursor] == ' ':
                tail = self._run_end(_SPACES, text, cursor, end)
                chunks.append(text[cursor:tail])
                cursor = tail
                continue
            stop = min(cursor + _SCAN_CHARS, end)
            if stop == end:
                chunks.extend(super()._split(text[cursor:]))
                break
            space = text.rfind(' ', cursor, stop)
            if space >= cursor:
                batch = text[cursor:space].rstrip(' ')
                chunks.extend(super()._split(batch))
                cursor += len(batch)
                continue
            tail = stop
            while tail < end:
                self.check()
                stop = min(tail + _SCAN_CHARS, end)
                space = text.find(' ', tail, stop)
                if space >= 0:
                    tail = space
                    break
                tail = stop
            self._split_word(text, cursor, tail, chunks)
            cursor = tail
        self.check()
        return chunks

    def _visible_end(self, text):
        """Find the last non-whitespace once, without a long uninterruptible scan."""
        if len(text) <= _SCAN_CHARS:
            return len(text.rstrip())
        if not text[-1].isspace():
            return len(text)
        stop = len(text)
        while stop:
            self.check()
            start = max(0, stop - _SCAN_CHARS)
            visible = text[start:stop].rstrip()
            if visible:
                return start + len(visible)
            stop = start
        return 0

    def _wrap_chunks(self, chunks):
        if self.width <= 0:
            raise ValueError('reader width must be positive')
        chunks.reverse()
        lines = []
        offset, visible_end = 0, None
        while chunks:
            self.check()
            current, used = [], 0
            if lines:
                if visible_end is None:
                    visible_end = self._visible_end(chunks[-1])
                if offset >= visible_end:
                    chunks.pop()
                    offset, visible_end = 0, None
            while chunks and used + len(chunks[-1]) - offset <= self.width:
                chunk = chunks.pop()
                tail = chunk[offset:] if offset else chunk
                used += len(tail)
                current.append(tail)
                offset, visible_end = 0, None
            if chunks and len(chunks[-1]) - offset > self.width:
                # Keep the original token; copying its shrinking suffix per
                # line is quadratic. Let stdlib handle only a line-sized prefix
                # so hyphen breaks and Python-version whitespace rules agree.
                prefix = chunks[-1][offset:offset + self.width + 1]
                remainder = [prefix]
                self._handle_long_word(remainder, current, used, self.width)
                offset += len(prefix) - len(remainder[-1])
            if current and not current[-1].strip():
                current.pop()
            if current:
                lines.append(''.join(current))
        self.check()
        return lines


def wrap_body(text, width, check):
    wrapper, lines = _Wrapper(width, check), []
    for paragraph in text.splitlines():
        check()
        wrapped = cell_text.wrap(paragraph, width, check=check) if cell_text.is_wide(paragraph) else wrapper.wrap(paragraph)
        lines.extend((line, 0) for line in (wrapped or ['']))
        lines.append(('', 0))
    check()
    return tuple(lines)


def prepare(job, extract_text):
    try:
        job.check()
        body = job.body
        if body is None:
            with contextlib.closing(sqlite3.connect(job.uri, uri=True, timeout=.05)) as connection:
                connection.execute('PRAGMA query_only = ON')
                connection.execute('PRAGMA cache_size = -1024')
                connection.set_progress_handler(lambda: int(job.cancelled.is_set()), 2000)
                with contextlib.closing(BodyStore(connection, max_entries=0, max_bytes=0)) as store:
                    body = store.read(job.source_id, job.item_id, job.digest, validate_current=True)
            # No read transaction/connection survives expensive parsing.
        job.check()
        if job.digest and body_digest(body) != job.digest:
            raise BodyUnavailable('This item changed or is unavailable. Select it again or refresh the source.')
        substituted = not body.strip() and bool(job.hint)
        check = _ReaderCheck(job)
        text = extract_text(job.hint if substituted else body, check)
        return BodyOutcome(wrap_body(text, job.width, check), reusable=not substituted)
    except ReaderCancelled:
        return None
    except (BodyUnavailable, sqlite3.Error, TypeError, ValueError):
        if job.cancelled.is_set():
            return None
        message = 'Article cache could not be read. Select it again or press r to refresh.'
        try:
            return BodyOutcome(wrap_body(message, job.width, job.check), reusable=False, readable=False)
        except ReaderCancelled:
            return None


def request(item, width, hint=''):
    """Avoid loading/decoding a disk body on the UI merely to classify its size."""
    reference = item.get('_body_ref')
    if isinstance(reference, BodyReference):
        try:
            size = reference.store.record_bytes(reference.source_id, reference.item_id)
        except (BodyUnavailable, sqlite3.Error):
            return None  # Existing synchronous error handling is small/retryable.
        if size < ASYNC_RECORD_BYTES:
            return None
        uri = reference.store.readonly_uri
        return BodyJob(width, uri, reference.source_id, reference.item_id, reference.digest,
                       None if uri else item_body(item), hint)
    body = item.get('body', '')
    if len(body) < ASYNC_RECORD_BYTES:
        return None
    return BodyJob(width, body=body, hint=hint)


class BodyPreparation:
    def __init__(self, worker_factory, extract_text):
        self.worker_factory, self.extract_text = worker_factory, extract_text
        self.worker = self.job = self.outcome = self.stamp = None
        self.generation = 0
        self.submitted = False
        self.closed = False

    def clear(self):
        if self.job:
            self.job.cancelled.set()
        self.generation += 1
        self.job = self.outcome = self.stamp = None
        self.submitted = False
        if self.worker:
            self.worker.poll()  # Drop completed obsolete payloads immediately.

    def close(self):
        self.clear()
        self.closed = True
        if self.worker:
            self.worker.close()

    def start(self, stamp, job):
        if self.closed:
            raise RuntimeError('reader preparation is closed')
        self.clear()
        self.stamp, self.job = stamp, job
        if self.worker is None:
            self.worker = self.worker_factory(max_pending=2)
        self.poll()

    def poll(self):
        if not self.worker or self.closed:
            return False
        for result in self.worker.poll():
            if result.key != ('reader-body', str(self.generation)) or self.job is None:
                continue
            if result.error or not isinstance(result.value, BodyOutcome):
                self.outcome = BodyOutcome(wrap_body('Article preparation failed. Select it again or press r to refresh.',
                                                    self.job.width, lambda: None), False, False)
            else:
                self.outcome = result.value
        if self.job is not None and not self.submitted:
            self.submitted = self.worker.submit(('reader-body', str(self.generation)), prepare, self.job,
                                                self.extract_text, replace_queued=True)
        return self.outcome is not None
