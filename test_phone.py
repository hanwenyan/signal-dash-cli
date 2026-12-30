"""The phone service, and marks passing between it and a running dashboard."""
import contextlib
import gzip
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

import cache_jobs
from cache_lease import CacheLease
import dashboard
import phone_marks
import phone_server
import test_ui_writes

NOW = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 3600))
CONFIG = '''
[[sources]]
id = "a"
title = "Techmeme"
type = "rss"
url = "https://fixture.invalid/a.xml"
[[sources]]
id = "b"
title = "Hacker News"
type = "rss"
url = "https://fixture.invalid/b.xml"
[[sources]]
id = "mail"
title = "Mail"
type = "gmail"
query = "label:owned"
'''


def post(title, body='', url=None, published=NOW, **fields):
    return {'title': title, 'url': url or 'https://fixture.invalid/' + title.replace(' ', '-'), 'body': body,
            'published': published, **fields}


POSTS = {
    'a': [post('Fixture bank recalls every blue umbrella after storm (Jo Doe/Daily Fixture)',
               'Jo Doe / Daily Fixture:\nFixture bank recalls every blue umbrella after storm — Thousands were returned.'),
          post('Quiet lighthouse wins award (Weekly Fixture)',
               '<a href="https://www.techmeme.com/1#a1">link</a> <a href="https://weekly.invalid/">Weekly Fixture</a>: '
               '<a href="https://weekly.invalid/lighthouse">Quiet lighthouse wins award</a> A keeper was pleased.')],
    'b': [post('Fixture bank umbrella recall', 'Article URL: https://fixture.invalid/x\n'
               'Comments URL: https://news.ycombinator.com/item?id=1\nPoints: 700\n# Comments: 45',
               url='https://fixture.invalid/umbrella'),
          post('<img src=x onerror=alert(1)> in a headline', 'Plain', image='http://fixture.invalid/i.png')],
    'mail': [post('PRIVATE_MAIL_SUBJECT', 'PRIVATE_MAIL_BODY')],
}


class ServiceCase(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='signal-dash-phone-')))
        self.cache, config = directory / 'owned.sqlite3', directory / 'owned.toml'
        config.write_text(CONFIG)
        with contextlib.closing(dashboard.open_cache(self.cache)) as connection:
            for identity, items in POSTS.items():
                dashboard.cache_items(connection, identity, items, 30)
        self.refresh = stack.enter_context(mock.patch.object(dashboard, 'refresh_once'))
        stack.enter_context(mock.patch.object(dashboard, 'fetch_url', side_effect=AssertionError('network forbidden')))
        self.server, self.service = phone_server.serve(config, self.cache, 0)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        thread.start()
        stack.callback(self.service.close)
        stack.callback(self.server.server_close)
        stack.callback(thread.join)
        stack.callback(self.server.shutdown)
        # Let the first feed update finish, so that it is not holding the lock.
        deadline = time.monotonic() + 5
        while not self.refresh.called or phone_marks.updating(self.cache):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        with contextlib.closing(connection):
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def view(self, name='today'):
        status, _, body = self.request('GET', f'/api/view?name={name}')
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def mark(self, kind, *ids):
        status, _, body = self.request('POST', '/api/mark', json.dumps({'kind': kind, 'ids': ids}), **{'X-Signal-Dash': '1'})
        return status, json.loads(body)

    def flags(self, column):
        with contextlib.closing(sqlite3.connect(self.cache)) as connection:
            return {title for title, in connection.execute(
                f"SELECT json_extract(data, '$.title') FROM items WHERE {column}=1")}


class ViewTests(ServiceCase):
    def test_the_same_story_is_one_top_row_with_its_other_coverage(self):
        view = self.view()
        first = view['top'][0]
        self.assertEqual((first['title'], first['reason']), ('Fixture bank umbrella recall', '700 points'))
        self.assertEqual([(other['title'], other['source']) for other in first['others']],
                         [('Fixture bank recalls every blue umbrella after storm', 'Daily Fixture · Techmeme')])
        self.assertEqual(first['summary'], 'Thousands were returned.')
        self.assertEqual(len(first['unread']), 2)
        self.assertEqual(len(view['top']) + len(view['rows']), 3)
        self.assertEqual(view['counts'], {'today': 4, 'unread': 4, 'saved': 0})

    def test_mail_is_never_served(self):
        found = b''.join(self.request('GET', f'/api/view?name={name}')[2] for name in phone_server.VIEWS)
        self.assertNotIn(b'PRIVATE_MAIL', found)
        self.assertNotIn('mail', {source['id'] for source in self.service.library.sources})

    def test_a_post_has_readable_text_and_only_secure_images(self):
        view = self.view()
        status, _, body = self.request('GET', '/api/post?id=' + view['top'][0]['id'])
        post = json.loads(body)
        self.assertEqual((status, post['text'], post['notes']), (200, '', '700 points · 45 comments'))
        self.assertEqual(post['discussion'], 'https://news.ycombinator.com/item?id=1')
        unsafe = next(row for row in view['top'] + view['rows'] if 'onerror' in row['title'])
        self.assertEqual(json.loads(self.request('GET', '/api/post?id=' + unsafe['id'])[2])['images'], [])

    def test_lists_carry_the_text_so_that_a_post_opens_without_the_mac(self):
        body = 'word ' * 1000
        with contextlib.closing(dashboard.open_cache(self.cache)) as connection:
            dashboard.cache_items(connection, 'b', [post('A short one', 'Short text'), post('A long one', body)], 30)
        for name in ('today', 'unread'):
            view = self.view(name)
            rows = {row['title']: row for row in view['top'] + view['rows']}
            self.assertEqual(rows['A short one']['text'], 'Short text')
            self.assertNotIn('text', rows['A long one'])
        opened = json.loads(self.request('GET', '/api/post?id=' + rows['A long one']['id'])[2])
        self.assertEqual(opened['text'], body.strip())

    def test_techmeme_posts_open_the_article_and_keep_their_own_page(self):
        view = self.view()
        row = next(row for row in view['top'] + view['rows'] if 'lighthouse' in row['title'])
        self.assertEqual(row['url'], 'https://weekly.invalid/lighthouse')
        self.assertEqual(row['discussion'], 'https://fixture.invalid/Quiet-lighthouse-wins-award-(Weekly-Fixture)')
        other = next(row for row in view['top'] + view['rows'] if 'umbrella' in row['title'])
        self.assertEqual(other['url'], 'https://fixture.invalid/umbrella')

    def test_reading_text_keeps_a_body_that_is_not_a_repeat(self):
        self.assertEqual(phone_server.reading_text('One', 'Two — three'), 'Two — three')
        self.assertEqual(phone_server.reading_text('One two', 'By Me:\nOne two — three'), 'three')
        self.assertEqual(phone_server.reading_text('One two', 'one two.'), '')

    def test_a_change_made_elsewhere_shows_on_the_next_request(self):
        self.view()
        with contextlib.closing(sqlite3.connect(self.cache)) as connection, connection:
            connection.execute("UPDATE items SET read=1 WHERE source_id='a'")
        self.assertEqual(self.view()['counts']['today'], 2)


class MarkTests(ServiceCase):
    def test_marks_are_saved_and_can_be_undone(self):
        first = self.view()['top'][0]
        self.assertEqual(self.mark('read', *first['unread']), (200, {'saved': True, 'counts': {'today': 2, 'unread': 2, 'saved': 0}}))
        self.assertEqual(len(self.flags('read')), 2)
        self.assertEqual(self.mark('unread', *first['unread'])[1]['counts']['unread'], 4)
        self.assertEqual(self.mark('save', first['id'])[1]['counts']['saved'], 1)
        self.assertEqual(self.flags('saved'), {'Fixture bank umbrella recall'})
        self.assertEqual(self.mark('unsave', first['id'])[1]['counts']['saved'], 0)
        self.assertEqual(list(phone_marks.folder(self.cache).iterdir()), [])

    def test_unknown_or_malformed_marks_change_nothing(self):
        self.view()
        self.assertEqual(self.mark('read', 'missing')[0], 409)
        self.assertEqual(self.mark('erase', 'missing')[0], 400)
        self.assertEqual(self.mark('read')[0], 400)
        self.assertEqual(self.flags('read'), set())

    def test_a_mark_waits_while_a_dashboard_holds_the_cache(self):
        first = self.view()['top'][0]
        with CacheLease(self.cache), mock.patch.object(phone_server, 'MARK_WAIT', 0.05):
            status, result = self.mark('read', first['id'])
            self.assertEqual((status, result['saved']), (200, False))
            self.assertEqual(self.flags('read'), set())
        self.service.collect()  # The next free moment applies it.
        self.assertEqual(self.flags('read'), {'Fixture bank umbrella recall'})
        self.assertEqual(phone_marks.waiting(phone_marks.folder(self.cache)), [])

    def test_feeds_are_left_to_a_running_dashboard(self):
        self.refresh.reset_mock()
        with CacheLease(self.cache):
            self.service.collect()
        self.refresh.assert_not_called()

    def test_a_starting_dashboard_can_see_a_feed_update(self):
        seen = []
        self.refresh.side_effect = lambda *_, **__: seen.append(phone_marks.updating(self.cache))
        self.service.collect()
        self.assertEqual((seen, phone_marks.updating(self.cache)), ([True], False))

    def test_a_starting_dashboard_waits_only_for_a_recent_update(self):
        flag = phone_marks.folder(self.cache) / 'updating'
        flag.touch()
        timer = threading.Timer(0.15, flag.unlink)
        timer.start()
        started = time.monotonic()
        phone_marks.wait_for_update(self.cache)
        self.assertGreater(time.monotonic() - started, 0.1)
        timer.join()
        flag.touch()
        old = time.time() - phone_marks.UPDATE_SECONDS - 1
        os.utime(flag, (old, old))  # Left behind by a crash.
        self.assertFalse(phone_marks.updating(self.cache))


class AccessTests(ServiceCase):
    def test_other_sites_and_the_public_internet_are_refused(self):
        port = self.server.server_port
        for headers in ({'Host': 'evil.example'}, {'Host': f'evil.example:{port}'}, {'Host': 'a.b.ts.net.evil.example'},
                        {'Host': f'127.0.0.1:{port}', 'Tailscale-Funnel-Request': '?1'}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request('GET', '/api/view?name=today', **headers)[0], 403)
        self.assertEqual(self.request('GET', '/api/view?name=today', Host='my-mac.tail1234.ts.net')[0], 200)

    def test_a_mark_needs_the_page_header(self):
        body = json.dumps({'kind': 'read', 'ids': [self.view()['top'][0]['id']]})
        self.assertEqual(self.request('POST', '/api/mark', body)[0], 400)
        self.assertEqual(self.flags('read'), set())

    def test_only_the_page_files_are_served_with_a_strict_policy(self):
        for path in phone_server.FILES:
            status, headers, body = self.request('GET', path)
            self.assertEqual((status, bool(body)), (200, True), path)
            self.assertIn("script-src 'self';", headers['Content-Security-Policy'])
        for path in ('/dashboard.toml', '/../dashboard.py', '/phone/app.js', '/api/view?name=mail', '/api/view?name=today&start=-1'):
            self.assertEqual(self.request('GET', path)[0], 404, path)

    def test_replies_are_compressed_and_an_unchanged_page_is_not_sent_again(self):
        plain = self.request('GET', '/app.js')
        status, headers, body = self.request('GET', '/app.js', **{'Accept-Encoding': 'gzip, deflate'})
        self.assertEqual((status, headers['Content-Encoding'], gzip.decompress(body)), (200, 'gzip', plain[2]))
        self.assertNotIn('Content-Encoding', plain[1])
        again = self.request('GET', '/app.js', **{'If-None-Match': headers['ETag']})
        self.assertEqual((again[0], again[2]), (304, b''))
        self.assertEqual(self.request('GET', '/style.css', **{'If-None-Match': headers['ETag']})[0], 200)
        self.assertEqual(self.request('GET', '/api/view?name=today')[1]['Cache-Control'], 'no-store')

    def test_it_listens_on_this_mac_only(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')


class InboxTests(unittest.TestCase):
    exercise = test_ui_writes.UIWriteTests.exercise

    def test_a_running_dashboard_applies_a_phone_mark_and_keeps_its_own_undo(self):
        folders = []

        def hook(writes, key):
            if key == -1 and not folders:
                folders.append(phone_marks.folder(writes.path))
                identity = writes.store.connection.execute('SELECT item_id, queue_story FROM items WHERE position=1').fetchone()
                phone_marks.leave(folders[0], 'read', [('a', *identity)])
                phone_marks.leave(folders[0], 'save', [('a', *identity)])
                phone_marks.leave(folders[0], 'read', [('gone', 'x', None)])
                (folders[0] / '0.json').write_text('{"kind": "erase"}')
            time.sleep(0.03)
        with mock.patch.object(phone_marks, 'POLL_SECONDS', 0.01):
            result, _ = self.exercise(keys=[-1] * 25 + [ord('q')], key_hook=hook)
        self.assertEqual(result, [(0, 0, 0), (1, 1, 0)])

    def test_a_dashboard_with_other_sources_leaves_their_marks_waiting(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-marks-') as directory:
            cache = Path(directory) / 'owned.sqlite3'
            for kind in phone_marks.KINDS:
                with self.subTest(kind=kind):
                    path = phone_marks.leave(phone_marks.folder(cache), kind, [('a', 'one', None), ('gone', 'two', None)])
                    writes = mock.Mock()
                    inbox = phone_marks.Inbox(cache, writes, ['a'])
                    inbox.poll(1)
                    writes.submit.assert_called_once_with(phone_marks.command(kind, [('a', 'one', None)]), user=False)
                    self.assertTrue(path.exists())
                    self.assertTrue(inbox.finished(mock.Mock(command=writes.submit.call_args.args[0], effect=cache_jobs.Effect('read-all'))))
                    self.assertEqual(phone_marks.waiting(phone_marks.folder(cache)), [(path, kind, [['gone', 'two', None]])])
                    inbox.poll(9)
                    writes.submit.assert_called_once()
                    path.unlink()

    def test_the_file_stays_until_the_write_is_committed(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-marks-') as directory:
            cache = Path(directory) / 'owned.sqlite3'
            path = phone_marks.leave(phone_marks.folder(cache), 'read', [('a', 'one', None)])
            writes = mock.Mock()
            inbox = phone_marks.Inbox(cache, writes, ['a'])
            writes.submit.return_value = False
            inbox.poll(1)
            self.assertEqual(inbox.pending, {})
            writes.submit.return_value = True
            inbox.poll(2)
            command, = inbox.pending
            inbox.poll(3)
            self.assertEqual(writes.submit.call_count, 2)
            self.assertTrue(inbox.finished(mock.Mock(command=command, effect=None)))
            self.assertTrue(path.exists())
            inbox.poll(4)
            self.assertTrue(inbox.finished(mock.Mock(command=command, effect=cache_jobs.Effect('read-all'))))
            self.assertFalse(path.exists())
            self.assertFalse(inbox.finished(mock.Mock(command=command)))


if __name__ == '__main__':
    unittest.main()
