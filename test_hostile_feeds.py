"""Text a publisher or server controls must not stop the dashboard or reach another app."""
import curses
import html
import subprocess
import sys
from pathlib import Path
import unittest
from unittest import mock

import cell_text
import dashboard
import date_rules
import image_http
import phone_server
import release_sources
import rss_sources
from test_dashboard import GridWindow

FEED = 'https://fixture.invalid/feed'


def feed(link='https://fixture.invalid/post', date='Wed, 30 Dec 2026 00:00:00 GMT', body='text', head=''):
    return (f'{head}<rss><channel><item><title>Post</title><link>{html.escape(link)}</link>'
            f'<description>{html.escape(body)}</description><pubDate>{html.escape(date)}</pubDate></item></channel></rss>').encode()


def load(**fields):
    return dashboard.load_feed(FEED, lambda url: feed(**fields))


class StrictWindow(GridWindow):
    """Like curses, refuse text that starts outside the window or contains NUL."""
    def addnstr(self, row, col, value, size, style=curses.A_NORMAL):
        if not (0 <= row < self.height and 0 <= col < self.width):
            raise curses.error('addnwstr() returned ERR')
        if '\0' in value:
            raise ValueError('embedded null character')
        super().addnstr(row, col, value, size, style)


class DrawTests(unittest.TestCase):
    def draw(self, items, status='', width=120, **source):
        window = StrictWindow(width, 24)
        source = {'id': 'a', 'title': 'A', 'type': 'rss', '_items': items, **source}
        with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
            dashboard.draw(window, [source], 0, items, 0, 0, status, 'items', 'post', None)
        return [window.line(row) for row in range(24)]

    def test_a_long_date_nobody_can_parse_is_cut_to_fit(self):
        for date in ('Wednesday 30 December 2026 at 10:00am', 'Some time near the end of the year ' * 5, '日' * 90):
            for width in (30, 45, 96, 120, 200):
                for source in ({}, {'type': 'combined', 'view': 'all'}):
                    with self.subTest(date=date[:12], width=width, source=source):
                        items = [{**item, 'source': 'A source with a long name'} for item in load(date=date)]
                        text = '\n'.join(self.draw(items, width=width, **source))
                        self.assertIn('Post', text)
                        self.assertIn(cell_text.clip(date, 12)[:6], text)

    def test_control_characters_in_a_status_are_removed(self):
        line = next(line for line in self.draw(load(), 'Image unavailable: a\0b\x1b[31mc') if 'Image unavailable' in line)
        self.assertIn('a b [31mc', line)


class FeedTests(unittest.TestCase):
    def test_one_malformed_link_does_not_block_the_feed(self):
        item, = load(link='http://[bad/')
        self.assertEqual(item['title'], 'Post')
        self.assertEqual((dashboard.reddit_post_id('http://[bad/'), dashboard.reddit_comment_id('http://[bad/')), ('', ''))

    def test_an_enormous_image_size_is_not_a_number_to_parse(self):
        body = f'<img src="https://fixture.invalid/a.png" width="{"9" * 5000}" height="1">'
        self.assertEqual(dashboard.html_images(body), ('https://fixture.invalid/a.png',))
        self.assertEqual(load(body=body)[0]['title'], 'Post')
        self.assertEqual(dashboard.html_images('<img src="a.png" width="1" height="1">'), ())

    def test_addresses_are_decoded_once(self):
        body = '<img src="https://fixture.invalid/a?w=1&amp;region=us&amp;copy=2"><a href="https://fixture.invalid/b?x=1&amp;section=3">b</a>'
        self.assertEqual(dashboard.html_images(body), ('https://fixture.invalid/a?w=1&region=us&copy=2',))
        self.assertEqual(dashboard.html_links(body), ('https://fixture.invalid/b?x=1&section=3',))

    def test_expanding_entities_are_refused_before_parsing(self):
        long = '<!DOCTYPE rss [<!ENTITY a "' + 'A' * 10000 + '">]>'
        nested = '<!DOCTYPE rss [<!ENTITY a "AAAA"><!ENTITY b "&a;&a;&a;">]>'
        padded = '<!--' + 'x' * 200000 + '-->' + nested
        for head in (long, nested, padded):
            payload = feed(head=head).replace(b'text', b'&a;')
            for parse in (rss_sources.parse_feed, dashboard.parse_comment_feed, release_sources._claude_feed, release_sources._cohere_feed):
                with self.subTest(head=head[:40], parse=parse.__name__), self.assertRaisesRegex(ValueError, 'expanding XML entities'):
                    parse(payload)
        head = '<!DOCTYPE rss [<!ENTITY mdash "&#8212;"><!ENTITY amp "&#38;#38;">]>'
        item, = rss_sources.parse_feed(feed(head=head).replace(b'text', b'a&mdash;b &amp; c'))
        self.assertEqual(item['body'], 'a—b & c')

    def test_default_attributes_are_refused_before_parsing(self):
        for declared in ('CDATA "' + 'A' * 50000 + '"', 'CDATA #FIXED "x"', '(one|two) "one"'):
            payload = feed(head=f'<!DOCTYPE rss [<!ATTLIST b x {declared}>]>')
            for parse in (rss_sources.parse_feed, dashboard.parse_comment_feed, release_sources._claude_feed, release_sources._cohere_feed):
                with self.subTest(declared=declared[:20], parse=parse.__name__), self.assertRaisesRegex(ValueError, 'default XML attributes'):
                    parse(payload)
        self.assertEqual(load(head='<!DOCTYPE rss [<!ATTLIST rss version CDATA #IMPLIED>]>')[0]['title'], 'Post')

    def test_a_malformed_link_in_a_post_does_not_break_the_phone_page(self):
        body = ('<a href="http://[bad/">x</a><a href="http://fixture.invalid:port/">x</a><a href="javascript:alert(1)">x</a>'
                '<a href="https://www.techmeme.com/1">x</a><a href="https://fixture.invalid/story">x</a>')
        self.assertEqual(phone_server.article({'url': FEED}, 'Techmeme', body), 'https://fixture.invalid/story')
        self.assertEqual(phone_server.article({'url': FEED}, 'Techmeme', '<a href="http://[bad/">x</a>'), FEED)

    def test_a_date_without_a_weekday_counts(self):
        expected = date_rules.seconds('Wed, 30 Dec 2026 10:00:00 GMT')
        self.assertIsNotNone(expected)
        for value in ('30 Dec 2026 10:00:00 GMT', '30 Dec 2026 10:00:00 +0000', '2026-12-30T10:00:00Z'):
            self.assertEqual(date_rules.seconds(value), expected, value)
        for value in ('30 December', 'soon', '30 Foo 2026 '):
            self.assertIsNone(date_rules.seconds(value), value)


class ReachTests(unittest.TestCase):
    def test_only_web_addresses_open(self):
        with mock.patch.object(dashboard.webbrowser, 'open', return_value=True) as opened:
            for url in ('file:///System/Applications/Calculator.app', 'javascript:alert(1)', 'ssh://fixture.invalid/', '-a Calculator', 'https:///x'):
                self.assertIn('not a web address', dashboard.activate_reader_action({'url': url}, 0), url)
            opened.assert_not_called()
            self.assertIn('Opened', dashboard.activate_reader_action({'url': 'https://fixture.invalid/a'}, 0))
            opened.assert_called_once_with('https://fixture.invalid/a')

    def test_reddit_credentials_do_not_follow_a_redirect(self):
        replies = iter((b'{"access_token": "OWNED", "expires_in": 3600}', b'[{}, {"data": {"children": []}}]'))
        with mock.patch.dict(dashboard.os.environ, REDDIT_CLIENT_ID='owned', REDDIT_CLIENT_SECRET='owned'), \
                mock.patch.object(dashboard, '_reddit_token', None), \
                mock.patch.object(dashboard, 'fetch_url', side_effect=lambda *args, **options: next(replies)) as fetch:
            self.assertEqual(dashboard.load_comments('abc'), [])
        self.assertEqual([call.kwargs.get('allow_redirects') for call in fetch.call_args_list], [False, False])

    def test_the_image_worker_reports_a_code_not_the_servers_words(self):
        program = ('import image_http, io, runpy, sys\nfrom unittest import mock\nfrom urllib.error import HTTPError\n'
                   'import http_client\n'
                   'http_client.fetch_url = mock.Mock(side_effect=HTTPError("https://fixture.invalid/", 404, "no\\0pe", {}, None))\n'
                   'runpy.run_path("image_http.py", run_name="__main__")')
        done = subprocess.run([sys.executable, '-c', program], input=b'{"url": "https://fixture.invalid/", "user_agent": "owned"}',
                              capture_output=True, cwd=Path(image_http.__file__).parent, timeout=20)
        self.assertEqual((done.returncode, done.stderr.strip()), (1, b'HTTP 404'))


if __name__ == '__main__':
    unittest.main()
