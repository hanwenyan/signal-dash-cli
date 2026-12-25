"""Bounded source admission and coalesced manual intent; no I/O or cache writes.

Workers retain active/unconsumed keys until the UI polls them. Due sources stay
eligible when capacity is full; manual requests store IDs, not source payloads.
"""

from collections import OrderedDict
import time
from urllib.parse import urlsplit
import hn_recovery
from source_groups import paused


MAX_HOST_PENDING = 2


class RefreshSchedule:
    def __init__(self, sources, *, fetch, interval, remote_types, http_fields, now=None, batch=None,
                 initial_delay=lambda source: 0):
        self.sources = {source['id']: source for source in sources if source.get('type') != 'combined'}
        self.fetch, self.interval, self.remote_types, self.http_fields = fetch, interval, remote_types, http_fields
        self.next_due, self.failures = {}, {}
        self.manual = OrderedDict()
        self.writing=set()
        self.batch=batch
        now = time.monotonic() if now is None else now
        for identity, source in self.sources.items():
            source['_refreshing'], source['_refresh_queued'] = '', ''
            needs_refresh = source.pop('_needs_refresh', '')
            if paused(source):
                self.next_due[identity] = float('inf')
            elif source['type'] in remote_types:
                self.next_due[identity] = now + initial_delay(source)
            elif needs_refresh:
                self.next_due[identity] = now
            else:
                self.next_due[identity] = float('inf')

    @staticmethod
    def pending(worker):
        value = getattr(worker, 'pending', None)
        return value if isinstance(value, (set, frozenset)) else ()

    def full(self, worker):
        limit = getattr(worker, 'max_pending', None)
        return type(limit) is int and len(self.pending(worker)) >= limit

    def http_host(self, source):
        if source.get('type') not in self.remote_types or source.get('type') == 'gmail':
            return ''
        value = source.get('url')
        if not isinstance(value, str):
            return ''
        try:
            parsed = urlsplit(value)
            return (parsed.hostname or '') if parsed.scheme in {'http', 'https'} else ''
        except ValueError:
            return ''  # Admission is not URL validation; the fetch reports it.

    def host_full(self, worker, source):
        hosts = self.http_hosts(source)
        if not hosts:
            return False
        counts = dict.fromkeys(hosts, 0)
        # Pending includes unconsumed results. Do not release their ownership
        # early or cache a second, independently maintained job inventory.
        for key in self.pending(worker):
            if isinstance(key, tuple) and len(key) == 2 and key[0] == 'refresh':
                other = self.sources.get(key[1])
                if other is not None:
                    for host in hosts.intersection(self.http_hosts(other)):
                        counts[host] += 1
                        if counts[host] >= MAX_HOST_PENDING:
                            return True
        return False

    def http_hosts(self, source):
        host = self.http_host(source)
        if not host:
            return frozenset()
        if source.get('type') == 'rss' and hn_recovery.options(source.get('url', '')) is not None:
            return frozenset((host, 'hn.algolia.com'))
        return frozenset((host,))

    def queue_manual(self, identity):
        if paused(self.sources[identity]):
            return
        self.manual[identity] = None
        self.sources[identity]['_refresh_queued'] = '1'
        self.sources[identity]['_retry_at'] = ''
        self.next_due[identity] = time.monotonic()

    def request(self, worker, identity, force=False):
        source = self.sources[identity]
        if paused(source) or getattr(worker, 'closed', False) is True:
            return False
        force = force or identity in self.manual
        if self.batch is not None:
            if self.batch.writing or self.batch.expired():
                if force:self.queue_manual(identity)
                return False
            self.batch.join((identity,))
        if identity in self.writing or ('refresh', identity) in self.pending(worker) or self.full(worker) or self.host_full(worker, source):
            if force:
                self.queue_manual(identity)
            return False
        config = {key: value for key, value in source.items() if not key.startswith('_')}
        if source['type'] == 'sec':
            config['_sec_contact'] = source.get('_sec_contact', '')
        state = {field: source.get('_'+field, '') for field in self.http_fields}
        if not worker.submit(('refresh', identity), self.fetch, config, state, force):
            if force:
                self.queue_manual(identity)
            return False
        self.manual.pop(identity, None)
        source['_refresh_queued'], source['_refreshing'], source['_retry_at'] = '', '1', ''
        self.next_due[identity] = float('inf')
        return True

    def submit_due(self, worker, now=None):
        if (getattr(worker, 'closed', False) is True or self.full(worker) or
                self.batch is not None and (self.batch.writing or self.batch.expired())):
            return 0
        now = time.monotonic() if now is None else now
        periodic = [(identity, deadline) for identity, deadline in self.next_due.items()
                    if deadline <= now and identity not in self.manual]
        # Startup gives every source the same deadline. Prefer its configured
        # polling cadence only on ties; overdue work must not be starved by a
        # frequently checked source, and explicit manual intent still goes first.
        periodic.sort(key=lambda row: (row[1], self.interval(self.sources[row[0]])))
        due = list(self.manual) + [identity for identity, _ in periodic]
        if self.batch is not None:
            self.batch.join(identity for identity in due if not paused(self.sources[identity]))
        submitted = 0
        for identity in due:
            if self.full(worker):
                break
            if ('refresh', identity) not in self.pending(worker):
                submitted += self.request(worker, identity, force=identity in self.manual)
        return submitted

    def finished(self, identity, error, now=None):
        self.writing.discard(identity)
        source = self.sources[identity]
        source['_refreshing'] = ''
        now = time.monotonic() if now is None else now
        if paused(source):
            self.manual.pop(identity, None)
            source['_refresh_queued'], source['_retry_at'] = '', ''
            self.next_due[identity] = float('inf')
            return
        if source['type'] not in self.remote_types:
            self.next_due[identity] = now if identity in self.manual else float('inf')
            return
        if error:
            self.failures[identity] = min(7, self.failures.get(identity, 0)+1)
            delay = min(3600, 60*2**(self.failures[identity]-1))
        else:
            self.failures.pop(identity, None)
            delay = self.interval(source)
        self.next_due[identity] = now if identity in self.manual else now+delay
        source['_retry_at'] = '' if identity in self.manual else str(time.time()+delay)

    def wait_ms(self, now=None):
        now = time.monotonic() if now is None else now
        delay = min(self.next_due.values(), default=float('inf'))-now
        return max(1, int(min(1, max(0, delay))*1000))
