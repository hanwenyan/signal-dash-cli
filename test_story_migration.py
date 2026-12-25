"""Authentic v1/v3 derived keys migrate without replacing cached originals."""
from contextlib import closing
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import unittest
from unittest import mock
import urllib.parse

import item_cache
import dashboard
import feed_identity
import flag_writes
from item_store import BodyReference, BodyStore, body_digest, item_body
import queue_store
import story_keys
from test_story_urls import post
from test_dashboard import TerminalHarness


ORIGINAL = 'source_id,item_id,position,data,read,saved,hidden,updated_at'
SOURCES = [{'id': identity, 'title': identity, 'type': 'rss', 'url': f'https://fixture.invalid/{identity}/feed'} for identity in ('a', 'other')]
STORY_COLUMNS = 'queue_story, source_id, position, read, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'
UNREAD_COLUMNS = 'read, COALESCE(queue_time,0) DESC, source_id, position, queue_story, queue_time, item_id, saved, queue_title, queue_author, queue_categories, hidden, queue_version'


def legacy_url(item):
    """Frozen shipped v1 canonical policy, not the new URL implementation."""
    if item.get('_kind') not in {None, '', 'feed', 'model', 'release-note'}: return ''
    parsed = urllib.parse.urlsplit(item.get('url', ''))
    host = (parsed.hostname or '').lower()
    platform = next((domain for domain in ('reddit.com', 'techmeme.com') if host == domain or host.endswith('.' + domain)), '')
    if platform:
        for link in dashboard.html_links(item.get('body', '')):
            candidate = urllib.parse.urlsplit(link)
            candidate_host = (candidate.hostname or '').lower()
            if candidate.scheme in {'http', 'https'} and not (candidate_host == platform or candidate_host.endswith('.' + platform)):
                parsed, host = candidate, candidate_host
                break
    if parsed.scheme not in {'http', 'https'} or not host: return ''
    host = host.removeprefix('www.')
    if parsed.port and parsed.port not in {80, 443}: host += ':' + str(parsed.port)
    query = sorted((key, value) for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
                   if not key.lower().startswith('utm_') and key.lower() not in {'fbclid', 'gclid', 'mc_cid', 'mc_eid', 'ref', 'ref_src', 'ref_url', 'source'})
    fragment = ''
    if item.get('_kind') == 'release-note':
        if item.get('_release_scope') == 'model' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}', parsed.fragment): return ''
        fragment = parsed.fragment
    return urllib.parse.urlunsplit(('https', host, parsed.path.rstrip('/') or '/', urllib.parse.urlencode(query), fragment))


def legacy_summary(item):
    metadata = {key: value for key, value in item.items() if key not in {'body', '_body_ref'}}
    enriched = {**metadata, 'body': item.get('body', '')}
    dashboard.enrich_media(enriched)  # The media policy is unchanged in this migration.
    for name in ('image', 'images', 'video'):
        if name in enriched: metadata[name] = enriched[name]
        else: metadata.pop(name, None)
    metadata['_body_digest'] = body_digest(item.get('body', ''))
    metadata['_story_url'] = legacy_url(item)
    return json.dumps(metadata)


def legacy_indexes(connection):
    definitions = {
        'items_queue_story': f'CREATE INDEX items_queue_story ON items ({STORY_COLUMNS}) WHERE hidden = 0 AND queue_version = 3',
        'items_unread_order': f'CREATE INDEX items_unread_order ON items ({UNREAD_COLUMNS}) WHERE hidden = 0 AND queue_version = 3',
        'items_queue_time': 'CREATE INDEX items_queue_time ON items (queue_time DESC, source_id, position) WHERE hidden = 0 AND queue_version = 3',
        'items_queue_until': 'CREATE INDEX items_queue_until ON items (queue_until DESC, source_id, position) WHERE hidden = 0 AND queue_version = 3',
        'items_today_order': 'CREATE INDEX items_today_order ON items (COALESCE(queue_time,0) DESC, source_id, position) WHERE hidden = 0 AND queue_version = 3',
        'items_author_filter': 'CREATE INDEX items_author_filter ON items (source_id, queue_author, queue_story) WHERE hidden = 0 AND queue_version = 3 AND saved = 0',
        'items_missing_projection': 'CREATE INDEX items_missing_projection ON items (source_id, item_id) WHERE (summary IS NULL OR summary_version != 1 OR queue_version != 3)',
        feed_identity.INDEX: f'CREATE INDEX {feed_identity.INDEX} ON items (source_id, {feed_identity.PAGE}, {feed_identity.SPLIT}, {feed_identity.KEY}) WHERE {feed_identity.predicate(1)}',
    }
    for name, sql in definitions.items():
        connection.execute('DROP INDEX ' + name)
        connection.execute(sql)


def seed_legacy(path, sources):
    with closing(dashboard.open_cache(path)) as connection:
        for identity, rows in sources.items(): dashboard.cache_items(connection, identity, rows, 30)
        with connection:
            for identity, rows in sources.items():
                for item in rows:
                    stored = connection.execute('SELECT item_id,data FROM items WHERE source_id=? AND json_extract(data,\'$.title\')=?',
                                                (identity, item['title'])).fetchone()
                    original = json.loads(stored[1])
                    summary = legacy_summary(original)
                    projection = (*queue_store.projection(summary, dashboard.timestamp_seconds)[:-1], 3)
                    connection.execute('UPDATE items SET summary=?,summary_version=1,' + ','.join(name + '=?' for name in queue_store.PROJECTION_NAMES)
                                       + ' WHERE source_id=? AND item_id=?', (summary, *projection, identity, stored[0]))
            legacy_indexes(connection)


class StoryMigrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory(prefix='signal-dash-story-policy-'))
        self.path = Path(self.directory) / 'owned.sqlite3'
        self.addCleanup(dashboard.clear_content_caches)

    def state(self, connection):
        return (connection.execute('SELECT * FROM items ORDER BY source_id,item_id').fetchall(),
                connection.execute('SELECT * FROM source_state ORDER BY source_id').fetchall())

    def pair(self):
        return [post('https://fixture.invalid/post?source=' + value, title=value, body='OWN_' + value + '_END')
                for value in ('one', 'two')]

    def test_known_v1_v3_schema_opens_without_body_reads_and_preserves_custom_index(self):
        seed_legacy(self.path, {'a': self.pair()})
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('CREATE INDEX own_custom_index ON items(saved,item_id)')
            before = self.state(connection)
        actual = sqlite3.connect(self.path)
        def authorize(action, table, field, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field == 'data' else sqlite3.SQLITE_OK
        actual.set_authorizer(authorize)
        with mock.patch.object(dashboard.sqlite3, 'connect', return_value=actual):
            reopened = dashboard.open_cache(self.path)
        reopened.set_authorizer(None)
        try:
            self.assertEqual(self.state(reopened), before)
            self.assertIsNotNone(reopened.execute("SELECT sql FROM sqlite_master WHERE name='own_custom_index'").fetchone())
            self.assertIn('summary_version IN (1, 2)', reopened.execute('SELECT sql FROM sqlite_master WHERE name=?', (feed_identity.INDEX,)).fetchone()[0])
        finally: reopened.close()

    def test_direct_url_upgrade_is_metadata_only_including_hidden_and_saved_rows(self):
        rows = [*self.pair(), post('https://www.fixture.invalid/notice/', title='third', image='https://fixture.invalid/image.png')]
        seed_legacy(self.path, {'a': rows, 'other': rows})
        with closing(dashboard.open_cache(self.path)) as connection:
            with connection: connection.execute("UPDATE items SET read=position%2,saved=(position=0),hidden=(position=2)")
            before, states = self.state(connection)
            def authorize(action, table, field, *_):
                if table == 'items' and (action == sqlite3.SQLITE_READ and field == 'data' or
                        action == sqlite3.SQLITE_UPDATE and field not in {'summary', 'summary_version', 'queue_story', 'queue_digest', 'queue_version'}):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorize)
            try:
                with mock.patch.object(queue_store, 'projection', side_effect=AssertionError('unrelated projection recomputed')):
                    dashboard.ensure_item_summaries(connection, 'a')
            finally: connection.set_authorizer(None)
            after, after_states = self.state(connection)
            self.assertEqual([row[:8] for row in after], [row[:8] for row in before])
            self.assertEqual(after_states, states)
            self.assertEqual([row for row in after if row[0] == 'other'], [row for row in before if row[0] == 'other'])
            current = connection.execute("SELECT summary,summary_version,queue_story,queue_digest,queue_version FROM items WHERE source_id='a' ORDER BY position").fetchall()
            for item, (summary, version, canonical, digest, projection) in zip(rows, current):
                self.assertEqual((version, projection), (dashboard.ITEM_SUMMARY_VERSION, queue_store.PROJECTION_VERSION))
                self.assertEqual(canonical, dashboard.story_url(item))
                self.assertEqual(json.loads(summary)['_body_digest'], body_digest(item['body']))
                self.assertEqual(digest, hashlib.sha256(summary.encode()).hexdigest())
            changes = connection.total_changes
            dashboard.ensure_item_summaries(connection, 'a')
            self.assertEqual(connection.total_changes, changes)

    def test_platform_targets_recover_only_their_originals_once_without_reenriching_media(self):
        rows = [*self.pair(),
                post('https://reddit.com/r/owned/comments/one/', title='reddit', body='<a href="https://fixture.invalid/post?ref=one">REDDIT_OWN</a>'),
                post('https://techmeme.com/260101/p1', title='techmeme', body='<a href="https://fixture.invalid/post?ref=two">TECHMEME_OWN</a>')]
        seed_legacy(self.path, {'a': rows})
        with closing(dashboard.open_cache(self.path)) as connection:
            before = connection.execute(f'SELECT {ORIGINAL} FROM items ORDER BY item_id').fetchall()
            statements = []
            connection.set_trace_callback(statements.append)
            try:
                with mock.patch.object(item_cache, 'item_summary', side_effect=AssertionError('trusted media/body summary rebuilt')):
                    dashboard.ensure_item_summaries(connection, 'a')
            finally: connection.set_trace_callback(None)
            self.assertEqual(len([sql for sql in statements if sql.startswith('SELECT data FROM items')]), 2)
            for item, (summary,) in zip(rows, connection.execute("SELECT summary FROM items WHERE source_id='a' ORDER BY position")):
                self.assertEqual(json.loads(summary)['_story_url'], dashboard.story_url(item))
            self.assertEqual(connection.execute(f'SELECT {ORIGINAL} FROM items ORDER BY item_id').fetchall(), before)

    def test_bad_digest_or_malformed_metadata_repairs_only_the_affected_original(self):
        for corruption in ('digest', 'shape'):
            with self.subTest(corruption=corruption):
                seed_legacy(self.path, {'a': self.pair()})
                with closing(dashboard.open_cache(self.path)) as connection:
                    with connection:
                        if corruption == 'digest': connection.execute("UPDATE items SET queue_digest='bad' WHERE item_id=(SELECT item_id FROM items ORDER BY position LIMIT 1)")
                        else: connection.execute('UPDATE items SET summary=?,queue_digest=? WHERE item_id=(SELECT item_id FROM items ORDER BY position LIMIT 1)', ('[]', hashlib.sha256(b'[]').hexdigest()))
                    before = connection.execute(f'SELECT {ORIGINAL} FROM items ORDER BY item_id').fetchall()
                    native = dashboard.item_summary
                    with mock.patch.object(item_cache, 'item_summary', wraps=native) as build:
                        dashboard.ensure_item_summaries(connection, 'a')
                    self.assertEqual(build.call_count, 1)
                    self.assertEqual(connection.execute(f'SELECT {ORIGINAL} FROM items ORDER BY item_id').fetchall(), before)

    def test_cancelled_upgrade_rolls_back_current_source_and_retry_is_complete(self):
        seed_legacy(self.path, {'a': self.pair()})
        with closing(dashboard.open_cache(self.path)) as connection:
            before, changes = self.state(connection), connection.total_changes
            def check():
                if connection.total_changes > changes: raise InterruptedError('owned migration cancellation')
            with self.assertRaises(InterruptedError): dashboard.ensure_item_summaries(connection, 'a', check=check)
            self.assertEqual(self.state(connection), before)
            dashboard.ensure_item_summaries(connection, 'a')
            self.assertEqual(connection.execute('SELECT DISTINCT summary_version,queue_version FROM items').fetchall(), [(2, 4)])

    def test_failed_refresh_preserves_legacy_metadata_and_originals(self):
        seed_legacy(self.path, {'a': self.pair()})
        with closing(dashboard.open_cache(self.path)) as connection:
            with connection:
                connection.execute("CREATE TRIGGER own_failure BEFORE INSERT ON items WHEN json_extract(NEW.data,'$.title')='reject' BEGIN SELECT RAISE(ABORT,'owned refresh rejection'); END")
            before = self.state(connection)
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'owned refresh rejection'):
                dashboard.cache_items(connection, 'a', [post('https://fixture.invalid/new', title='reject')], 30)
            self.assertEqual(self.state(connection), before)

    def test_refresh_resolves_compatible_legacy_publisher_ids_without_duplicate_history(self):
        payload = b'<rss><channel><item><guid>stable-guid</guid><title>GUID post</title><link>https://fixture.invalid/post?source=one</link><description>OWN_GUID_BODY_END</description></item></channel></rss>'
        with mock.patch.object(dashboard, 'fetch_url', return_value=payload):
            row = dashboard.load_feed('https://fixture.invalid/a/feed')[0]
        seed_legacy(self.path, {'a': [row]})
        with closing(dashboard.open_cache(self.path)) as connection:
            with connection: connection.execute('UPDATE items SET read=1,saved=1,hidden=1')
            identity = connection.execute('SELECT item_id FROM items').fetchone()[0]
            dashboard.cache_items(connection, 'a', [row], 30)
            self.assertEqual(connection.execute('SELECT item_id,read,saved,hidden,summary_version,queue_version FROM items').fetchall(), [(identity, 1, 1, 1, 2, 4)])

    def test_headless_shared_page_split_keeps_protected_legacy_history_pending_not_misversioned(self):
        def entry(number):
            payload = ('<rss><channel><item><guid>stable-' + str(number) + '</guid><title>Post ' + str(number) + '</title>'
                       '<link>https://fixture.invalid/shared</link><description>OWN_' + str(number) + '_END</description></item></channel></rss>').encode()
            with mock.patch.object(dashboard, 'fetch_url', return_value=payload):
                return dashboard.load_feed('https://fixture.invalid/a/feed')[0]
        for hidden in (0, 1):
            with self.subTest(hidden=hidden):
                path = Path(self.directory) / ('protected-' + str(hidden) + '.sqlite3')
                old, incoming = entry(1), entry(2)
                seed_legacy(path, {'a': [old]})
                with closing(dashboard.open_cache(path)) as connection:
                    with connection: connection.execute('UPDATE items SET read=1,saved=1,hidden=?', (hidden,))
                    identity, original = connection.execute('SELECT item_id,data FROM items').fetchone()
                    dashboard.cache_items(connection, 'a', [incoming], 30)
                    stored, read, saved, actual_hidden, summary, version, projection = connection.execute(
                        'SELECT data,read,saved,hidden,summary,summary_version,queue_version FROM items WHERE item_id=?', (identity,)).fetchone()
                    self.assertEqual((read, saved, actual_hidden, version, projection), (1, 1, hidden, 1, 0))
                    for key in ('body', 'title', 'url'):
                        self.assertEqual(json.loads(stored)[key], json.loads(original)[key])
                    self.assertTrue(feed_identity.valid(json.loads(summary)['_feed_entry_key']))
                    self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone()[0], 2)
                    self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items WHERE item_id!=?', (identity,)).fetchone(), (0, 0, 0))
                    with closing(BodyStore(connection)) as bodies, closing(dashboard.make_queue_store(connection, [SOURCES[0]], bodies)) as store:
                        rows = list(store.rows(source_id='a'))
                        self.assertEqual(len(rows), 2 - hidden)
                        self.assertEqual(item_body(rows[0]), 'OWN_2_END')
                    self.assertEqual(connection.execute('SELECT summary_version,queue_version,read,saved,hidden FROM items WHERE item_id=?', (identity,)).fetchone(),
                                     (2, 4, 1, 1, hidden))

    def test_stale_grouped_read_rejects_atomically_after_destination_split(self):
        seed_legacy(self.path, {'a': self.pair()})
        with closing(dashboard.open_cache(self.path)) as connection, closing(BodyStore(connection)) as bodies:
            members = []
            for identity, summary in connection.execute('SELECT item_id,summary FROM items ORDER BY position'):
                metadata = json.loads(summary)
                metadata['_body_ref'] = BodyReference(bodies, 'a', identity, metadata.pop('_body_digest'), metadata.pop('_story_url'))
                metadata.update(_source_id='a', _item_id=identity)
                members.append(metadata)
            group = dashboard.deduplicate_items(members)[0]
            self.assertEqual(len(group['_group_items']), 2)
            command = flag_writes.freeze('a', group, 'read', True, dashboard.item_id)
            dashboard.ensure_item_summaries(connection, 'a')
            self.assertFalse(flag_writes.apply(connection, command))
            self.assertEqual(connection.execute('SELECT read FROM items ORDER BY position').fetchall(), [(0,), (0,)])
            with closing(dashboard.make_queue_store(connection, [SOURCES[0]], bodies)) as store:
                current = list(store.rows(source_id='a'))
                self.assertEqual(len(current), 2)
                self.assertEqual([item_body(item) for item in current], ['OWN_one_END', 'OWN_two_END'])
                with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('receipt loaded body')):
                    fresh = flag_writes.freeze('a', current[0], 'read', True, dashboard.item_id)
                def deny_body(action, table, field, *_):
                    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items' and field in {'data', 'summary'} else sqlite3.SQLITE_OK
                connection.set_authorizer(deny_body)
                try: self.assertTrue(flag_writes.apply(connection, fresh))
                finally: connection.set_authorizer(None)
                self.assertEqual(connection.execute('SELECT read FROM items ORDER BY position').fetchall(), [(1,), (0,)])
                self.assertNotIn('fixture.invalid', json.dumps(asdict(fresh)))


class StoryTerminalTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'requires an owned PTY')
    def test_migrated_destinations_keep_own_bodies_read_flags_and_arrow_actions(self):
        with tempfile.TemporaryDirectory(prefix='signal-dash-story-terminal-') as directory:
            root = Path(directory)
            cache, config, record = root/'owned.sqlite3', root/'owned.toml', root/'draw.json'
            rows = [post('https://fixture.invalid/post?source=' + name, title=name, body='OWN_' + name + '_END')
                    for name in ('one', 'two')]
            seed_legacy(cache, {'a': rows})
            config.write_text('[[sources]]\nid="a"\ntitle="Owned source"\ntype="rss"\nurl="https://fixture.invalid/a/feed"\nrefresh_minutes=360\n')
            bootstrap = f'''
import json
from pathlib import Path
import dashboard
actions=[]
dashboard.RefreshSchedule.submit_due=lambda *args,**kwargs: 0
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
def opened(url):
    actions.append(['open',url])
    return True
def copied(command,**kwargs):
    assert command==['pbcopy'], 'unexpected external process'
    actions.append(['copy',kwargs['input'].decode()])
dashboard.webbrowser.open=opened
original_which=dashboard.shutil.which
dashboard.shutil.which=lambda name: '/owned/pbcopy' if name=='pbcopy' else original_which(name)
dashboard.subprocess.run=copied
draw=dashboard.draw
def tracked(*args,**kwargs):
    result=draw(*args,**kwargs)
    window=args[0]
    height,width=window.getmaxyx()
    items=args[3]
    item=(items.cached_item(args[4]) if hasattr(items,'cached_item') else items[args[4]]) if items else {{}}
    item=item or {{}}
    text=chr(10).join(window.instr(row,0,width).decode(errors='replace') for row in range(height))
    state={{'source':args[1][args[2]]['id'],'focus':args[7],'title':item.get('title'),
           'action':args[10],'text':text,'actions':list(actions)}}
    target=Path({str(record)!r})
    temporary=target.with_suffix('.tmp')
    temporary.write_text(json.dumps(state))
    temporary.replace(target)
    return result
dashboard.draw=tracked
dashboard.main()
'''
            with TerminalHarness('--config', str(config), '--cache', str(cache), bootstrap=bootstrap) as terminal:
                def await_state(predicate):
                    deadline, state = time.monotonic()+4, {}
                    while time.monotonic()<deadline:
                        if record.exists():
                            state=json.loads(record.read_text())
                            if predicate(state): return state
                        self.assertIsNone(terminal.wait(timeout=.025), f'reader exited early: {bytes(terminal.output[-1000:])!r}')
                    self.fail(f'expected migrated reader state not reached: {state}')

                try:
                    terminal.read_until(b'SOURCES')
                except AssertionError as error:
                    self.fail(f'{error}; exit={terminal.process.poll()}; tail={bytes(terminal.output[-1400:])!r}')
                terminal.select_source('a')
                state=await_state(lambda row: row['source']=='a' and row['title']=='one' and 'OWN_one_END' in row['text'])
                self.assertNotIn('OWN_two_END', state['text'])
                terminal.write(b'\x1b[C')
                await_state(lambda row: row['focus']=='items' and row['title']=='one')
                terminal.write(b'\x1b[B')
                state=await_state(lambda row: row['title']=='two' and 'OWN_two_END' in row['text'])
                self.assertNotIn('OWN_one_END', state['text'])
                terminal.write(b'\x1b[C'*2)
                await_state(lambda row: row['focus']=='preview' and row['action']==0)
                terminal.write(b'\r')
                await_state(lambda row: len(row['actions'])==1)
                terminal.write(b'\x1b[C\r')
                state=await_state(lambda row: len(row['actions'])==2)
                self.assertEqual(state['actions'], [['open', rows[1]['url']], ['copy', rows[1]['url']]])
                terminal.write(b'q')
                self.assertEqual(terminal.wait(), 0)
                self.assertNotIn(b'ResourceWarning', terminal.output)
                self.assertNotIn(b'Traceback', terminal.output)
            with closing(sqlite3.connect(cache.resolve().as_uri()+'?mode=ro', uri=True)) as connection:
                self.assertEqual(connection.execute('SELECT read,saved,hidden,summary_version,queue_version FROM items ORDER BY position').fetchall(),
                                 [(1,0,0,2,4),(0,0,0,2,4)])
                self.assertEqual([json.loads(row[0]) for row in connection.execute('SELECT data FROM items ORDER BY position')], rows)


if __name__ == '__main__': unittest.main()
