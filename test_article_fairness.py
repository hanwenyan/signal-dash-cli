"""Bounded article checks must advance beyond their response-cache capacity."""
import copy
from contextlib import closing
import hashlib
import json
import unittest
from unittest import mock

import financial_articles as articles
import financial_signals as signals
import dashboard
import source_transport
from test_financial_articles import COHERE, NOW, page, post


def rows(count=100):
    return [post(number, url=f'https://cohere.com/blog/owned-{number}') for number in range(count)]


class ArticleFairnessTests(unittest.TestCase):
    def refresh(self, current, raw='', *, cycle=0, fail=False, **options):
        calls = []
        def fetch(url, seconds):
            calls.append(url)
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, articles.REQUEST_SECONDS)
            if fail:
                raise TimeoutError('OWN_PRIVATE_ERROR')
            return page('Only technical material.')
        incoming = copy.deepcopy(current)
        raw = articles.enrich(COHERE, incoming, raw, fetch=fetch,
                              now=NOW + cycle * articles.FAILURE_SECONDS, **options)
        self.assertLessEqual(len(calls), articles.MAX_REQUESTS)
        self.assertLessEqual(len(json.loads(raw)['entries']), articles.MAX_CACHE_ENTRIES)
        self.assertLessEqual(len(raw.encode()), articles.MAX_CACHE_BYTES)
        self.assertNotIn('OWN_PRIVATE_ERROR', raw)
        self.assertEqual([row['title'] for row in incoming], [row['title'] for row in current])
        self.assertEqual([row['body'] for row in incoming], [row['body'] for row in current])
        return raw, calls

    def test_all_100_candidates_are_eventually_checked_even_with_cache_eviction_and_failures(self):
        current = rows()
        for fail in (False, True):
            with self.subTest(failed=fail):
                visited, raw = set(), ''
                for cycle in range(100):
                    raw, calls = self.refresh(current, raw, cycle=cycle, fail=fail)
                    visited.update(calls)
                    # Serialization is the only progress carried across refreshes.
                    raw = json.dumps(json.loads(raw))
                    if len(visited) == 100:
                        break
                self.assertEqual(len(visited), 100, 'request-cache eviction starved later articles')

    def test_changing_head_gets_one_fast_slot_without_starving_the_remaining_snapshot(self):
        base = rows(99)
        visited, raw = set(), ''
        for cycle in range(100):
            head = post(1000 + cycle, url=f'https://cohere.com/blog/new-{cycle}')
            raw, calls = self.refresh([head, *base], raw, cycle=cycle, fail=True)
            self.assertEqual(calls[0], head['url'], 'a new publisher-head candidate lost its fast slot')
            visited.update(url for url in calls if url != head['url'])
        self.assertEqual(visited, {row['url'] for row in base})

    def test_two_new_head_items_are_reached_in_two_refreshes_even_when_the_first_failed(self):
        base, raw = rows(90), ''
        for cycle in range(3):
            raw, _ = self.refresh(base, raw, cycle=cycle)
        heads = [post(number, url=f'https://cohere.com/blog/new-{number}') for number in (1000, 1001)]
        current = [*heads, *base]
        seen = set()
        for cycle, expected in ((3, heads[0]['url']), (4, heads[1]['url'])):
            raw, calls = self.refresh(current, raw, cycle=cycle, fail=True)
            if expected not in seen:
                self.assertEqual(calls[0], expected)
            seen.update(calls)
        self.assertTrue({row['url'] for row in heads} <= seen)

    def test_legacy_cache_without_cursor_keeps_cached_annotations_and_initial_unchecked_priority(self):
        current = rows(6)
        raw, _ = self.refresh(current)
        value = json.loads(raw)
        value.pop('cursor', None)
        legacy = json.dumps(value)
        self.assertEqual(articles._load(raw, NOW, keep_expired=True), articles._load(legacy, NOW, keep_expired=True))
        raw, calls = self.refresh(current, legacy, cycle=1)
        self.assertEqual(calls, [current[2]['url'], current[3]['url']])

    def test_invalid_or_missing_cursor_is_data_not_a_fetch_destination(self):
        for cursor in ('file:///private/secret', 'x' * 8192, [], {}, None, '0' * 64):
            with self.subTest(kind=type(cursor).__name__):
                raw = json.dumps({'version': '1', 'entries': [], 'cursor': cursor})
                raw, calls = self.refresh(rows(3), raw)
                if cursor == '0' * 64:
                    self.assertEqual(calls[0], rows(1)[0]['url'])
                    self.assertEqual(len(set(calls)), 2)
                    self.assertTrue(set(calls) <= {row['url'] for row in rows(3)})
                else:
                    self.assertEqual(calls, [row['url'] for row in rows(2)])
                self.assertNotIn('file:///private/secret', raw)
                self.assertRegex(json.loads(raw)['cursor'], r'^[0-9a-f]{64}$')

    def test_duplicate_addresses_do_not_spend_multiple_slots_and_single_slot_still_rotates(self):
        current = rows(3)
        duplicated = [current[0], current[0], *current[1:]]
        raw, calls = self.refresh(duplicated)
        self.assertEqual(calls, [current[0]['url'], current[1]['url']])
        seen, raw = set(), ''
        with mock.patch.object(articles, 'MAX_REQUESTS', 1):
            for cycle in range(4):
                raw, calls = self.refresh(current, raw, cycle=cycle, fail=True)
                seen.update(calls)
        self.assertEqual(seen, {row['url'] for row in current})

    def test_deadline_skips_do_not_advance_cursor_and_cancellation_publishes_no_cache(self):
        current = rows(3)
        raw, _ = self.refresh(current)
        cursor = json.loads(raw)['cursor']
        skipped, calls = self.refresh(current, raw, cycle=2, clock=mock.Mock(side_effect=(0, 5, 5, 5, 5)))
        self.assertEqual(calls, [])
        self.assertEqual(json.loads(skipped)['cursor'], cursor)
        with mock.patch.object(articles, '_dump', wraps=articles._dump) as dump:
            with self.assertRaises(source_transport.SourceCancelled):
                articles.enrich(COHERE, rows(5), raw,
                    fetch=mock.Mock(side_effect=source_transport.SourceCancelled()),
                    now=NOW + 2 * articles.FAILURE_SECONDS)
            dump.assert_not_called()

    def test_cursor_is_small_opaque_state_and_disabled_sources_do_not_consume_it(self):
        raw, calls = self.refresh(rows(2))
        packet = json.loads(raw)
        self.assertEqual(set(packet), {'version', 'entries', 'cursor'})
        self.assertEqual(len(packet['cursor']), 64)
        self.assertNotEqual(packet['cursor'], hashlib.sha256(calls[0].encode()).hexdigest())
        fetch = mock.Mock(side_effect=AssertionError('disabled source fetched'))
        self.assertEqual(articles.enrich({**COHERE, 'financial_articles': 'False'}, rows(), raw, fetch=fetch), '')
        fetch.assert_not_called()

    def test_cursor_round_trips_through_async_commit_and_database_restart(self):
        import test_cache_jobs as fixtures
        case = fixtures.CacheJobTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        writer = case.writer()
        raw, visited = '', set()
        for cycle in range(2):
            if cycle:
                with closing(dashboard.open_cache(case.path)) as restarted:
                    state = {'id': 'b'}
                    dashboard.load_source_state(restarted, state)
                    raw = state['_finance_articles']
            current = rows()
            calls = []
            def fetch(url, seconds):
                calls.append(url)
                return page('Only technical material.')
            raw = articles.enrich(COHERE, current, raw, fetch=fetch,
                                  now=NOW + cycle * articles.FAILURE_SECONDS)
            result = case.run_job(writer, str(cycle), case.command('b', current, finance_articles=raw))
            self.assertFalse(result.value.effect.error)
            self.assertEqual(case.health(result.state, 'b')['_finance_articles'], raw)
            self.assertEqual(case.connection.execute("SELECT finance_articles FROM source_state WHERE source_id='b'").fetchone(), (raw,))
            self.assertEqual(calls[0], next(row['url'] for row in rows() if row['url'] not in visited))
            self.assertEqual(len(calls), 2)
            self.assertTrue(set(calls).isdisjoint(visited))
            visited.update(calls)
        self.assertEqual(case.connection.execute('SELECT SUM(read),SUM(saved),SUM(hidden) FROM items').fetchone(), (0, 0, 0))

    def test_moving_the_previous_scan_card_cannot_reset_or_starve_the_rotation(self):
        base, raw, visited = rows(), '', set()
        addresses = {hashlib.sha256((row['url'] + '\0' + signals.article_identity(row)).encode()).hexdigest(): row['url']
                     for row in base}
        for cycle in range(100):
            selected = addresses.get(json.loads(raw).get('cursor')) if raw else None
            current = [row for row in base if row['url'] != selected]
            current.extend(row for row in base if row['url'] == selected)
            raw, calls = self.refresh(current, raw, cycle=cycle)
            visited.update(calls)
            if len(visited) == 100:
                break
        self.assertEqual(len(visited), 100, 'publisher reordering reset the scan cursor')

    def test_removed_cursor_still_has_a_stable_successor_not_a_publisher_order_reset(self):
        current = rows(5)
        def address(row):
            return hashlib.sha256((row['url'] + '\0' + signals.article_identity(row)).encode()).hexdigest()
        missing = post(999, url='https://cohere.com/blog/removed')
        cursor = address(missing)
        cache = {(row['url'], signals.article_identity(row)):
                 {'url': row['url'], 'title': signals.article_identity(row), 'label': '', 'checked': NOW, 'ok': False}
                 for row in current}
        raw = articles._dump(cache, cursor=cursor)
        ordered = sorted(current, key=address)
        position = next((index for index, row in enumerate(ordered) if address(row) > cursor), 0)
        expected = (ordered[position:] + ordered[:position])[:2]
        raw, calls = self.refresh(current, raw, cycle=1, fail=True)
        self.assertEqual(calls, [row['url'] for row in expected])
        self.assertEqual(json.loads(raw)['cursor'], address(expected[-1]))


if __name__ == '__main__':
    unittest.main()
