"""Paced offline controller workload, not native Ghostty or a zero-leak proof.

Generated cache/images only. Real workers, search, imports, sips and SQLite;
GridWindow captures draw cells and image display is a no-output stub. Optional
Python tracing changes timings. RSS sampling is opt-in and uses only this PID.
"""
import argparse
from collections import deque
import contextlib
import curses
from datetime import datetime, timezone
import gc
import functools
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from unittest import mock
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import reader_work
import cache_jobs
from cache_lease import CacheLease
import ui_writes
from item_store import BodyStore
from benchmarks.queue_counts import native_allocator
from benchmarks.member_steps import member_load
from test_dashboard import GridWindow

NOW = 1791676800
BODY = 'Generated complete text for the session workload. ' * 85
MAX_DURATION_SECONDS = 7200
MAX_LARGE_BODY_CHARS = 16 * 1024 * 1024


def large_text(size, kind):
    unit=('A complete long paragraph for reader preparation. ',
          'A', '<p>A complete structured paragraph.</p>')[kind % 3]
    return (unit*((size+len(unit)-1)//len(unit)))[:size]


def noisy_png(width, height, seed):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rng = random.Random(seed)
    pixels = b''.join(b'\0' + rng.randbytes(width * 3) for _ in range(height))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')


class WorkTimes:
    """Keep tail percentiles bounded, but never forget a session's worst work."""
    def __init__(self, limit=4096):
        self.values, self.count, self.maximum = deque(maxlen=limit), 0, 0

    def add(self, value):
        self.values.append(value)
        self.count += 1
        self.maximum = max(self.maximum, value)

    def report(self):
        values = sorted(self.values)
        if not values:
            return {'samples_total': 0}
        return {'samples_total': self.count, 'samples_retained': len(values),
                'tail_median_ms': round(statistics.median(values), 3),
                'tail_p95_ms': round(values[min(len(values)-1, int(len(values)*.95))], 3),
                'session_max_ms': round(self.maximum, 3)}


class OperationTimes:
    """Bounded inclusive wall/CPU timings from this generated workload."""
    def __init__(self, limit=4096, slow_limit=32, slow_ms=50):
        self.limit, self.slow_ms = limit, slow_ms
        self.work = {}
        self.cpu_work = {}
        self.slow = deque(maxlen=slow_limit)
        self.worst = None
        self.maximum = -1
        self.action = None
        self.turn = {}
        self.cpu_turn = {}
        self.states = {}
        self.key_cpu = WorkTimes(limit)
        self.key_cpu_started = None
        self.recording = True
        self.owner = threading.get_ident()

    def begin(self, action):
        if not self.recording or threading.get_ident() != self.owner:
            return
        self.action = repr(action)
        self.key_cpu_started = time.thread_time()
        self.turn.clear()
        self.cpu_turn.clear()
        self.states.clear()

    def mark(self, name):
        """Record a code-owned state only inside the owner's active key turn."""
        if self.recording and threading.get_ident() == self.owner and self.action is not None:
            self.states[name] = self.states.get(name, 0) + 1

    def wrap(self, name, function):
        work = self.work.setdefault(name, WorkTimes(self.limit))
        cpu_work = self.cpu_work.setdefault(name, WorkTimes(self.limit))

        @functools.wraps(function)
        def timed(*args, **kwargs):
            if not self.recording or threading.get_ident() != self.owner:
                return function(*args, **kwargs)
            started = time.perf_counter()
            cpu_started = time.thread_time()
            try:
                return function(*args, **kwargs)
            finally:
                elapsed = (time.perf_counter()-started)*1000
                cpu_elapsed = (time.thread_time()-cpu_started)*1000
                work.add(elapsed)
                cpu_work.add(cpu_elapsed)
                if self.action is not None:
                    calls, total = self.turn.get(name, (0, 0))
                    self.turn[name] = calls+1, total+elapsed
                    self.cpu_turn[name] = self.cpu_turn.get(name, 0) + cpu_elapsed
        return timed

    def wrap_context(self, name, function, *, state=None):
        """Measure context entrance, not the enclosed controller work or exit.

        ExitStack preserves the original manager's cleanup and exception
        suppression. Ordinary wrap() would time only generator construction.
        """
        def enter(cleanup, args, kwargs):
            return cleanup.enter_context(function(*args, **kwargs))
        entered = self.wrap(name, enter)

        @functools.wraps(function)
        @contextlib.contextmanager
        def timed(*args, **kwargs):
            with contextlib.ExitStack() as cleanup:
                value = entered(cleanup, args, kwargs)
                if state is not None and self.recording and threading.get_ident() == self.owner and self.action is not None:
                    self.mark(state(value))
                yield value
        return timed

    def finish(self, elapsed, *, focus, source):
        if not self.recording or threading.get_ident() != self.owner or self.action is None:
            return
        cpu_elapsed = (time.thread_time()-self.key_cpu_started)*1000
        self.key_cpu.add(cpu_elapsed)
        # Copy only scalars. Never retain frames, rows, payloads or worker calls.
        event = {'milliseconds': round(elapsed, 3), 'generated_raw_key': self.action,
                 'key_thread_cpu_ms': round(cpu_elapsed, 3),
                 'focus_after': focus, 'source_after': source,
                 'states': dict(self.states),
                 'operations': {name: {'calls': calls, 'inclusive_ms': round(total, 3)}
                                for name, (calls, total) in sorted(self.turn.items(),
                                    key=lambda item: item[1][1], reverse=True)},
                 'operation_thread_cpu_ms': {name: round(total, 3) for name, total in self.cpu_turn.items()}}
        if elapsed > self.maximum:
            self.maximum = elapsed
            self.worst = event
        if elapsed >= self.slow_ms:
            self.slow.append(event)
        self.action = None
        self.key_cpu_started = None
        self.turn.clear()
        self.cpu_turn.clear()
        self.states.clear()

    def stop(self):
        self.recording = False
        self.action = None
        self.key_cpu_started = None
        self.turn.clear()
        self.cpu_turn.clear()
        self.states.clear()

    def report(self):
        return {'operation_work': {name: work.report() for name, work in self.work.items()},
                'key_thread_cpu_work': self.key_cpu.report(),
                'operation_thread_cpu_work': {name: work.report() for name, work in self.cpu_work.items()},
                'worst_key_turn': self.worst, 'slow_key_turns': list(self.slow),
                'slow_threshold_ms': self.slow_ms,
                'scope': 'Nested operation timings are inclusive and must not be summed. '
                         'Wall and calling-thread CPU time are separate; CPU excludes waiting and other threads. '
                         'Only a bounded tail of slow turns and one session worst are retained. '
                         'Only the creating UI thread is measured; worker calls are excluded. '
                         'Whole-key CPU includes unwrapped owner work but excludes waiting and other threads; '
                         'it does not identify the cause of a wait. '
                         'Snapshot entry excludes context body/exit. Snapshot waits are explicit owner waits, '
                         'not rendering CPU. State counters cover the active key turn only; status refreshes '
                         'can precede a full draw and do not mean the navigation/action has completed. '
                         'Unwrapped work and OS scheduling may also contribute.'}


def open_fds():
    try:
        entries = list(Path('/dev/fd').iterdir())
    except OSError:
        return None
    # Enumeration can include its own now-closed directory descriptor. Count
    # only descriptors still valid after the directory iterator is closed.
    count = 0
    for entry in entries:
        try:
            os.fstat(int(entry.name))
        except (ValueError, OSError):
            continue
        count += 1
    return count


def process_rss():
    # Installed macOS ps(1) defines rss in 1024-byte units. Do not inspect
    # unrelated/recycled helper PIDs or use cumulative ru_maxrss as current RSS.
    if sys.platform != 'darwin':
        return None
    result = subprocess.run(['/bin/ps', '-o', 'rss=', '-p', str(os.getpid())],
                            capture_output=True, text=True, timeout=2, check=True)
    return int(result.stdout.strip()) * 1024


def bounded_stats(stats):
    if 'max_entries' in stats:
        assert stats['entries'] <= stats['max_entries'], stats
    if 'max_bytes' in stats:
        assert stats['estimated_bytes'] <= stats['max_bytes'], stats
    return stats


def run(seconds=300, records=5000, source_count=8, pace_ms=100, trace=False, output=None, *, attribute=False, large_body_chars=0, sample_rss=False, member_steps=False):
    if type(member_steps) is not bool:
        raise ValueError('member-step attribution must be a boolean')
    attribute=attribute or member_steps
    if not 1 <= seconds <= MAX_DURATION_SECONDS or not 100 <= records <= 15000 or not 2 <= source_count <= 40 or not 20 <= pace_ms <= 1000:
        raise ValueError('seconds 1..7200, records 100..15000, sources 2..40, pace-ms 20..1000')
    if type(large_body_chars) is not int or large_body_chars and not 32768 <= large_body_chars <= 1024*1024:
        raise ValueError('large-body-chars must be zero or an integer in 32768..1048576')
    large_count=sum(1 for index in range(records) if 1 <= index//source_count <= 3) if large_body_chars else 0
    if large_count*large_body_chars > MAX_LARGE_BODY_CHARS:
        raise ValueError('large-body fixture exceeds its 16 Mi-character aggregate budget')
    if type(sample_rss) is not bool:
        raise ValueError('sample_rss must be boolean')
    if not shutil.which('sips'):
        raise RuntimeError('this probe requires the installed macOS sips converter')
    if output is not None and not output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        raise ValueError('probe output must be inside the system temporary directory')
    report = None
    with tempfile.TemporaryDirectory(prefix='signal-dash-session-soak-') as directory, contextlib.ExitStack() as stack:
        def finish_trace():
            if trace and tracemalloc.is_tracing():
                try:
                    gc.collect()
                    if report is not None:
                        report['python_after_resources_closed'] = {
                            'current_bytes': tracemalloc.get_traced_memory()[0], 'forced_gc': True,
                            'top_allocations': [{'file': Path(value.traceback[0].filename).name,
                                'line': value.traceback[0].lineno, 'bytes': value.size, 'blocks': value.count}
                                for value in tracemalloc.take_snapshot().statistics('lineno')[:15]],
                            'scope': 'Tracing began after seed; snapshot after resource close, before fixture-directory removal.'}
                finally:
                    tracemalloc.stop()
        # Last callback: allocation evidence must follow store/connection close.
        stack.callback(finish_trace)
        root = Path(directory)
        inputs = root/'inputs'
        inputs.mkdir()
        pictures = []
        for number in range(8):
            path = inputs/f'image-{number}.png'
            path.write_bytes(noisy_png(1280, 960, number))
            pictures.append(str(path))
        cache = root/'fixture.sqlite3'
        lease = stack.enter_context(CacheLease(cache))
        connection = stack.enter_context(contextlib.closing(dashboard.open_cache(cache)))
        allocator = native_allocator()
        if allocator is not None and allocator.sqlite3_memory_used() <= 0:
            allocator = None
        # Recording Mock objects can retain every call and look like an app leak.
        stack.enter_context(mock.patch.object(dashboard.time, 'time', lambda: NOW))
        sources = [{'id': f'fixture-{number}', 'title': f'Fixture {number}', 'type': 'rss',
                    'url': f'https://fixture.invalid/{number}/feed', 'refresh_minutes': '5',
                    'exclude_title_terms': '["meme"]' if number % 4 == 0 else '[]'} for number in range(source_count)]
        generations = {source['id']: 0 for source in sources}

        def rows(source, generation):
            number = int(source['id'].rsplit('-', 1)[-1])
            items=[{'source': source['title'], 'title': ('Meme ' if index % 19 == 0 else '') + f'Item {source["id"]} #{index:05}',
                     'url': f'https://fixture.invalid/story/{index//3}',
                     'published': datetime.fromtimestamp(NOW-index%7200, timezone.utc).isoformat(),
                     'body': f'<p>OWN_{source["id"]}_{index:05}_V{generation} ' + BODY +
                             (' probehit' if index % 7 == 0 else '') + '</p>',
                     'image': pictures[(index//13) % len(pictures)] if index % 5 == 0 else ''}
                    for index in range(number, records, source_count)]
            # These are trusted generated dictionaries, not remote feed data.
            # Leave them untyped so owned local image fixtures are admitted;
            # real RSS items must keep rejecting file paths/URIs in their body.
            if large_body_chars:
                value=large_text(large_body_chars,number)
                for position in (1,2,3):
                    if position>=len(items):
                        continue
                    index=number+position*source_count
                    token=f'OWN_{source["id"]}_{index:05}_V{generation}'
                    end='END_'+token
                    items[position].update(body=f'<p>{token} {value}</p><p>{end}</p>',
                                           _soak_token=token,_soak_end=end)
            return items

        for source in sources:
            dashboard.cache_items(connection, source['id'], rows(source, 0), retain_days=30)
        with connection:
            connection.execute('UPDATE items SET read=(position%4=0),saved=(position%7=0),hidden=(position%29=0)')
        bodies = stack.enter_context(contextlib.closing(BodyStore(connection)))
        store = stack.enter_context(contextlib.closing(dashboard.make_queue_store(connection, sources, bodies)))
        for source in sources:
            source['_items'], source['_display_items'] = store.rows(source_id=source['id'], raw=True), store.rows(source_id=source['id'])
            dashboard.load_source_state(connection, source)
        dashboard.add_combined_views(sources, store)
        workers, samples = [], []
        pulses, draws = WorkTimes(), WorkTimes()
        attribution = OperationTimes() if attribute else None
        counts = {'draws': 0, 'actions': 0, 'searches': 0, 'refreshes': 0, 'imports': 0,
                  'image_shows': 0, 'own_body_checks': 0, 'large_body_checks':0,
                  'reader_jobs_started':0,'reader_jobs_completed':0,'reader_jobs_cancelled':0,
                  'reader_jobs_unreadable':0,'reader_pending_draws':0}
        original_worker, original_draw = dashboard.BackgroundWorker.__init__, dashboard.draw
        original_commit = dashboard.commit_source_refresh
        original_prepare = reader_work.prepare
        started = time.perf_counter()
        processor = time.process_time()
        active_allocations = []

        def worker(self, *args, **kwargs):
            original_worker(self, *args, **kwargs)
            workers.append(self)

        def refresh(source, state=None, force=False):
            identity = source['id']
            generations[identity] += 1
            value = rows(source, generations[identity])
            return dashboard.SourceRefresh(value, dashboard.source_request_key(source), attempt_key='fixture')

        def commit(*args, **kwargs):
            changed = original_commit(*args, **kwargs)
            counts['imports'] += bool(changed)
            return changed

        def prepare(job,*args):
            counts['reader_jobs_started']+=1
            try:
                outcome=original_prepare(job,*args)
            except Exception:
                counts['reader_jobs_unreadable']+=1
                raise
            if job.cancelled.is_set():
                counts['reader_jobs_cancelled']+=1
            elif isinstance(outcome,reader_work.BodyOutcome) and outcome.readable:
                counts['reader_jobs_completed']+=1
            else:
                counts['reader_jobs_unreadable']+=1
            return outcome

        class SilentImage:
            key = None
            def show(self, path, pane):
                dashboard.png_dimensions(path)
                self.key = (path, pane)
                counts['image_shows'] += 1
                return True
            def clear(self):
                self.key = None

        class Window(GridWindow):
            def __init__(self):
                super().__init__(180, 40)
                self.keys = deque()
                self.wait_ms = 100
                self.next_action = time.perf_counter()
                self.phase = 0
                self.last_key_at = None
                self.search_toggle = False
                self.typed = deque()
                self.actions = [
                    '\x1b[<0;3;3M', '\x1b[<0;45;10M', '\x1b[<65;45;10M', '\x1b[C',
                    '\x1b[<65;120;10M', '\x1b[<64;120;10M', '\x1b[D', 'j', 's', 's', 'm',
                    '/', '/', '\x1b[<0;3;4M', '\x1b[<0;45;10M', 'j', '\x1b[C', '\x1b[D',
                    '\x1b[<0;3;9M', 'r', '\x1b[<0;45;10M', 'j', '\x1b[C', ']', '[',
                    '\x1b[<65;120;10M', '\x1b[<64;120;10M', '\x1b[D', 's', 's', 'x',
                    '\x1b[<0;3;5M', '\x1b[<0;45;3M', '\x1b[C', '\x1b[D',
                    '\x1b[<0;3;3M', 'f', 'f', 'G', 'g',
                ]
            def timeout(self, value): self.wait_ms = value
            def keypad(self, value): pass
            def clearok(self, value): pass
            def bkgd(self, *args): pass
            def move(self, *args): pass
            def refresh(self):
                if attribution:
                    attribution.mark('status_refresh_before_full_draw')
                return super().refresh()
            def get_wch(self):
                if not self.typed:
                    counts['searches'] += 1
                    self.search_toggle = not self.search_toggle
                    self.typed.extend('probehit\n' if self.search_toggle else '\n')
                return self.typed.popleft()
            def getch(self):
                if self.keys:
                    return self.keys.popleft()
                if self.wait_ms in (0, 5, 40):
                    return -1
                now = time.perf_counter()
                if now-started >= seconds:
                    if trace and not active_allocations:
                        active_allocations.append({'current_bytes': tracemalloc.get_traced_memory()[0],
                            'top_allocations': [{'file': Path(value.traceback[0].filename).name,
                                'line': value.traceback[0].lineno, 'bytes': value.size, 'blocks': value.count}
                                for value in tracemalloc.take_snapshot().statistics('lineno')[:15]]})
                    return ord('q')
                delay = self.next_action-now
                if delay > 0:
                    time.sleep(min(delay, max(.001, self.wait_ms/1000)))
                    if time.perf_counter() < self.next_action:
                        return -1
                action = self.actions[self.phase % len(self.actions)]
                self.phase += 1
                counts['actions'] += 1
                counts['refreshes'] += action == 'r'
                self.next_action = time.perf_counter()+pace_ms/1000
                self.last_key_at = time.perf_counter()
                if attribution:
                    attribution.begin(action)
                self.keys.extend(map(ord, action))
                return self.keys.popleft()

        window = Window()
        next_sample = started

        def snapshot(frame):
            caches = {name: bounded_stats(value) for name, value in dashboard.content_cache_stats().items()}
            bounded_stats(bodies.cache_stats())
            bounded_stats(store.cache_stats())
            images = frame['image_cache']
            assert len(images) <= images.max_entries and images.byte_count <= images.max_bytes
            pending = {str(index): len(value.pending) for index, value in enumerate(workers)}
            assert all(value.max_pending is None or len(value.pending) <= value.max_pending for value in workers)
            layout=frame['reader_layout']
            preparation=layout._preparation
            return {'seconds': round(time.perf_counter()-started, 2), 'rss_bytes': process_rss() if sample_rss else None,
                    'traced_python_bytes': tracemalloc.get_traced_memory()[0] if trace else None,
                    'sqlite_allocator_bytes': allocator.sqlite3_memory_used() if allocator else None,
                    'open_fds': open_fds(), 'python_threads': threading.active_count(), 'workers': len(workers), 'pending': pending,
                    'active_image_helpers': len(frame['image_processes']._active),
                    'image_entries': len(images), 'image_bytes': images.byte_count,
                    'body_cache': bodies.cache_stats(), 'queue_cache': store.cache_stats(),
                    'reader_pending':layout.pending,'reader_lines':len(layout.lines),
                    'reader_worker_pending':len(preparation.worker.pending) if preparation and preparation.worker else 0,
                    'content_caches': caches, 'counters': counts.copy()}

        def draw(*args, **kwargs):
            nonlocal next_sample
            frame = vars(sys._getframe(1).f_locals['self'])
            before = time.perf_counter()
            result = original_draw(*args, **kwargs)
            draws.add((time.perf_counter()-before)*1000)
            counts['draws'] += 1
            if window.last_key_at is not None:
                elapsed = (time.perf_counter()-window.last_key_at)*1000
                pulses.add(elapsed)
                if attribution:
                    attribution.finish(elapsed, focus=frame['focus'],
                                       source=sources[frame['source_selected']]['id'])
                window.last_key_at = None
            items, selected = args[3:5]
            if items and args[8] == 'post' and not frame['search_results'].pending and args[6] != 'health':
                item = items[selected]
                if item.get('_kind') != 'health' and not frame['search_results'].error:
                    reference = item.get('_body_ref')
                    layout=frame['reader_layout']
                    if layout.pending:
                        assert not layout.readable,'loading body became readable'
                        counts['reader_pending_draws']+=1
                    elif reference and layout.readable and layout.lines:
                        # Read after actual draw: correctness checks cannot warm
                        # the body before measuring its normal rendering path.
                        token=item.get('_soak_token')
                        if not token:
                            with contextlib.closing(connection.execute('SELECT data FROM items WHERE source_id=? AND item_id=?',
                                                                     (reference.source_id, reference.item_id))) as cursor:
                                payload = json.loads(cursor.fetchone()[0])
                            token = payload['body'].split(' ', 1)[0].removeprefix('<p>')
                        assert any(token in line for line,_ in layout.lines), 'reader borrowed or retained another body'
                        if item.get('_soak_end'):
                            assert any(item['_soak_end'] in line for line,_ in layout.lines),'complete reader lost the end of its body'
                            counts['large_body_checks']+=1
                        counts['own_body_checks'] += 1
            if time.perf_counter() >= next_sample:
                sample = snapshot(frame)
                samples.append(sample)
                print(json.dumps({'sample': sample}), flush=True)
                next_sample = time.perf_counter()+10
            return result

        stack.enter_context(mock.patch.object(dashboard.BackgroundWorker, '__init__', worker))
        # Retain the actual worker preparation/fairness wrapper. Only replace
        # provider loading with complete generated records.
        stack.enter_context(mock.patch.object(dashboard, 'refresh_source', refresh))
        stack.enter_context(mock.patch.object(dashboard, 'commit_source_refresh', commit))
        stack.enter_context(mock.patch.object(reader_work,'prepare',prepare))
        def forbidden(*args, **kwargs):
            raise AssertionError('network forbidden')
        def no_op(*args, **kwargs):
            pass
        stack.enter_context(mock.patch.object(dashboard, 'fetch_url', forbidden))
        stack.enter_context(mock.patch.object(dashboard, 'InlineImage', SilentImage))
        stack.enter_context(mock.patch.object(dashboard, 'clear_terminal_graphics', no_op))
        stack.enter_context(mock.patch.object(dashboard, 'set_terminal_mouse', no_op))
        stack.enter_context(mock.patch.object(dashboard, 'draw', draw))
        if attribution:
            targets = (
                (dashboard, 'commit_source_refresh', 'source_commit'),
                (dashboard.queue_store.QueueStore, 'source_snapshot', 'source_count_snapshot'),
                (dashboard.queue_store.QueueStore, 'source_changed', 'source_count_delta'),
                (dashboard.queue_store.QueueStore, 'flags_changed', 'flag_count_delta'),
                (dashboard.queue_store.QueueStore, '_count_values', 'queue_recount'),
                (dashboard.queue_store.QueueStore, '_today_count_values', 'today_recount'),
                (dashboard.queue_store.QueueStore, 'tick', 'queue_clock'),
                (dashboard.queue_store.QueueStore, 'page', 'queue_page'),
                (dashboard.queue_store.QueueStore, '_page_keys', 'page_keys'),
                (dashboard.queue_store.QueueStore, 'load_keys', 'page_members'),
                (dashboard.queue_store.QueueStore, 'page_cost', 'page_cost'),
                (dashboard.queue_store.QueueRows, 'find_index', 'selection_lookup'),
                (dashboard, 'selected_item_index', 'restore_selection'),
                (dashboard.ReaderLayout, 'render', 'reader_layout'),
                (dashboard.queue_search.QueueSearch, 'update', 'search_update'),
                (dashboard.PreviewProcesses, 'keep', 'image_cancel'),
                (ui_writes.Writes, 'wait', 'snapshot_wait'),
                (ui_writes.Writes, 'poll', 'write_receipts'),
                (dashboard.metadata_pages.Pages, 'ensure', 'metadata_handoff'),
            )
            for target, method, name in targets:
                function=getattr(target,method)
                stack.enter_context(mock.patch.object(target, method,
                    member_load(attribution,function) if member_steps and name=='page_members' else
                    attribution.wrap(name,function)))
            stack.enter_context(mock.patch.object(ui_writes.Writes, 'frame',
                attribution.wrap_context('snapshot_frame_enter', ui_writes.Writes.frame,
                    state=lambda value: 'snapshot_ready' if value.ready else 'snapshot_not_ready')))
            original_draw = attribution.wrap('draw', original_draw)
        stack.enter_context(mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True))
        stack.enter_context(mock.patch.object(curses, 'curs_set', no_op))
        stack.enter_context(mock.patch.object(curses, 'echo', no_op))
        stack.enter_context(mock.patch.object(curses, 'noecho', no_op))
        if trace:
            tracemalloc.start()
        catalog = cache_jobs.Catalog.freeze(sources, store.settings, dashboard.filter_values)
        helpers = cache_jobs.Helpers(dashboard.commit_source_refresh, dashboard.SourceRefresh,
                                     dashboard.record_source_error, dashboard.load_source_state)
        writes = ui_writes.Writes(cache, catalog, helpers, store, sources,
                                 cache_jobs.View(False, store.cutoff), pin=lease.pin())
        try:
            dashboard.run_ui(window, sources, connection, 'Generated session workload', bodies, store, None,
                             writes=writes)
        finally:
            if attribution:
                attribution.stop()
            try:
                for value in workers:
                    value.close()
                    for thread in value.threads:
                        thread.join(3)
            finally:
                closed = writes.close(3)
                dashboard.clear_content_caches()
        writer_state = {'closed_cleanly': closed, 'stopped': writes.writer.stopped.is_set(),
                        'connection_closed': writes.writer.connection_closed.is_set(),
                        'pending': writes.pending, 'fatal': writes.fatal}
        assert closed and writer_state['stopped'] and writer_state['connection_closed'], 'queued writer did not close'
        assert not writes.pending and not writes.fatal, 'queued writer retained work or failed'
        assert all(value.closed and not value.pending and not any(thread.is_alive() for thread in value.threads) for value in workers)
        assert not any(source.get('_error') for source in sources if source['type'] != 'combined'), 'fixture source failed to refresh'
        assert counts['imports'] > 0, 'workload did not exercise a real source commit'
        if large_body_chars:
            assert counts['reader_jobs_started']>0 and counts['reader_pending_draws']>0,'large-reader path was not exercised'
            assert counts['reader_jobs_completed']>0 and counts['large_body_checks']>0,'no complete large body was verified'
        assert counts['reader_jobs_started']==sum(counts[name] for name in
            ('reader_jobs_completed','reader_jobs_cancelled','reader_jobs_unreadable')),'reader jobs did not settle'
        # Closing drains accepted writes. Adopt that final committed epoch
        # before comparing counts, rather than reading stale UI metadata.
        with writes.frame() as frame:
            assert frame.ready, 'final queued snapshot did not match the owned database'
            assert store.counts() == store._count_values(), 'incremental badges differ from full count'
        report = {'python': sys.version.split()[0], 'sqlite': dashboard.sqlite3.sqlite_version,
                  'member_step_attribution':member_steps,
                  'records': records, 'sources': source_count, 'duration_seconds': round(time.perf_counter()-started, 2),
                  'pace_ms': pace_ms, 'tracing': trace, 'samples': samples, 'counters': counts,
                  'large_body_chars':large_body_chars,'large_fixture_articles':large_count,
                  'draw_work': draws.report(), 'key_to_draw_work': pulses.report(),
                  'parent_cpu_seconds': round(time.process_time()-processor, 3),
                  'reaped_children_cpu_seconds': None,
                  'writer_mode': 'leased queued', 'writer': writer_state, 'rss_sampling': sample_rss,
                  'workers_closed': True, 'full_count_parity': True,
                  'active_allocations_at_exit': active_allocations,
                  'scope': 'Generated disposable cache, real workers/search/imports/sips, paced raw keys/SGR through actual controller. '
                           'Normal leased queued writer; GridWindow and silent image placement. RSS is opt-in; child CPU is not sampled. '
                           'Input timings start when an adaptive generated raw packet is supplied to getch, not at an independent '
                           'arrival/decode boundary; automatic deadline-quit polling is excluded. Instrumented timings, not native '
                           'Ghostty input/paint, public network, video/audio/FPS or proof of no leaks. '
                           'Only the measured duration applies; publication clock is fixed and sample reports are retained.'}
        if attribution:
            report['attribution'] = attribution.report()
    assert not root.exists(), 'session-owned fixture directory survived cleanup'
    gc.collect()
    report['after_cleanup'] = {'rss_bytes': process_rss() if sample_rss else None, 'sqlite_allocator_bytes': allocator.sqlite3_memory_used() if allocator else None,
                               'open_fds': open_fds(), 'python_threads': threading.active_count(), 'forced_gc': True}
    if output is not None:
        output.write_text(json.dumps(report, indent=2)+'\n')
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=float, default=300)
    parser.add_argument('--records', type=int, default=5000)
    parser.add_argument('--sources', type=int, default=8)
    parser.add_argument('--pace-ms', type=float, default=100)
    parser.add_argument('--trace', action='store_true')
    parser.add_argument('--attribute', action='store_true', help='bounded inclusive operation/slow-turn timings (adds overhead)')
    parser.add_argument('--attribute-members', action='store_true', help='also attribute member cursor execute/step/fetch work; implies --attribute and adds per-row measurement overhead')
    parser.add_argument('--sample-rss', action='store_true', help='opt in to own-PID ps RSS sampling; not required for controller checks')
    parser.add_argument('--large-body-chars',type=int,default=0,help='sparse large readers: 0 or 32768..1048576 chars, aggregate at most 16 Mi characters')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = run(args.seconds, args.records, args.sources, args.pace_ms, args.trace, args.output,
                 attribute=args.attribute,large_body_chars=args.large_body_chars,sample_rss=args.sample_rss,
                 member_steps=args.attribute_members)
    print(json.dumps({'result': report}), flush=True)


if __name__ == '__main__':
    main()
