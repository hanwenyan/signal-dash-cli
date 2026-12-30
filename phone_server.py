#!/usr/bin/env python3
"""Serve Signal Dash to your phone's browser, from the same cache as the terminal.

Listens on this Mac only. Tailscale Serve makes it reachable from your own
devices. Mail and local sources are never loaded, so they cannot be shown.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import gzip
import hashlib
import http.server
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import urllib.parse

import author_mutes
import brief
import dashboard
import phone_marks
import rss_sources
import source_groups
import stories
from cache_lease import CacheBusy, CacheLease
from item_content import html_links
from item_store import BodyStore

PAGE = 60
LONG_TEXT = 4000         # A longer post is sent when it is opened, not with the list.
TOP = 5
STORE_SECONDS = 60        # Today moves with the clock even when nothing is written.
REFRESH_SECONDS = 300
COLLECT_SECONDS = 30      # Also the longest the terminal waits for the lock at launch.
MARK_WAIT = 3.0
MAX_REQUEST = 256 * 1024
REMEMBERED = 20_000
PRIVATE_TYPES = {'gmail', 'local'}
VIEWS = ('today', 'unread', 'saved')
FILES = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/look.js': ('look.js', 'text/javascript; charset=utf-8'),
    '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/offline.js': ('offline.js', 'text/javascript; charset=utf-8'),
    '/app.webmanifest': ('app.webmanifest', 'application/manifest+json'),
    '/icon.png': ('icon.png', 'image/png'),
}
SECURITY = {
    'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' https:; "
                               "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
}

_FOOTER = re.compile(r'^(?:Article URL|Article|Comments URL|Discussion|Points|# Comments):.*$', re.M)
_DISCUSSION = re.compile(r'https://news\.ycombinator\.com/item\?id=[0-9]{1,20}')
_COMMENTS = re.compile(r'\bComments: ([0-9]{1,6})\b')
_CREDIT = re.compile(r'\s*\((?:[^()]{1,80}/)?([^()/]{2,60})\)\s*$')
_BYLINE = re.compile(r'\A[^\n]{2,120}:\n')


class Unknown(Exception):
    """A post this service has not shown since it started, or that is gone."""


def public_sources(config):
    sources = [source for source in dashboard.load_sources(config) if source['type'] not in PRIVATE_TYPES]
    try:
        catalog = dashboard.load_sources(Path(__file__).with_name('dashboard.toml'))
    except (OSError, ValueError):
        catalog = []
    source_groups.assign_groups(sources, catalog)
    return sources


def headline(title, source):
    """Techmeme ends each headline with who reported it. Show that as the source."""
    match = _CREDIT.search(title) if source.startswith('Techmeme') else None
    return (title[:match.start()], f'{match[1]} · Techmeme') if match else (title, source)


def article(row, source, body):
    """Techmeme links to its own page. Open the article it is about instead."""
    if not source.startswith('Techmeme'):
        return row.get('url', '')
    links = {}
    for url in filter(None, map(rss_sources.image_url, html_links(body))):  # Only well-formed web addresses.
        if not urllib.parse.urlsplit(url).hostname.endswith('techmeme.com'):
            links.setdefault(url.partition('://')[2].rstrip('/'), url)
    # The author's or publisher's home page is the start of the article's own address.
    return next((url for bare, url in links.items()
                 if not any(other != bare and other.startswith(bare) for other in links)), row.get('url', ''))


def reading_text(title, text):
    """The post without vote counts, bare links, or a repeat of its headline."""
    text = _FOOTER.sub('', text).strip()
    rest = _BYLINE.sub('', text, count=1)
    plain = lambda value: re.sub(r'\W+', '', value.casefold())
    first, dash, after = rest.partition(' — ')
    if dash and plain(first) and plain(title).startswith(plain(first)):
        return after.strip()
    return '' if plain(text) == plain(title) else text


def excerpt(text, limit=230):
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0].rstrip(' ,;:.') + '…'


def _listed(entry):
    if len(entry['text']) > LONG_TEXT:
        del entry['text']
    return entry


class Library:
    """Reads the cache for the phone. Used by one thread only."""

    def __init__(self, config, cache):
        self.sources, self.cache = public_sources(config), Path(cache)
        self.titles = {source['id']: source['title'] for source in self.sources}
        self.groups = {source['id']: source_groups.group_key(source) for source in self.sources}
        self.connection = self.bodies = self.store = None
        self.version, self.opened = None, 0.0
        self.shown = {}
        self.today = None

    def _fresh(self):
        if self.connection is None:
            uri = self.cache.resolve().as_uri() + '?mode=ro'
            self.connection = sqlite3.connect(uri, uri=True, timeout=2, check_same_thread=False)
            self.connection.execute('PRAGMA query_only=ON').close()
            self.bodies = BodyStore(self.connection)
        version = self.connection.execute('PRAGMA data_version').fetchone()[0]
        if self.store is None or version != self.version or time.time() - self.opened > STORE_SECONDS:
            if self.store is not None:
                self.store.close()
            for source in self.sources:
                author_mutes.apply(self.connection, source)
            self.store = dashboard.make_queue_store(self.connection, self.sources, self.bodies, repair=False)
            self.version, self.opened, self.today = version, time.time(), None

    def close(self):
        for owned in (self.store, self.bodies, self.connection):
            if owned is not None:
                owned.close()
        self.store = self.bodies = self.connection = None

    def _text(self, row):
        return dashboard.reader_body_text(dashboard.item_body(row), lambda *_: None)

    def _name(self, row):
        first = (row.get('_group_items') or [row])[0]
        return row.get('source') or self.titles.get(first['_source_id'], '')

    def _entry(self, row):
        members = row.get('_group_items') or [row]
        targets = []
        for member in members:
            identity = member['_source_id'], member['_item_id']
            found = self.connection.execute('SELECT queue_story FROM items WHERE source_id=? AND item_id=?', identity).fetchone()
            if found:
                targets.append((*identity, found[0]))
        first = members[0]
        token = hashlib.sha256(f"{first['_source_id']}\0{first['_item_id']}".encode()).hexdigest()[:20]
        self.shown.pop(token, None)
        self.shown[token] = row, tuple(targets)
        while len(self.shown) > REMEMBERED:
            del self.shown[next(iter(self.shown))]
        name = self._name(row)
        title, source = headline(row['title'], name)
        url = article(row, name, dashboard.item_body(row))
        return {'id': token, 'title': title, 'source': source, 'url': url,
                'age': dashboard.relative_timestamp(row.get('published', '')),
                'read': row['_read'] == '1', 'saved': row['_saved'] == '1', **self._reading(row, url)}

    def _reading(self, row, url):
        """What the reading view needs, so that a post opens without another request."""
        text = self._text(row)
        votes, talk, found = stories.points(text), _COMMENTS.search(text), _DISCUSSION.search(text)
        notes = [f'{votes:,} points'] if votes else []
        if talk:
            notes.append(f'{int(talk[1]):,} comments')
        return {'text': reading_text(row['title'], text), 'notes': ' · '.join(notes),
                'discussion': found[0] if found else row.get('url', '') if row.get('url', '') != url else '',
                'images': [url for url in dashboard.item_images(row) if url.startswith('https://')][:12]}

    def _stories(self):
        rows = self.store.rows(view='today')
        posts, entries, now = [], {}, time.time()
        for index in range(len(rows)):
            row, text = rows[index], self._text(rows[index])
            members = row.get('_group_items') or [row]
            stamp = dashboard.timestamp_seconds(row.get('published', '')) or now
            found = brief.classify(brief.Headline(
                index, row['title'], row.get('url', ''), row.get('_kind', ''),
                self.groups.get(members[0]['_source_id'], ''), '', stamp, 0, '', '', 0))
            known = found is not None and found.lane == 'Watch'
            outlets = tuple(dict.fromkeys(self._name(member) for member in members))
            entry = self._entry(row)
            entry['summary'] = excerpt(entry['text'])
            entries[entry['id']] = _listed(entry)
            posts.append(stories.Post(entry['id'], outlets, row['title'], stamp, text, found.reason if known else '',
                                      found.priority * (0.75 if found.official else 0.5) if known else 0.0))
        ranked = stories.rank(posts, now)

        def payload(story):
            entry = dict(entries[story.lead.key], reason=story.reason)
            entry['others'] = [{key: entries[post.key][key] for key in ('id', 'title', 'source', 'age', 'url')}
                               for post in story.others]
            entry['summary'] = entry['summary'] or next(
                (entries[post.key]['summary'] for post in story.others if entries[post.key]['summary']), '')
            members = (story.lead, *story.others)
            entry['unread'] = [post.key for post in members if not entries[post.key]['read']]
            entry['read'] = not entry['unread']
            if story.others:  # The page already says how many more there are.
                entry['reason'] = re.sub(r'^\d+ sources(?: · |$)', '', entry['reason'])
            return entry

        unread = [story for story in ranked if not payload(story)['read']]
        best = stories.top(unread, min(TOP, max(1, len(ranked) // 4)) if unread else 0)
        chosen = {story.lead.key for story in best}
        rest = sorted((story for story in ranked if story.lead.key not in chosen), key=lambda story: -story.lead.time)
        return {'top': [payload(story) for story in best], 'rows': [payload(story) for story in rest]}

    def view(self, name, start=0):
        self._fresh()
        if name == 'today':
            if self.today is None:
                self.today = self._stories()
            result = {**self.today, 'more': False}
        else:
            rows = self.store.rows(view=name)
            total = len(rows)
            stop = min(total, start + PAGE)
            result = {'top': [], 'rows': [dict(_listed(self._entry(rows[index])), reason='', others=[])
                                          for index in range(start, stop)],
                      'more': stop < total}
        return {**result, 'view': name, 'counts': self.counts()}

    def counts(self):
        self._fresh()
        return {'today': self.store.rows(view='today').unread_count, 'unread': len(self.store.rows(view='unread')),
                'saved': len(self.store.rows(view='saved'))}

    def post(self, token):
        self._fresh()
        if token not in self.shown:
            raise Unknown
        return self._entry(self.shown[token][0])

    def targets(self, tokens):
        if any(token not in self.shown for token in tokens):
            raise Unknown
        return tuple(dict.fromkeys(target for token in tokens for target in self.shown[token][1]))


class Service:
    """One reader thread, plus feed updates whenever the terminal is closed."""

    def __init__(self, config, cache):
        self.config, self.cache = config, Path(cache)
        self.marks = phone_marks.folder(cache)
        self.library = Library(config, cache)
        self.reader = ThreadPoolExecutor(1, 'phone-reader')
        self.stopping = threading.Event()
        self.collector = threading.Thread(target=self._collect_forever, name='phone-collector', daemon=True)

    def start(self):
        try:
            with CacheLease(self.cache):
                connection = dashboard.open_cache(self.cache)
                try:
                    for source in self.library.sources:
                        dashboard.ensure_item_summaries(connection, source['id'])
                finally:
                    connection.close()
        except CacheBusy:
            pass  # The running dashboard has already prepared it.
        self.collector.start()

    def close(self):
        self.stopping.set()
        self.reader.submit(self.library.close)
        self.reader.shutdown()

    def read(self, call, *arguments):
        return self.reader.submit(call, *arguments).result(timeout=20)

    def _apply_waiting(self, connection):
        for path, kind, targets in phone_marks.waiting(self.marks):
            phone_marks.apply(connection, phone_marks.command(kind, targets))
            path.unlink(missing_ok=True)

    def mark(self, kind, tokens):
        """True once committed; False if it is still waiting for the dashboard."""
        path = phone_marks.leave(self.marks, kind, self.read(self.library.targets, tokens))
        deadline = time.monotonic() + MARK_WAIT
        while path.exists():
            try:
                with CacheLease(self.cache):
                    connection = dashboard.open_cache(self.cache)
                    try:
                        self._apply_waiting(connection)
                    finally:
                        connection.close()
            except CacheBusy:
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.05)
        return True

    @contextmanager
    def _announced(self):
        """Lets a dashboard that is starting know the lock will soon be free."""
        self.marks.mkdir(mode=0o700, exist_ok=True)
        flag = self.marks / 'updating'
        flag.touch(0o600)
        try:
            yield
        finally:
            flag.unlink(missing_ok=True)

    def collect(self):
        try:
            with CacheLease(self.cache), self._announced():
                connection = dashboard.open_cache(self.cache)
                try:
                    self._apply_waiting(connection)
                    sources = public_sources(self.config)
                    for source in sources:
                        author_mutes.apply(connection, source)
                    dashboard.refresh_once(connection, sources, timeout_seconds=COLLECT_SECONDS)
                finally:
                    connection.close()
        except CacheBusy:
            pass  # The running dashboard updates the feeds itself.

    def _collect_forever(self):
        while True:
            try:
                self.collect()
            except (OSError, ValueError, sqlite3.Error) as error:
                print(f'Feed update failed: {type(error).__name__}', flush=True)
            if self.stopping.wait(REFRESH_SECONDS):
                return


def allowed_host(value, port):
    """Refuse other names, so a website cannot reach this through your browser."""
    host = (value or '').casefold()
    return host in {f'127.0.0.1:{port}', f'localhost:{port}'} or re.fullmatch(
        r'[a-z0-9-]+\.[a-z0-9-]+\.ts\.net(?::443)?', host) is not None


class Handler(http.server.BaseHTTPRequestHandler):
    service = None
    timeout = 15
    server_version, sys_version = 'SignalDash', ''

    def log_message(self, *_):
        pass  # What you read is private.

    def _send(self, status, body, kind='application/json', cache='no-store', **headers):
        if len(body) > 1000 and 'gzip' in self.headers.get('Accept-Encoding', ''):
            body = gzip.compress(body, 6)
            headers['Content-Encoding'] = 'gzip'
        self.send_response(status)
        for name, value in SECURITY.items():
            self.send_header(name, value)
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.send_header('Cache-Control', cache)
        self.send_header('Content-Type', kind)
        if status != 304:
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value, status=200):
        self._send(status, json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())

    def _refused(self):
        # Tailscale marks requests that came in from the public internet.
        if allowed_host(self.headers.get('Host'), self.server.server_port) and 'Tailscale-Funnel-Request' not in self.headers:
            return False
        self._json({'error': 'Not available here.'}, 403)
        return True

    def _answer(self, call):
        try:
            self._json(call())
        except Unknown:
            self._json({'error': 'This list is out of date.'}, 409)
        except (ValueError, TypeError, KeyError):
            self._json({'error': 'Bad request.'}, 400)
        except Exception as error:  # Keep the service up; never send details to the page.
            print(f'Request failed: {type(error).__name__}', flush=True)
            self._json({'error': 'The cache could not be read.'}, 503)

    def do_GET(self):
        if self._refused():
            return
        parts = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path in FILES:
            name, kind = FILES[parts.path]
            body = (Path(__file__).parent / 'phone' / name).read_bytes()
            tag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
            # The phone keeps the page and only asks whether it changed.
            same = self.headers.get('If-None-Match') == tag
            self._send(304 if same else 200, b'' if same else body, kind, 'no-cache', ETag=tag)
        elif parts.path == '/api/view' and query.get('name') in VIEWS and query.get('start', '0').isdecimal():
            self._answer(lambda: self.service.read(self.service.library.view, query['name'], int(query.get('start', '0')[:9])))
        elif parts.path == '/api/post':
            self._answer(lambda: self.service.read(self.service.library.post, query.get('id', '')))
        else:
            self._json({'error': 'Not found.'}, 404)

    def do_POST(self):
        if self._refused():
            return
        # Browsers cannot add this header from another site without permission.
        size = self.headers.get('Content-Length', '')
        if self.path != '/api/mark' or self.headers.get('X-Signal-Dash') != '1' or not size.isdecimal() or int(size) > MAX_REQUEST:
            self.close_connection = True
            self._json({'error': 'Bad request.'}, 400)
            return

        def mark():
            data = json.loads(self.rfile.read(int(size)))
            kind, tokens = data['kind'], data['ids']
            if (kind not in phone_marks.KINDS or not isinstance(tokens, list) or not 0 < len(tokens) <= 500
                    or not all(isinstance(token, str) for token in tokens)):
                raise ValueError('invalid mark')
            return {'saved': self.service.mark(kind, tokens), 'counts': self.service.read(self.service.library.counts)}
        self._answer(mark)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def serve(config, cache, port):
    service = Service(config, cache)
    server = Server(('127.0.0.1', port), type('PhoneHandler', (Handler,), {'service': service}))
    service.start()
    return server, service


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=dashboard.DEFAULT_CONFIG, help='TOML source configuration')
    parser.add_argument('--cache', type=Path, default=dashboard.DEFAULT_CACHE, help='SQLite cache path')
    parser.add_argument('--port', type=int, default=8787, help='port on this Mac (default 8787)')
    options = parser.parse_args()
    server, service = serve(options.config, options.cache, options.port)
    print(f'Signal Dash for phone: http://127.0.0.1:{server.server_port}  (Control-C stops it)', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.close()


if __name__ == '__main__':
    main()
