"""Thread-safe memoization bounded by entry count and estimated retained bytes.

Values must be immutable after insertion. Size accounting includes keys and
plain container contents, conservatively counting shared objects across entries.
It is not process RSS. Oversized values are returned intact but not admitted.
"""

from collections import OrderedDict, namedtuple
from functools import wraps
import sys
from threading import RLock


CacheInfo = namedtuple('CacheInfo', 'hits misses maxsize currsize')


def retained_size(value, limit: int | None = None) -> int:
    """Count reachable built-in containers without recursive calls or cycles."""
    seen: set[int] = set()
    pending = [value]
    size = 0
    while pending:
        part = pending.pop()
        identity = id(part)
        if identity in seen:
            continue
        seen.add(identity)
        size += sys.getsizeof(part)
        if limit is not None and size > limit:
            return size
        if isinstance(part, dict):
            pending.extend(part.keys())
            pending.extend(part.values())
        elif isinstance(part, (tuple, list, set, frozenset)):
            pending.extend(part)
    return size


def byte_lru_cache(*, maxsize: int, max_bytes: int):
    if maxsize < 0 or max_bytes < 0:
        raise ValueError('cache bounds must not be negative')

    def decorate(function):
        entries = OrderedDict()
        lock = RLock()
        hits = misses = used = evictions = bypasses = generation = 0

        @wraps(function)
        def cached(*args, **kwargs):
            nonlocal hits, misses, used, evictions, bypasses
            key = (args, tuple(kwargs.items()))
            with lock:
                if key in entries:
                    hits += 1
                    entries.move_to_end(key)
                    return entries[key][0]
                misses += 1
                started = generation
            # Do not serialize parsing/wrapping on one cache lock. Concurrent
            # misses may compute twice, but publish one correctly charged entry.
            value = function(*args, **kwargs)
            cost = retained_size((key, value), max_bytes)
            with lock:
                if started != generation:
                    return value  # A clear invalidated this in-flight result.
                if not maxsize or cost > max_bytes:
                    bypasses += 1
                    return value
                previous = entries.pop(key, None)
                if previous is not None:
                    used -= previous[1]
                while entries and (len(entries) >= maxsize or used + cost > max_bytes):
                    _, (_, removed) = entries.popitem(last=False)
                    used -= removed
                    evictions += 1
                entries[key] = (value, cost)
                used += cost
            return value

        def cache_lookup(*args, **kwargs):
            """Return (found, value) without computing; hits refresh the LRU."""
            nonlocal hits
            key = (args, tuple(kwargs.items()))
            with lock:
                entry = entries.get(key)
                if entry is None:
                    return False, None
                hits += 1
                entries.move_to_end(key)
                return True, entry[0]

        def cache_clear():
            nonlocal hits, misses, used, evictions, bypasses, generation
            with lock:
                entries.clear()
                hits = misses = used = evictions = bypasses = 0
                generation += 1

        def cache_info():
            with lock:
                return CacheInfo(hits, misses, maxsize, len(entries))

        def cache_stats():
            with lock:
                return {'entries': len(entries), 'max_entries': maxsize,
                        'estimated_bytes': used, 'max_bytes': max_bytes,
                        'hits': hits, 'misses': misses, 'evictions': evictions,
                        'oversized_or_disabled': bypasses}

        cached.cache_clear = cache_clear
        cached.cache_lookup = cache_lookup
        cached.cache_info = cache_info
        cached.cache_stats = cache_stats
        return cached

    return decorate
