"""Collect a deadline-bound refresh cohort and publish one committed snapshot."""
import pickle
import tempfile
import threading
import time

import cache_jobs


STAGE_THRESHOLD = 256 * 1024
STAGE_BUDGET = 512 * 1024 * 1024  # Conservative prepared-size accounting.
REFRESH_DEADLINE = 120


class Staging:
    """Large public snapshots live in anonymous files between fetch and commit."""

    def __init__(self, limit=STAGE_BUDGET):
        self.limit = limit
        self.retained_bytes = 0
        self.lock = threading.Lock()

    def _release(self, stream, size):
        try:
            if stream is not None:
                stream.close()
        except OSError:
            pass
        finally:
            with self.lock:
                self.retained_bytes -= size

    def store(self, command):
        if not isinstance(command, cache_jobs.Refresh) or command.retained_bytes < STAGE_THRESHOLD:
            return command
        size = command.retained_bytes
        attempt_key = command.attempt_key or command.request_key
        with self.lock:
            if self.retained_bytes + size > self.limit:
                return cache_jobs.Failure(command.source_id,
                    'Refresh staging limit reached; cached items retained. r Retry.', attempt_key)
            self.retained_bytes += size
        stream = None
        try:
            # POSIX TemporaryFile is unlinked. The worker writes only the
            # app's frozen snapshot. The writer never reads a supplied path.
            stream = tempfile.TemporaryFile()
            pickle.dump(command, stream, protocol=pickle.HIGHEST_PROTOCOL)
            stream.flush()
        except (OSError, pickle.PicklingError):
            self._release(stream, size)
            return cache_jobs.Failure(command.source_id,
                'Could not stage refresh; cached items retained. r Retry.', attempt_key)
        return cache_jobs.StagedRefresh(command.source_id, attempt_key, stream,
                                        lambda file: self._release(file, size))


class Cycle:
    def __init__(self, *, max_bytes=cache_jobs.MAX_REFRESH_BATCH_BYTES, deadline=REFRESH_DEADLINE,
                 clock=time.monotonic):
        if type(max_bytes) is not int or not 0<=max_bytes<=cache_jobs.MAX_REFRESH_BATCH_BYTES:
            raise ValueError('invalid refresh batch budget')
        self.max_bytes=max_bytes
        self.members={}
        self.results={}
        self.retained_bytes=0
        self.writing=False
        self.deadline, self.clock = deadline, clock
        self.expires = None

    def join(self, identities):
        if not self.writing:
            for identity in identities:self.members.setdefault(identity,None)
            if self.members and self.expires is None:
                self.expires = self.clock() + self.deadline

    def add(self, command):
        if not isinstance(command,(cache_jobs.Refresh,cache_jobs.StagedRefresh,cache_jobs.Failure)):raise ValueError('invalid refresh result')
        if self.writing or command.source_id not in self.members or command.source_id in self.results:
            raise ValueError('refresh result does not belong to this collecting batch')
        if isinstance(command,cache_jobs.Refresh):
            if self.retained_bytes+command.retained_bytes>self.max_bytes:
                command=cache_jobs.Failure(command.source_id,
                    'Refresh batch memory limit reached; cached items retained. Open this source and press r to retry.',
                    command.attempt_key or command.request_key)
            else:self.retained_bytes+=command.retained_bytes
        self.results[command.source_id]=command

    def expired(self):
        return not self.writing and self.expires is not None and self.clock() >= self.expires

    def missing(self):
        return tuple(identity for identity in self.members if identity not in self.results)

    @property
    def ready(self):
        return bool(self.members) and not self.writing and len(self.results)==len(self.members)

    def packet(self):
        if not self.ready:raise ValueError('refresh batch is not ready')
        return cache_jobs.RefreshBatch(tuple(self.results[identity] for identity in self.members))

    def submitted(self):
        if not self.ready:raise ValueError('refresh batch is not ready')
        self.writing=True
        self.results.clear()  # The admitted writer now owns the payload.
        self.retained_bytes=0

    def clear(self):
        for command in self.results.values():
            if isinstance(command, cache_jobs.StagedRefresh):
                command.close()
        self.members.clear()
        self.results.clear()
        self.retained_bytes=0
        self.writing=False
        self.expires=None


def summary(effects):
    failed=sum(bool(effect.error) for effect in effects)
    changed=sum(effect.changed for effect in effects)
    count=len(effects)
    if failed and count==1:return f'Refresh failed: {effects[0].error}'
    first_error=next((effect.error for effect in effects if effect.error),'')
    suffix=f' {failed} failed: {first_error} i Source health.' if failed else ''
    return f"Refresh complete: {count} source{'s' if count!=1 else ''} checked; {changed} updated."+suffix
