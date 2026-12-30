"""Read and saved marks made on the phone, handed to whichever process owns the cache.

Only the holder of the cache lock may write. The phone service applies a mark
itself when the lock is free. Otherwise it leaves a small file here and the
running dashboard applies it through its normal writer. A file is removed only
after its mark is committed, and applying one twice changes nothing.
"""
import json
import os
from pathlib import Path
import time

import cache_jobs
import flag_writes
from hide_undo import HideUndo

KINDS = ('read', 'unread', 'save', 'unsave')
MAX_TARGETS = 2000
MAX_BYTES = 2 * 1024 * 1024
POLL_SECONDS = 0.3
UPDATE_SECONDS = 40  # Longer than one feed update by the phone service.


def folder(cache):
    cache = Path(cache).resolve()
    return cache.with_name(cache.name + '.marks')


def command(kind, targets):
    """targets are (source, item, story receipt) of the posts the phone showed."""
    targets = tuple(tuple(target) for target in targets)
    if kind not in KINDS or not 0 < len(targets) <= MAX_TARGETS:
        raise ValueError('invalid phone mark')
    checked = cache_jobs.ReadAll(targets)  # Also validates every receipt.
    if kind == 'read':
        return checked
    if kind == 'unread':
        return cache_jobs.Undo(tuple(target[:2] for target in targets), 'read')
    return flag_writes.FlagWrite('saved', kind == 'save', tuple(flag_writes.FlagTarget(*target[:2]) for target in targets))


def apply(connection, mark):
    """For a caller that holds the cache lock and has no writer thread."""
    if isinstance(mark, cache_jobs.ReadAll):
        flag_writes.mark_all_read(connection, mark.targets)
    elif isinstance(mark, cache_jobs.Undo):
        undo = HideUndo()
        undo.remember(mark.targets, mark.flag)
        undo.restore(connection)
    else:
        flag_writes.apply(connection, mark)


def leave(directory, kind, targets):
    command(kind, targets)
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f'{time.time_ns():020d}.json'
    write(path, kind, targets)
    return path


def write(path, kind, targets):
    partial = path.with_suffix('.partial')
    partial.unlink(missing_ok=True)
    descriptor = os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with open(descriptor, 'w', encoding='utf-8') as file:
        json.dump({'kind': kind, 'targets': targets}, file)
    os.replace(partial, path)


def waiting(directory):
    """(path, kind, targets) oldest first. Unreadable files are dropped, not retried."""
    try:
        paths = sorted(path for path in directory.iterdir() if path.suffix == '.json')
    except OSError:
        return []
    found = []
    for path in paths:
        try:
            if path.is_symlink() or path.stat().st_size > MAX_BYTES:
                raise ValueError('not a phone mark')
            data = json.loads(path.read_text(encoding='utf-8'))
            command(data['kind'], data['targets'])
            found.append((path, data['kind'], data['targets']))
        except (ValueError, TypeError, KeyError):
            path.unlink(missing_ok=True)
        except OSError:
            continue
    return found


def updating(cache):
    """Is the phone service holding the cache lock to update feeds?"""
    try:
        return time.time() - (folder(cache) / 'updating').stat().st_mtime < UPDATE_SECONDS
    except OSError:
        return False


def wait_for_update(cache):
    while updating(cache):
        time.sleep(0.1)


class Inbox:
    """The running dashboard's side: submit waiting marks, then clear them.

    A dashboard opened with other sources can share this folder. It leaves marks
    for posts it does not know to the phone service or to the next dashboard.
    """

    def __init__(self, cache, writes, sources):
        self.directory, self.writes, self.sources = folder(cache), writes, frozenset(sources)
        self.pending, self.next_poll = {}, 0.0

    def poll(self, now):
        if now < self.next_poll:
            return
        self.next_poll = now + POLL_SECONDS
        for path, kind, targets in waiting(self.directory):
            known = [target for target in targets if target[0] in self.sources]
            if not known or any(path == other for other, _, _ in self.pending.values()):
                continue
            mark = command(kind, known)
            if mark in self.pending or not self.writes.submit(mark, user=False):
                return  # The writer is busy. Keep the order and retry.
            self.pending[mark] = path, kind, [target for target in targets if target[0] not in self.sources]

    def finished(self, event):
        """True for a phone mark, which must not touch the terminal's own Undo."""
        found = self.pending.pop(event.command, None)
        if found is None:
            return False
        path, kind, unknown = found
        # A failed write has no effect: leave the file for a retry or restart.
        if event.effect is not None:
            if unknown:
                write(path, kind, unknown)
            else:
                path.unlink(missing_ok=True)
        return True
