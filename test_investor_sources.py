"""Official-page metadata regressions; synthetic notices, no live requests."""

import contextlib
import curses
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
from urllib.parse import parse_qs, urlsplit

import dashboard
import feed_sources
import investor_sources
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import headers, requests, response


def notice(provider: str = "alphabet-investor", identity: int = 1, **changes: object) -> dict[str, object]:
    prefix = {"alphabet-investor":"/investor/news/news-details/", "amazon-investor":"/news-release/news-release-details/",
              "oracle-investor":"/investor-news/news-details/"}[provider]
    return {"PressReleaseId": identity, "Headline": f"NOTICE_{identity}_FIXTURE",
            "PressReleaseDate": "10/06/2026 13:00:00", "LanguageId": 1,
            "LinkToDetailPage": prefix + f"2026/fixture-{identity}/default.aspx",
            "Category": "", "TagsList": [], **changes}


def packet(*records: object) -> bytes:
    return json.dumps({"GetPressReleaseListResult": list(records)}).encode()


def source(provider: str = "alphabet-investor") -> dict[str, str]:
    return {"id": provider, "title": provider, "type": "index", "provider": provider,
            "url": feed_sources.index_url(provider)}


def fixtures(provider: str) -> bytes:
    return packet(notice(provider, 1, Headline="RESULTS_NOTICE_FIXTURE", PressReleaseDate="07/22/2026 13:01:00"),
                  notice(provider, 2, Headline="UPCOMING_CALL_FIXTURE"),
                  notice(provider, 3, Headline="RESULTS_NOTICE_FIXTURE", PressReleaseDate="04/29/2026 13:01:00"))


class InvestorSourceTests(unittest.TestCase):
    def tearDown(self) -> None:
        dashboard.clear_content_caches()

    def test_defaults_use_bounded_public_metadata_not_general_press_or_private_keys(self) -> None:
        configured = {item['id']: item for item in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))}
        for provider in investor_sources.INVESTOR_URLS:
            with self.subTest(provider=provider):
                item = configured[provider]
                self.assertEqual((item['type'], item['provider']), ('index', provider))
                self.assertEqual(dashboard.refresh_interval(item), 900)
                self.assertEqual(item['url'], feed_sources.index_url(provider))
                query = parse_qs(urlsplit(item['url']).query)
                for name, value in (('pageSize', '50'), ('pageNumber', '0'), ('bodyType', '0'),
                                    ('year', '-1'), ('LanguageId', '1'), ('pressReleaseDateFilter', '1')):
                    self.assertEqual(query[name], [value])
                self.assertNotIn('apiKey', query)
                for field in dashboard.FILTER_FIELDS:
                    self.assertEqual(json.loads(item[field]), [])

    def test_one_fetch_per_refresh_with_sorted_publisher_dates_and_distinct_quarters(self) -> None:
        for provider in investor_sources.INVESTOR_URLS:
            with self.subTest(provider=provider):
                fetch = mock.Mock(return_value=fixtures(provider))
                items = dashboard.source_items(source(provider), fetch)
                fetch.assert_called_once_with(feed_sources.index_url(provider))
                self.assertEqual([item['published'] for item in items], ['2026-10-06', '2026-07-22', '2026-04-29'])
                self.assertEqual(items[1]['title'], items[2]['title'])
                self.assertNotEqual(dashboard.item_id(provider, items[1]), dashboard.item_id(provider, items[2]))
                self.assertEqual(len(dashboard.deduplicate_items(items)), 3)
                self.assertEqual(dashboard.reader_tabs(items[0], 'post'), '[ARTICLE]')
                self.assertIn('Headline-only feed', str(dashboard.preview_lines(items[0], 90)))

    def test_oracle_widget_category_origin_and_detail_prefix_are_bound_without_using_public_page_key(self):
        row = source('oracle-investor')
        parsed = urlsplit(row['url'])
        self.assertEqual(parsed.netloc, 'investor.oracle.com')
        self.assertEqual(parsed.path, '/feed/PressRelease.svc/GetPressReleaseList')
        self.assertEqual(parse_qs(parsed.query)['categoryId'], ['1cb807d2-208f-4bc3-9133-6a9ad45ac3b0'])
        self.assertNotIn('apiKey', parse_qs(parsed.query))
        valid = '/investor-news/news-details/2026/Own-Notice/default.aspx'
        self.assertEqual(investor_sources.announcement_url('oracle-investor', valid), 'https://investor.oracle.com'+valid)
        for other in ('/investor/news/news-details/2026/Own-Notice/default.aspx',
                      '/news-release/news-release-details/2026/Own-Notice/default.aspx',
                      'https://abc.xyz'+valid, 'https://investor.oracle.com.evil.invalid'+valid,
                      '/files/Own-Report.pdf', '/investor-news/news-details/2026/../Own-Notice/default.aspx'):
            with self.subTest(other=other):
                self.assertEqual(investor_sources.announcement_url('oracle-investor', other), '')

    def test_oracle_corrections_keep_publisher_identity_and_existing_read_save_hide_flags(self):
        provider = 'oracle-investor'
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            rows = dashboard.source_items(source(provider), lambda _: fixtures(provider))
            dashboard.cache_items(connection, provider, rows, 30)
            saved, hidden, _ = dashboard.cached_items(connection, provider)
            for flag in ('read', 'saved'):
                dashboard.set_item_flag(connection, provider, saved, flag, True)
            dashboard.set_item_flag(connection, provider, hidden, 'hidden', True)
            corrected = dashboard.source_items(source(provider), lambda _: packet(
                notice(provider, identity=2, Headline='CORRECTED_ORACLE_NOTICE',
                       LinkToDetailPage='/investor-news/news-details/2026/Corrected/default.aspx'),
                notice(provider, identity=1, Headline='CORRECTED_HIDDEN_ORACLE', PressReleaseDate='07/22/2026 13:01:00')))
            dashboard.cache_items(connection, provider, corrected, 30)
            current = dashboard.cached_items(connection, provider)
            self.assertEqual((current[0]['title'], current[0]['_read'], current[0]['_saved']), ('CORRECTED_ORACLE_NOTICE', '1', '1'))
            self.assertEqual(connection.execute('SELECT hidden FROM items WHERE source_id=? AND item_id=?',
                             (provider, hidden['_item_id'])).fetchone(), (1,))
            self.assertNotIn(hidden['_item_id'], {item['_item_id'] for item in current})

    def test_oracle_invalid_sibling_scope_cannot_silently_commit_a_partial_metadata_response(self):
        provider, row = 'oracle-investor', source('oracle-investor')
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(fixtures(provider), url=row['url'], ETag='"last-good"')):
                first = dashboard.refresh_source(row)
            dashboard.cache_items(connection, provider, first.items, 30, http_state=first)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            bad = packet(notice(provider, 11), notice(provider, 12,
                         LinkToDetailPage='/investor/news/news-details/2026/Sibling-Path/default.aspx'))
            with requests(response(bad, url=row['url'], ETag='"invalid"')), \
                    self.assertRaisesRegex(ValueError, 'keeping cached content'):
                dashboard.refresh_source(row)
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            self.assertEqual(connection.execute('SELECT etag FROM source_state').fetchone(), ('"last-good"',))

    def test_local_times_keep_day_precision_and_zoned_times_keep_their_real_instant(self) -> None:
        for value in ('10/06/2026 13:00:00', '2026-10-06T13:00:00', '2026-10-06'):
            self.assertEqual(investor_sources.publication_date(value), '2026-10-06')
        self.assertEqual(investor_sources.publication_date('2026-10-06T01:00:00+10:00'), '2026-10-05T15:00:00+00:00')
        self.assertEqual(investor_sources.publication_date('2026-10-06T13:00:00Z'), '2026-10-06T13:00:00+00:00')
        for value in ('', '02/30/2026 13:00:00', '10/06/2026 99:00:00', 'not a date',
                      '0001-01-01T00:00:00+01:00', '9999-12-31T23:59:59-01:00'):
            self.assertEqual(investor_sources.publication_date(value), '')

    def test_body_media_and_fetched_at_are_not_invented_from_metadata(self) -> None:
        record = notice(Body='<p>OTHER_BODY_MUST_NOT_RENDER</p><img src="https://example.invalid/logo.png">',
                        ShortBody='WRONG_SUMMARY', ThumbnailPath='https://example.invalid/logo.png',
                        Headline='A &amp; B\n\x1bCONTROL\x7fTITLE', TagsList=['home', 'home'], Category='Investor news')
        with mock.patch.object(dashboard.time, 'time', return_value=1):
            item = dashboard.source_items(source(), lambda _: packet(record))[0]
        self.assertEqual(item['body'], '')
        self.assertEqual(item['published'], '2026-10-06')
        self.assertEqual(item['title'], 'A & B CONTROLTITLE')
        self.assertEqual(json.loads(item['categories']), ['Investor news', 'home'])
        self.assertFalse({'image', 'images', 'video'} & item.keys())

    def test_publisher_links_pdf_letters_and_proxy_links_have_narrow_allowlists(self) -> None:
        provider = 'amazon-investor'
        for link in ('/news-release/news-release-details/2026/Fixture.with-dots/default.aspx',
                     '/files/doc_financials/2026/ar/Fixture-Shareholder-Letter.pdf',
                     '/files/doc_downloads/AnnualMeetingMaterials/2026/Fixture-Letter.pdf',
                     'https://www.ezodproxy.com/amazon/2026/proxy'):
            with self.subTest(link=link):
                item = investor_sources.parse_announcements(provider, packet(notice(provider, LinkToDetailPage=link)))[0]
                self.assertTrue(item['url'].startswith('https://'))
        for provider in investor_sources.INVESTOR_URLS:
            record = notice(provider)
            link = str(record['LinkToDetailPage'])
            canonical = investor_sources.announcement_url(provider, link)
            self.assertEqual(investor_sources.announcement_url('unknown-provider', link), '')
            self.assertEqual(investor_sources.announcement_url(provider, canonical + '?tracking=yes#fragment'), canonical)
            for bad in ('http://abc.xyz' + link, 'https://abc.xyz.evil.invalid' + link,
                        'https://user:password@abc.xyz' + link, 'https://abc.xyz:443' + link,
                        canonical.replace('https://', 'https://@'),
                        canonical.replace(urlsplit(canonical).hostname, urlsplit(canonical).hostname + ':0'),
                        'javascript:alert(1)', '/investor/', '/files/secret.txt',
                        '\t' + canonical, canonical.replace('/2026/', '/2026/../2026/'),
                        canonical.replace('fixture', 'fi\nxture'),
                        'https://www.ezodproxy.com/another-company/2026/proxy'):
                with self.subTest(provider=provider, link=bad):
                    self.assertEqual(investor_sources.announcement_url(provider, bad), '')

    def test_unknown_empty_html_malformed_and_oversized_payloads_fail_closed(self) -> None:
        for value in (b'<html>Unavailable</html>', b'{', b'[]', b'{}', packet(),
                      packet(*[notice(identity=i + 1) for i in range(51)])):
            with self.subTest(payload=value[:80]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                investor_sources.parse_announcements('alphabet-investor', value)
        with mock.patch.object(investor_sources, 'MAX_ANNOUNCEMENT_BYTES', 10), self.assertRaisesRegex(ValueError, 'limit'):
            investor_sources.parse_announcements('alphabet-investor', packet(notice()))
        with self.assertRaises(ValueError):
            investor_sources.parse_announcements('not-a-provider', packet(notice()))

    def test_one_invalid_record_does_not_silently_drop_an_announcement(self) -> None:
        cases = (None, notice(identity=True), notice(identity=0), notice(identity=2 ** 63),
                 notice(Headline=''), notice(Headline='x' * 2001), notice(Headline=[]),
                 notice(PressReleaseDate='invalid'), notice(PressReleaseDate=None),
                 notice(LanguageId=2), notice(LanguageId=True), notice(LinkToDetailPage='/unrelated'),
                 notice(Category=[]), notice(TagsList='home'), notice(TagsList=[None]))
        for invalid in cases:
            with self.subTest(record=invalid), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                investor_sources.parse_announcements('alphabet-investor', packet(notice(identity=10), invalid))

    def test_identical_duplicates_collapse_but_conflicting_publisher_ids_fail(self) -> None:
        self.assertEqual(len(investor_sources.parse_announcements('alphabet-investor', packet(notice(), notice()))), 1)
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            investor_sources.parse_announcements('alphabet-investor', packet(notice(), notice(Headline='Different')))

    def test_title_and_link_corrections_keep_read_saved_and_hidden_identity(self) -> None:
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            initial = dashboard.source_items(source(), lambda _: fixtures('alphabet-investor'))
            dashboard.cache_items(connection, 'alphabet-investor', initial, 30)
            saved, hidden, _ = dashboard.cached_items(connection, 'alphabet-investor')
            for flag in ('read', 'saved'):
                dashboard.set_item_flag(connection, 'alphabet-investor', saved, flag, True)
            dashboard.set_item_flag(connection, 'alphabet-investor', hidden, 'hidden', True)
            revised = dashboard.source_items(source(), lambda _: packet(
                notice(identity=2, Headline='CORRECTED_HEADLINE', LinkToDetailPage='/investor/news/news-details/2026/corrected/default.aspx'),
                notice(identity=1, Headline='CORRECTED_HIDDEN_HEADLINE', PressReleaseDate='07/22/2026 13:01:00')))
            dashboard.cache_items(connection, 'alphabet-investor', revised, 30)
            remaining = dashboard.cached_items(connection, 'alphabet-investor')
            self.assertEqual((remaining[0]['title'], remaining[0]['_read'], remaining[0]['_saved']), ('CORRECTED_HEADLINE', '1', '1'))
            self.assertNotIn(hidden['_item_id'], {item['_item_id'] for item in remaining})
            self.assertEqual(dashboard.item_id('alphabet-investor', revised[0]), saved['_item_id'])
            self.assertNotEqual(dashboard.item_id('amazon-investor', revised[0]), saved['_item_id'])

    def test_304_preserves_items_and_flags_without_reading_or_parsing_json(self) -> None:
        for provider in investor_sources.INVESTOR_URLS:
            current = source(provider)
            with self.subTest(provider=provider), contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
                with requests(response(fixtures(provider), url=current['url'], ETag='"fixture-one"')):
                    initial = dashboard.refresh_source(current)
                dashboard.cache_items(connection, provider, initial.items, 30, initial)
                saved = dashboard.cached_items(connection, provider)[0]
                dashboard.set_item_flag(connection, provider, saved, 'saved', True)
                before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
                dashboard.load_source_state(connection, current)
                state = {field: current.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
                reply = urllib.error.HTTPError(current['url'], 304, 'Not Modified', headers(), io.BytesIO())
                body = reply.fp
                with requests(reply) as opener, mock.patch.object(investor_sources, 'parse_announcements', side_effect=AssertionError('304 parsed')):
                    update = dashboard.refresh_source(current, state)
                self.assertTrue(body.closed)
                self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'), '"fixture-one"')
                self.assertIsNone(update.items)
                dashboard.record_source_unchanged(connection, provider, update)
                self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)

    def test_changed_schema_cannot_commit_validators_or_erase_cached_notices(self) -> None:
        current = source()
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            initial = dashboard.SourceRefresh(dashboard.source_items(current, lambda _: fixtures(current['id'])),
                                              dashboard.source_request_key(current), '"good"')
            dashboard.cache_items(connection, current['id'], initial.items, 30, initial)
            before = connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
            with requests(response(packet(notice(), None), url=current['url'], ETag='"bad"')), self.assertRaises(ValueError):
                dashboard.refresh_source(current)
            dashboard.record_source_error(connection, current['id'], 'Fixture changed schema')
            self.assertEqual(connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
            self.assertEqual(connection.execute('SELECT etag FROM source_state').fetchone()[0], '"good"')
            dashboard.load_source_state(connection, current)
            self.assertIn('Fixture changed schema', current['_error'])

    def test_quiet_archive_health_does_not_claim_recent_publication_or_complete_coverage(self) -> None:
        current = source('amazon-investor')
        with contextlib.closing(dashboard.open_cache(Path(':memory:'))) as connection:
            dashboard.cache_items(connection, current['id'], dashboard.source_items(current, lambda _: fixtures(current['id'])), 30)
            dashboard.load_source_state(connection, current)
            current['_items'] = dashboard.cached_items(connection, current['id'])
            self.assertEqual(dashboard.source_health_status(current), 'OK')
            health = dashboard.html_to_text(dashboard.source_health_item(current, dashboard.time.time())['body'])
            self.assertIn('A quiet feed is not a fetch failure', health)
            self.assertIn('does not guarantee full topic coverage', health)

    def test_actual_reader_replaces_other_body_and_keeps_bottom_actions_at_both_widths(self) -> None:
        layout = dashboard.ReaderLayout()
        for width in (96, 180):
            for provider in investor_sources.INVESTOR_URLS:
                items = dashboard.source_items(source(provider), lambda _: fixtures(provider))
                layout.render({'title': 'OLD_BODY_TITLE', 'body': '<p>OLD_BODY_MUST_CLEAR</p>'}, [], 'post', 80)
                for position in (0, 1):
                    window = GridWindow(width, 34)
                    with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                        dashboard.draw(window, [{**source(provider), '_items': items}], 0, items, position, 0,
                                       'Synthetic metadata check', 'preview', 'post', [], reader_action=1, reader_layout=layout)
                    _, items_end = dashboard.pane_layout(width)
                    reader = '\n'.join(window.line(row)[items_end + 2:] for row in range(2, 31))
                    self.assertIn(items[position]['title'], reader)
                    self.assertIn('Headline-only feed', reader)
                    self.assertNotIn('OLD_BODY_MUST_CLEAR', reader)
                    self.assertIn('COPY LINK', window.line(31))

    def test_real_curses_notices_keyboard_actions_save_refresh_and_quit_offline(self) -> None:
        for provider in investor_sources.INVESTOR_URLS:
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as directory:
                config, cache = Path(directory) / 'dashboard.toml', Path(directory) / 'cache.sqlite3'
                config.write_text(f'[[sources]]\nid="{provider}"\ntitle="Investor Fixture"\n'
                                  f'type="index"\nprovider="{provider}"\nrefresh_minutes=15\n')
                bootstrap = ('import dashboard, socket\n'
                             'socket.create_connection=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("network denied"))\n'
                             f'dashboard.fetch_url=lambda url, **kwargs: {fixtures(provider)!r}\n'
                             'dashboard.main()\n')
                with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                    terminal.read_until(b'Investor Fixture')
                    terminal.select_source(provider)
                    terminal.read_until(b'UPCOMING_CALL_FIXTURE')
                    terminal.read_until(b'Headline-only feed')
                    terminal.write(b'\t\x1b[B')
                    terminal.read_until(b'RESULTS_NOTICE_FIXTURE')
                    terminal.output.clear()
                    terminal.write(b'\x1b[C\x1b[C\x1b[C')
                    terminal.read_until(b'COPY LINK selected')
                    terminal.output.clear()
                    terminal.write(b'\x1b[D\x1b[D\x1b[Ds')
                    terminal.read_until(b'Saved.')
                    with contextlib.closing(dashboard.open_cache(cache)) as connection:
                        before_refresh = connection.execute('SELECT refreshed_at FROM source_state WHERE source_id = ?',
                                                            (provider,)).fetchone()[0]
                    terminal.output.clear()
                    terminal.write(b'r')
                    # ncurses emits changed cells, not a complete screen string.
                    # Waiting on the shared "Refresh" prefix can miss the update
                    # or match the earlier startup refresh instead.
                    terminal.read_until(b'Investor Fixture: 3 items.')
                    terminal.write(b'q')
                    self.assertEqual(terminal.wait(), 0)
                with contextlib.closing(dashboard.open_cache(cache)) as connection:
                    self.assertEqual(len(dashboard.cached_items(connection, provider)), 3)
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM items WHERE saved=1').fetchone()[0], 1)
                    self.assertGreater(connection.execute('SELECT refreshed_at FROM source_state WHERE source_id = ?',
                                                          (provider,)).fetchone()[0], before_refresh)


if __name__ == '__main__':
    unittest.main()
