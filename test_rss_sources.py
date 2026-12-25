"""Complete feed snapshots and cache failure isolation, with no live services."""

import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

import item_cache
import dashboard
import rss_sources
from item_store import BodyStore, item_body
from test_dashboard import GridWindow, TerminalHarness

URL = 'https://fixture.invalid/announcements.xml'


def rss(count, *, reverse=False):
    indices = reversed(range(count)) if reverse else range(count)
    return ('<rss><channel>' + ''.join(
        f'<item><title>Release {i:04}</title><link>https://fixture.invalid/release/{i}</link>'
        f'<pubDate>{datetime.fromtimestamp(1791676800 + i * 60, timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")}</pubDate>'
        f'<description>OWN_BODY_{i:04}_COMPLETE_END</description></item>' for i in indices
    ) + '</channel></rss>').encode()


def atom(count):
    return ('<feed xmlns="http://www.w3.org/2005/Atom">' + ''.join(
        f'<entry><title>Release {i:04}</title><link rel="self" href="https://fixture.invalid/api/{i}"/>'
        f'<link href="https://fixture.invalid/release/{i}"/><updated>2026-10-11T00:00:00Z</updated>'
        f'<content type="html">OWN_BODY_{i:04}_COMPLETE_END</content>'
        '<author><name>Ada</name></author><category term="release" label="Model release"/></entry>'
        for i in range(count)) + '</feed>').encode()


class FeedSnapshotTests(unittest.TestCase):
    def test_rss_entries_after_fifty_keep_distinct_complete_bodies_and_publisher_order(self):
        items = rss_sources.parse_feed(rss(120))
        self.assertEqual(len(items), 120)
        self.assertEqual([item['title'] for item in items], [f'Release {i:04}' for i in range(120)])
        self.assertEqual([item['body'] for item in items], [f'OWN_BODY_{i:04}_COMPLETE_END' for i in range(120)])
        self.assertTrue(items[119]['published'].endswith('01:59:00 GMT'))

    def test_atom_entries_after_fifty_keep_alternate_links_authors_dates_and_categories(self):
        items = rss_sources.parse_feed(atom(90))
        self.assertEqual(len(items), 90)
        for index, item in enumerate(items):
            self.assertEqual(item['url'], f'https://fixture.invalid/release/{index}')
            self.assertEqual(item['body'], f'OWN_BODY_{index:04}_COMPLETE_END')
            self.assertEqual((item['author'], item['published']), ('Ada', '2026-10-11T00:00:00Z'))
            self.assertEqual(json.loads(item['categories']), ['Model release'])

    def test_publisher_ranking_and_oldest_first_order_are_not_replaced_with_local_date_sort(self):
        for payload, expected in ((rss(90), range(90)), (rss(90, reverse=True), reversed(range(90)))):
            with self.subTest(reverse=payload == rss(90, reverse=True)):
                self.assertEqual([item['title'] for item in rss_sources.parse_feed(payload)],
                                 [f'Release {i:04}' for i in expected])

    def test_valid_empty_rss_and_atom_are_not_parser_failures(self):
        for payload in (b'<rss><channel><title>Quiet feed</title></channel></rss>',
                        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>Quiet feed</title></feed>'):
            with self.subTest(payload=payload):
                self.assertEqual(rss_sources.parse_feed(payload), [])

    def test_missing_or_multiple_rss_channels_fail_instead_of_certifying_empty_or_partial_data(self):
        for payload in (b'<rss/>', b'<rss><item><title>Misplaced release</title></item></rss>',
                        b'<rss><channel/><channel/></rss>',
                        b'<rss><new-layout><item><title>Release</title></item></new-layout></rss>'):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'one channel.*keeping cached'):
                rss_sources.parse_feed(payload)

    def test_wrapped_recognized_entries_cannot_become_a_successful_partial_snapshot(self):
        payloads = (
            b'<rss><channel><item><title>Visible</title></item><new-layout><item><title>Lost</title></item></new-layout></channel></rss>',
            b'<rss><channel/><item><title>Lost</title></item></rss>',
            b'<feed xmlns="http://www.w3.org/2005/Atom"><new-layout><entry><title>Lost</title></entry></new-layout></feed>',
        )
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'outside.*keeping cached'):
                rss_sources.parse_feed(payload)

    def test_foreign_extensions_are_not_mistaken_for_feed_entries(self):
        payload = b'<rss xmlns:extra="https://fixture.invalid/extension"><channel><item><title>Actual</title></item><extra:item><title>Not a post</title></extra:item></channel></rss>'
        self.assertEqual([item['title'] for item in rss_sources.parse_feed(payload)], ['Actual'])

    def test_malformed_xml_and_unsupported_roots_never_return_partial_results(self):
        with self.assertRaises(ET.ParseError):
            rss_sources.parse_feed(rss(90)[:-8])
        with self.assertRaisesRegex(ValueError, 'RSS/Atom.*keeping cached'):
            rss_sources.parse_feed(b'<html><body>Challenge</body></html>')

    def test_item_resource_limit_is_explicit_and_accepts_the_complete_boundary_snapshot(self):
        with mock.patch.object(rss_sources, 'MAX_FEED_ITEMS', 90):
            self.assertEqual(len(rss_sources.parse_feed(rss(90))), 90)
            with self.assertRaisesRegex(ValueError, 'entry resource limit.*keeping cached'):
                rss_sources.parse_feed(rss(91))

    def test_byte_resource_limit_runs_before_xml_allocation(self):
        with mock.patch.object(rss_sources, 'MAX_FEED_BYTES', 100), \
                mock.patch.object(rss_sources.ET, 'fromstring', side_effect=AssertionError('must not parse')):
            with self.assertRaisesRegex(ValueError, 'MiB resource limit.*keeping cached'):
                rss_sources.parse_feed(b'x' * 101)

    def test_full_production_entry_limit_is_not_another_fifty_entry_cutoff(self):
        self.assertEqual(len(rss_sources.parse_feed(rss(rss_sources.MAX_FEED_ITEMS))), rss_sources.MAX_FEED_ITEMS)
        with self.assertRaisesRegex(ValueError, 'entry resource limit'):
            rss_sources.parse_feed(rss(rss_sources.MAX_FEED_ITEMS + 1))

    def test_dashboard_adapter_preserves_reddit_cleanup_and_never_downloads_embedded_media(self):
        payload = b'<rss><channel><item><title>Picture</title><link>https://www.reddit.com/r/accelerate/comments/abc123/picture/</link><description>&lt;p&gt;OWN_CONTEXT&lt;/p&gt;&lt;img src="https://fixture.invalid/image.png"/&gt;</description></item></channel></rss>'
        with mock.patch.object(dashboard, 'materialize_image', side_effect=AssertionError('no image download')), \
                mock.patch.object(dashboard, 'materialize_video_thumbnail', side_effect=AssertionError('no thumbnail')):
            item = dashboard.load_feed(URL, lambda _: payload)[0]
        self.assertEqual((item['source'], item['_reddit_id']), (URL, 'abc123'))
        self.assertIn('OWN_CONTEXT', item['body'])
        self.assertEqual(dashboard.item_images(item), ['https://fixture.invalid/image.png'])


class FeedCacheIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.connection = dashboard.open_cache(Path(':memory:'))
        self.source = {'id': 'releases', 'title': 'Official releases', 'type': 'rss',
                       'url': URL, 'refresh_minutes': '15'}

    def tearDown(self):
        self.connection.close()

    def fetch(self, payload):
        def request(url, *, headers=None, response_metadata=None, **options):
            response_metadata.update(etag='"complete"', reusable='1')
            return payload
        return request

    def seed(self, payload=None):
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload or rss(120))):
            update = dashboard.refresh_source(self.source)
        dashboard.cache_items(self.connection, self.source['id'], update.items, retain_days=30, http_state=update)
        return update

    def state(self):
        dashboard.load_source_state(self.connection, self.source)
        return {field: self.source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}

    def test_identical_full_response_skips_row_writes_and_keeps_flags_and_validators(self):
        initial = self.seed()
        dashboard.set_item_flag(self.connection, 'releases', initial.items[0], 'saved', True)
        before = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        now = time.time() + 1000
        with mock.patch.object(dashboard.time, 'time', return_value=now), \
                mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))), \
                mock.patch.object(item_cache, 'cache_items', side_effect=AssertionError('identical rows rewritten')):
            report = dashboard.refresh_once(self.connection, [self.source], timeout_seconds=3)
        self.assertEqual((report['unchanged'], report['updated']), (1, 0))
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT content_at,refreshed_at,feed_digest,etag FROM source_state').fetchone(),
                         (now, now, initial.feed_digest, '"complete"'))

    def test_channel_clock_and_xml_formatting_do_not_rewrite_identical_reader_content(self):
        initial = self.seed()
        payload = rss(120).replace(b'<channel>', b'<channel>\n<lastBuildDate>Sun, 11 Oct 2026 12:00:00 GMT</lastBuildDate>\n')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload)):
            update = dashboard.refresh_source(self.source, self.state())
        self.assertIsNone(update.items)
        self.assertEqual(update.feed_digest, initial.feed_digest)

    def test_body_changes_beyond_fifty_are_not_masked_by_the_fingerprint(self):
        initial = self.seed()
        dashboard.set_item_flag(self.connection, 'releases', initial.items[75], 'saved', True)
        payload = rss(120).replace(b'OWN_BODY_0075_COMPLETE_END', b'CHANGED_RELEASE_0075_OWN_COMPLETE_END')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload)):
            update = dashboard.refresh_source(self.source, self.state())
        self.assertEqual(len(update.items), 120)
        self.assertNotEqual(update.feed_digest, initial.feed_digest)
        dashboard.cache_items(self.connection, 'releases', update.items, retain_days=30, http_state=update)
        row = self.connection.execute('SELECT data,saved FROM items WHERE item_id=?',
                                      (dashboard.item_id('releases', initial.items[75]),)).fetchone()
        self.assertEqual((json.loads(row[0])['body'], row[1]), ('CHANGED_RELEASE_0075_OWN_COMPLETE_END', 1))
        self.assertEqual(self.connection.execute('SELECT feed_digest FROM source_state').fetchone()[0], update.feed_digest)

    def test_publisher_order_dates_authors_and_categories_are_part_of_the_fingerprint(self):
        self.seed()
        state = self.state()
        for payload in (rss(120, reverse=True),
                        rss(120).replace(b'00:00:00 GMT', b'00:00:01 GMT'),
                        rss(120).replace(b'</channel>', b'<item><title>New author</title><author>Ada</author></item></channel>'),
                        rss(120).replace(b'<title>Release 0000</title>', b'<title>Release 0000</title><category>Model</category>')):
            with self.subTest(bytes=len(payload)), mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload)):
                self.assertIsNotNone(dashboard.refresh_source(self.source, state).items)

    def test_source_identity_retention_policy_and_missing_cache_cannot_reuse_an_old_fingerprint(self):
        self.seed()
        state = self.state()
        for source, candidate in (({**self.source, 'title': 'Renamed'}, state),
                                  ({**self.source, 'url': URL + '?new'}, state),
                                  ({**self.source, 'retain_unread': 'False'}, state),
                                  (self.source, {**state, 'cache_available': ''})):
            with self.subTest(source=source), mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))):
                self.assertIsNotNone(dashboard.refresh_source(source, candidate).items)

    def test_manual_force_returns_complete_content_even_when_its_fingerprint_matches(self):
        initial = self.seed()
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))):
            update = dashboard.refresh_source(self.source, self.state(), force=True)
        self.assertEqual(len(update.items), 120)
        self.assertEqual(update.feed_digest, initial.feed_digest)

    def test_304_does_not_renew_full_content_time_or_discard_the_fingerprint(self):
        initial = self.seed()
        before = self.connection.execute('SELECT content_at,feed_digest FROM source_state').fetchone()
        state = self.state()

        def unchanged(url, *, headers=None, response_metadata=None, **options):
            self.assertEqual(headers['If-None-Match'], '"complete"')
            response_metadata.update(etag='"complete"', reusable='1')
            raise dashboard.SourceNotModified

        with mock.patch.object(dashboard, 'fetch_url', side_effect=unchanged):
            update = dashboard.refresh_source(self.source, state)
        self.assertIsNone(update.items)
        self.assertEqual(update.feed_digest, '')
        dashboard.record_source_unchanged(self.connection, 'releases', update)
        self.assertEqual(self.connection.execute('SELECT content_at,feed_digest FROM source_state').fetchone(), before)
        self.assertEqual(before[1], initial.feed_digest)

    def test_row_mutations_invalidate_the_fingerprint_but_read_save_hide_flags_do_not(self):
        initial = self.seed()
        for flag in ('read', 'saved', 'hidden'):
            dashboard.set_item_flag(self.connection, 'releases', initial.items[0], flag, True)
            self.assertEqual(self.connection.execute('SELECT feed_digest FROM source_state').fetchone()[0], initial.feed_digest)
        with self.connection:
            self.connection.execute('UPDATE items SET data=? WHERE item_id=?',
                                    (json.dumps({'title': 'Different cached body', 'body': 'LOCAL_EDIT'}),
                                     dashboard.item_id('releases', initial.items[0])))
        self.assertEqual(self.connection.execute('SELECT feed_digest FROM source_state').fetchone()[0], '')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))):
            self.assertIsNotNone(dashboard.refresh_source(self.source, self.state()).items)

    def test_insert_and_delete_invalidate_only_the_affected_source_fingerprint(self):
        self.seed()
        other = {**self.source, 'id': 'other'}
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(3))):
            update = dashboard.refresh_source(other)
        dashboard.cache_items(self.connection, 'other', update.items, retain_days=30, http_state=update)
        for action in ('insert', 'delete'):
            initial = self.seed()
            with self.connection:
                if action == 'insert':
                    self.connection.execute("INSERT INTO items(source_id,item_id,position,data,updated_at) VALUES('releases','extra',9000,'{}',0)")
                else:
                    self.connection.execute("DELETE FROM items WHERE source_id='releases' AND item_id='extra'")
            self.assertEqual(self.connection.execute("SELECT feed_digest FROM source_state WHERE source_id='releases'").fetchone()[0], '')
            self.assertEqual(self.connection.execute("SELECT feed_digest FROM source_state WHERE source_id='other'").fetchone()[0], update.feed_digest)
            self.assertTrue(initial.feed_digest)

    def test_stale_worker_result_cannot_certify_rows_changed_since_its_snapshot(self):
        self.seed()
        state = self.state()
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))):
            update = dashboard.refresh_source(self.source, state)
        self.assertIsNone(update.items)
        with self.connection:
            self.connection.execute("DELETE FROM items WHERE source_id='releases' AND position=75")
        before = self.connection.execute('SELECT * FROM source_state').fetchall()
        with self.assertRaisesRegex(ValueError, 'matching committed snapshot'):
            dashboard.record_source_unchanged(self.connection, 'releases', update)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), before)

    def test_failed_cache_commit_rolls_back_rows_and_the_previous_fingerprint_together(self):
        self.seed()
        before_rows = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        before_state = self.connection.execute('SELECT * FROM source_state').fetchall()
        payload = rss(120).replace(b'OWN_BODY_0075_COMPLETE_END', b'CHANGED')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload)):
            update = dashboard.refresh_source(self.source, self.state())
        self.connection.execute("CREATE TRIGGER reject_feed_snapshot BEFORE INSERT ON source_state BEGIN SELECT RAISE(ABORT,'fixture rollback'); END")
        with self.assertRaisesRegex(dashboard.sqlite3.Error, 'fixture rollback'):
            dashboard.cache_items(self.connection, 'releases', update.items, retain_days=30, http_state=update)
        self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), before_rows)
        self.assertEqual(self.connection.execute('SELECT * FROM source_state').fetchall(), before_state)

    def test_valid_empty_snapshot_can_reuse_its_fingerprint_without_claiming_missing_rows(self):
        initial = self.seed(b'<rss><channel/></rss>')
        self.assertEqual(initial.items, [])
        self.assertEqual(self.state()['cache_available'], '1')
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(b'<rss><channel/></rss>')):
            update = dashboard.refresh_source(self.source, self.state())
        self.assertIsNone(update.items)
        dashboard.record_source_unchanged(self.connection, 'releases', update)
        self.assertEqual(self.connection.execute('SELECT item_count,feed_digest FROM source_state').fetchone(),
                         (0, initial.feed_digest))

    def test_legacy_cache_migration_preserves_original_body_and_flags_without_trusting_a_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.sqlite3'
            item = dashboard.load_feed(URL, lambda _: rss(1))[0]
            identity, original_json = dashboard.item_id('releases', item), json.dumps(item)
            with contextlib.closing(dashboard.sqlite3.connect(path)) as old, old:
                old.execute('CREATE TABLE items(source_id TEXT,item_id TEXT,position INTEGER,data TEXT,read INTEGER DEFAULT 0,saved INTEGER DEFAULT 0,hidden INTEGER DEFAULT 0,updated_at REAL,PRIMARY KEY(source_id,item_id))')
                old.execute('INSERT INTO items VALUES(?,?,?,?,?,?,?,?)', ('releases', identity, 0, original_json, 1, 1, 0, 1000))
                old.execute("CREATE TABLE source_state(source_id TEXT PRIMARY KEY,refreshed_at REAL,error TEXT NOT NULL DEFAULT '')")
                old.execute("INSERT INTO source_state VALUES('releases',1000,'')")
            with contextlib.closing(dashboard.open_cache(path)) as connection:
                self.assertEqual(connection.execute('SELECT data,read,saved,hidden FROM items').fetchone(),
                                 (original_json, 1, 1, 0))
                self.assertEqual(connection.execute('SELECT feed_digest FROM source_state').fetchone()[0], '')
                dashboard.load_source_state(connection, self.source)
                state = {field: self.source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}
                with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(1))):
                    update = dashboard.refresh_source(self.source, state)
                self.assertEqual(len(update.items), 1)
                dashboard.cache_items(connection, 'releases', update.items, retain_days=30, http_state=update)
                self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items').fetchone(), (1, 1, 0))

    def test_parser_upgrade_invalidates_only_rss_http_bindings(self):
        other = {'id': 'notes', 'type': 'index', 'provider': 'grok-api', 'title': 'Notes'}
        before = dashboard.source_request_key(other)
        with mock.patch.object(rss_sources, 'PARSER_VERSION', 'previous'):
            old_key = dashboard.source_request_key(self.source)
            self.assertEqual(dashboard.source_request_key(other), before)
        self.assertNotEqual(dashboard.source_request_key(self.source), old_key)
        state = {'request_key': old_key, 'etag': '"old"', 'cache_available': '1', 'content_at': str(time.time())}
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))) as request:
            update = dashboard.refresh_source(self.source, state)
        self.assertEqual(request.call_args.kwargs['headers'], {})
        self.assertEqual(len(update.items), 120)

    def test_collection_imports_beyond_fifty_and_preserves_existing_flags_and_bodies(self):
        original = dashboard.load_feed(URL, lambda _: rss(120))[:50]
        dashboard.cache_items(self.connection, 'releases', original, retain_days=30)
        for index, flag in enumerate(('read', 'saved', 'hidden')):
            dashboard.set_item_flag(self.connection, 'releases', original[index], flag, True)
        with mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(rss(120))):
            result = dashboard.refresh_once(self.connection, [self.source], timeout_seconds=3)
        self.assertEqual((result['updated'], result['sources'][0]['items']), (1, 120))
        self.assertEqual(self.connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 120)
        for index, flag in enumerate(('read', 'saved', 'hidden')):
            record = self.connection.execute(f'SELECT {flag}, data FROM items WHERE item_id=?',
                                             (dashboard.item_id('releases', original[index]),)).fetchone()
            self.assertEqual(record[0], 1)
            self.assertEqual(json.loads(record[1])['body'], f'OWN_BODY_{index:04}_COMPLETE_END')
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [self.source], bodies)) as store:
            rows = store.rows(source_id='releases', raw=True)
            self.assertEqual(item_body(rows[75]), 'OWN_BODY_0076_COMPLETE_END')  # hidden row 2 is omitted.

    def test_invalid_and_over_limit_snapshots_keep_original_rows_flags_and_good_validators(self):
        old = self.seed(rss(3))
        dashboard.set_item_flag(self.connection, 'releases', old.items[0], 'saved', True)
        rows = self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall()
        valid_state = self.connection.execute('SELECT content_at,request_key,etag,item_count,feed_digest FROM source_state').fetchone()
        now = time.time()
        for index, payload in enumerate((b'<rss/>', rss(91))):
            with self.subTest(payload_size=len(payload)), mock.patch.object(rss_sources, 'MAX_FEED_ITEMS', 90), \
                    mock.patch.object(dashboard, 'fetch_url', side_effect=self.fetch(payload)), \
                    mock.patch.object(dashboard.time, 'time', return_value=now + (index + 1) * 1000):
                result = dashboard.refresh_once(self.connection, [self.source], timeout_seconds=3)
            self.assertEqual(result['failed'], 1)
            self.assertEqual(self.connection.execute('SELECT * FROM items ORDER BY item_id').fetchall(), rows)
            self.assertEqual(self.connection.execute('SELECT content_at,request_key,etag,item_count,feed_digest FROM source_state').fetchone(), valid_state)
            dashboard.load_source_state(self.connection, self.source)
            self.assertEqual(dashboard.source_health_status(self.source), 'ERROR')

    def test_actual_draw_uses_the_selected_body_beyond_fifty_not_an_earlier_release(self):
        dashboard.cache_items(self.connection, 'releases', dashboard.load_feed(URL, lambda _: rss(120)), retain_days=30)
        with contextlib.closing(BodyStore(self.connection)) as bodies, \
                contextlib.closing(dashboard.make_queue_store(self.connection, [self.source], bodies)) as store:
            rows = store.rows(source_id='releases', raw=True)
            self.source['_items'] = rows
            for width, selected in ((96, 75), (180, 119)):
                window = GridWindow(width, 40)
                with mock.patch.object(dashboard.curses, 'ACS_HLINE', 0, create=True), \
                        mock.patch.object(dashboard.curses, 'ACS_VLINE', 0, create=True):
                    dashboard.draw(window, [self.source], 0, rows, selected, 0, 'Fixture snapshot',
                                   'preview', 'post', [])
                _, boundary = dashboard.pane_layout(width)
                text = ' '.join(' '.join(window.line(row)[boundary + 2:] for row in range(window.height)).split())
                self.assertIn(f'OWN_BODY_{selected:04}_COMPLETE_END', text)
                self.assertNotIn('OWN_BODY_0000_COMPLETE_END', text)

    def test_real_curses_navigation_and_save_reach_an_entry_beyond_fifty_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache = root / 'config.toml', root / 'cache.sqlite3'
            config.write_text(f'[[sources]]\nid="releases"\ntitle="Releases"\ntype="rss"\nurl="{URL}"\n')
            payload = rss(120).replace(b'OWN_BODY_0000_COMPLETE_END', b'STARTING_RELEASE_CONTEXT')
            payload = payload.replace(b'OWN_BODY_0075_COMPLETE_END', b'BEYOND_FIFTY_RELEASE_CONTEXT')
            # This fixture's newest story is 2026-10-11 01:59 UTC. Keep the
            # reader's Today clock beside it instead of expiring the test as
            # wall time advances. Real monotonic input/worker deadlines remain.
            bootstrap = (f'import dashboard\ndashboard.time.time=lambda:1791684000\n'
                         f'dashboard.fetch_url=lambda *args,**kwargs:{payload!r}\ndashboard.main()\n')
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                terminal.read_until(b'OWN_BODY_0119_COMPLETE_END')  # Today starts with the newest story.
                terminal.select_source('releases')  # Physical feed, in publisher order.
                terminal.read_until(b'STARTING_RELEASE_CONTEXT')
                terminal.write(b'\t' + b'j' * 75)
                terminal.read_until(b'BEYOND_FIFTY_RELEASE_CONTEXT')
                terminal.write(b'sq')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'Traceback', terminal.output)
            with contextlib.closing(dashboard.open_cache(cache)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 120)
                saved = connection.execute('SELECT data FROM items WHERE saved=1').fetchone()
                self.assertEqual(json.loads(saved[0])['body'], 'BEYOND_FIFTY_RELEASE_CONTEXT')


if __name__ == '__main__':
    unittest.main()
