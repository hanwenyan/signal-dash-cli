"""Offline article-policy, bounded worker/cache and native queue regressions."""
from contextlib import closing
import copy
import curses
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import cache_jobs
import dashboard
import financial_articles as articles
import financial_signals as signals
from item_store import BodyStore, item_body
import source_transport
from test_dashboard import GridWindow
from test_source_transport import result


NOW = 1792195200.0
MISTRAL = {'id': 'mistral-news', 'title': 'Mistral News', 'type': 'rss',
           'group': 'AI labs & APIs', 'url': 'https://mistral.ai/rss.xml'}
COHERE = {'id': 'cohere-blog', 'title': 'Cohere Blog', 'type': 'index', 'provider': 'cohere-blog',
          'group': 'AI labs & APIs', 'url': 'https://cohere.com/blog'}


def post(number=0, **fields):
    return {'title': f'An indirect announcement {number}', 'url': f'https://mistral.ai/news/fixture-{number}',
            'published': '2026-10-16', 'body': f'<p>OWN_ORIGINAL_BODY_{number}_END</p>',
            '_kind': 'feed', **fields}


def page(text, *, before='', after=''):
    return f'<html><body>{before}<main><article><p>{text}</p></article></main>{after}</body></html>'.encode()


ACQUISITION = page('We have entered into a definitive agreement to acquire Example AI.')


class PolicyAndParserTests(unittest.TestCase):
    def test_only_supported_official_sources_in_ai_group_are_enabled_and_can_opt_out(self):
        self.assertTrue(articles.enabled(MISTRAL))
        self.assertTrue(articles.enabled(COHERE))
        for source in ({**MISTRAL, 'group': 'Daily brief'}, {**MISTRAL, 'url': 'https://example.invalid/feed'},
                       {**MISTRAL, 'financial_articles': 'False'}, {**COHERE, 'financial_articles': False},
                       {'type': 'gmail', 'group': 'AI labs & APIs'},
                       {'type': 'rss', 'group': 'AI labs & APIs', 'url': 'https://www.reddit.com/r/owned/.rss'}):
            with self.subTest(source=source):
                self.assertFalse(articles.enabled(source))

    def test_article_destinations_are_exact_https_routes_with_no_credentials_ports_or_queries(self):
        for value in ('https://mistral.ai/news/example', 'https://cohere.com/blog/example/',
                      'https://cohere.com/blog/example#section'):
            self.assertEqual(signals.article_url(value), value.split('#')[0])
        for value in ('http://mistral.ai/news/example', 'https://mistral.ai.evil.invalid/news/example',
                      'https://mistral.ai@127.0.0.1/news/example', 'https://mistral.ai:443/news/example',
                      'https://cohere.com/blog/example?token=secret', 'https://cohere.com/blog/',
                      'https://cohere.com/blog/../private', 'https://cohere.com/blog/%2fprivate',
                      'https://cohere.com/blog/example/other', 'https://cohere.com/blog/example\n',
                      'https://mistral.ai/private/example', 'https://127.0.0.1/news/example', None):
            with self.subTest(value=value):
                self.assertEqual(signals.article_url(value), '')

    def test_lead_classifies_indirect_acquisition_and_business_combination(self):
        cases = [('We entered an agreement to acquire Example AI.', 'acquisition'),
                 ('The companies announced a business combination.', 'acquisition'),
                 ('We combine our businesses under one company.', 'acquisition'),
                 ('We secured financing for expansion.', 'funding'),
                 ('Our quarterly financial results are now available.', 'earnings'),
                 ('The company invests $200M in the venture.', 'investment'),
                 ('We released a new model for data acquisition.', ''),
                 ('A new model accelerates industry workflows.', '')]
        for text, label in cases:
            with self.subTest(text=text):
                self.assertEqual(articles.classify(page(text)), label)

    def test_nav_scripts_footers_related_cards_and_outside_articles_cannot_label_technical_post(self):
        payload = page('A technical model announcement. '
                       '<script>"Funding"</script><aside>Financial results</aside>'
                       '<nav>Acquisition</nav><footer>Fundraising</footer>'
                       '<section class="related-posts">A business combination</section>'
                       '<div role="complementary">Investment funding</div>'
                       '<style>.earnings{}</style><template>Funding</template>',
                       before='<nav>We acquire a company</nav>',
                       after='<article>Funding and earnings</article><footer>Acquisition</footer>')
        self.assertEqual(articles.classify(payload), '')

    def test_only_bounded_lead_text_is_used_not_company_bio_at_the_end(self):
        self.assertEqual(articles.classify(page('Technical research. ' * 500 + ' Funding round.')), '')
        parser = articles.ArticleText()
        parser.feed(page('X' * 10000).decode())
        self.assertLessEqual(sum(map(len, parser.parts)), articles.MAX_TEXT_CHARS)

    def test_page_without_article_oversize_bad_utf8_and_excess_nesting_fail_closed(self):
        for payload in (b'<main>Funding</main>', b'<article></article>', b'\xff',
                        b'X' * (articles.MAX_HTML_BYTES + 1),
                        b'<article>' + b'<div>' * 130 + b'Funding'):
            with self.subTest(size=len(payload)), self.assertRaises(ValueError):
                articles.classify(payload)

    def test_chunk_parsing_checks_cancellation_and_preserves_entities(self):
        check = mock.Mock()
        self.assertEqual(articles.classify(page('A &amp; B enter a business combination.'), check), 'acquisition')
        check.assert_called()
        with self.assertRaises(source_transport.SourceCancelled):
            articles.classify(page('Funding'), mock.Mock(side_effect=source_transport.SourceCancelled()))

    def test_hints_are_bound_to_current_title_url_version_and_known_labels(self):
        item = post()
        articles.enrich(MISTRAL, [item], fetch=lambda *_: ACQUISITION, now=NOW)
        self.assertEqual(signals.article_match(item), 'acquisition')
        for changed in ({'title': 'Changed'}, {'url': 'https://mistral.ai/news/other'},
                        {'url': 'https://evil.invalid/news/fixture-0'}, {'_finance_article': 'X' * 4097},
                        {'_finance_article': '[]'}, {'_finance_article': '{'}):
            self.assertEqual(signals.article_match({**item, **changed}), '')
        original = json.loads(item['_finance_article'])
        for changed in ({'version': 'obsolete'}, {'label': 'anything'}, {'label': []}, {'extra': 'field'}):
            self.assertEqual(signals.article_match({**item, '_finance_article': json.dumps({**original, **changed})}), '')


class BoundedCacheTests(unittest.TestCase):
    def test_expired_positive_hint_survives_failed_rechecks_and_keeps_six_hour_backoff(self):
        raw = articles.enrich(MISTRAL, [post()], fetch=lambda *_: ACQUISITION, now=NOW)
        at = NOW + articles.CACHE_SECONDS
        fetch = mock.Mock(side_effect=TimeoutError('OWN_PRIVATE_ERROR'))
        for step in (0, articles.FAILURE_SECONDS - 1, articles.FAILURE_SECONDS):
            item = post()
            raw = articles.enrich(MISTRAL, [item], raw, fetch=fetch, now=at + step)
            self.assertEqual(signals.article_match(item), 'acquisition', 'failed recheck erased a prior article hint')
        self.assertEqual(fetch.call_count, 2)
        entry = json.loads(raw)['entries'][0]
        self.assertFalse(entry['ok'])
        self.assertEqual(entry['label'], 'acquisition')
        self.assertNotIn('OWN_PRIVATE_ERROR', raw)

    def test_expired_positive_hint_survives_request_and_time_budget_without_new_requests(self):
        original = post()
        raw = articles.enrich(MISTRAL, [original], fetch=lambda *_: ACQUISITION, now=NOW)
        for kind in ('requests', 'time'):
            with self.subTest(kind=kind):
                items = [post(1), post(2), post()]
                fetch = mock.Mock(return_value=page('Only a technical update.'))
                options = {} if kind == 'requests' else {'clock': mock.Mock(side_effect=(0, 5, 5, 5))}
                articles.enrich(MISTRAL, items, raw, fetch=fetch, now=NOW + articles.CACHE_SECONDS, **options)
                self.assertEqual(signals.article_match(items[-1]), 'acquisition', 'budget expiry erased a prior hint')
                self.assertEqual(fetch.call_count, 2 if kind == 'requests' else 0)

    def test_failed_refresh_cannot_transfer_positive_hints_to_changed_title_or_url(self):
        raw = articles.enrich(MISTRAL, [post()], fetch=lambda *_: ACQUISITION, now=NOW)
        for changed in (post(title='Changed title'), post(url='https://mistral.ai/news/another-page')):
            with self.subTest(title=changed['title'], url=changed['url']):
                articles.enrich(MISTRAL, [changed], raw, fetch=mock.Mock(side_effect=TimeoutError()),
                                now=NOW + articles.CACHE_SECONDS)
                self.assertEqual(signals.article_match(changed), '')

    def test_cohere_uses_its_own_official_blog_and_no_mistral_or_external_destinations(self):
        items = [post(url='https://cohere.com/blog/fixture-agreement'), post(1),
                 post(2, url='https://example.invalid/a')]
        fetch = mock.Mock(return_value=page('The companies announce a business combination.'))
        articles.enrich(COHERE, items, fetch=fetch, now=NOW)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], items[0]['url'])
        self.assertEqual([signals.article_match(item) for item in items], ['acquisition', '', ''])

    def test_request_cap_ignores_explicit_headlines_external_urls_and_other_publisher(self):
        items = [post(0, title='Company announces funding'), post(1, url='https://example.invalid/a'),
                 post(2, url='https://cohere.com/blog/a'), *[post(n) for n in range(3, 12)]]
        before = copy.deepcopy(items)
        fetch = mock.Mock(return_value=ACQUISITION)
        raw = articles.enrich(MISTRAL, items, fetch=fetch, now=NOW)
        self.assertEqual(fetch.call_count, articles.MAX_REQUESTS)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [items[3]['url'], items[4]['url']])
        self.assertTrue(all(0 < call.args[1] <= articles.REQUEST_SECONDS for call in fetch.call_args_list))
        self.assertEqual([signals.article_match(item) for item in items].count('acquisition'), 2)
        self.assertEqual([{key: value for key, value in item.items() if key != '_finance_article'} for item in items], before)
        self.assertNotIn('OWN_ORIGINAL', raw)
        self.assertNotIn('definitive', raw)

    def test_positive_and_negative_cache_survive_serialization_and_advance_to_next_candidates(self):
        items = [post(n) for n in range(4)]
        fetch = mock.Mock(side_effect=(ACQUISITION, page('A purely technical update.')))
        raw = articles.enrich(MISTRAL, items, fetch=fetch, now=NOW)
        self.assertEqual(fetch.call_count, 2)
        next_items = [post(n) for n in range(4)]
        next_fetch = mock.Mock(return_value=ACQUISITION)
        raw = articles.enrich(MISTRAL, next_items, raw, fetch=next_fetch, now=NOW + 3600)
        self.assertEqual([call.args[0] for call in next_fetch.call_args_list], [items[2]['url'], items[3]['url']])
        fetch = mock.Mock(side_effect=AssertionError('cached results fetched again'))
        articles.enrich(MISTRAL, [post(n) for n in range(4)], raw, fetch=fetch, now=NOW + 7200)
        fetch.assert_not_called()

    def test_failures_are_cached_for_six_hours_and_never_discard_originals(self):
        for error in (TimeoutError('PRIVATE'), ValueError('PRIVATE'), RuntimeError('PRIVATE')):
            with self.subTest(error=type(error)):
                item = post()
                original = copy.deepcopy(item)
                fetch = mock.Mock(side_effect=error)
                raw = articles.enrich(MISTRAL, [item], fetch=fetch, now=NOW)
                self.assertEqual(item, original)
                self.assertNotIn('PRIVATE', raw)
                articles.enrich(MISTRAL, [post()], raw, fetch=fetch, now=NOW + articles.FAILURE_SECONDS - 1)
                self.assertEqual(fetch.call_count, 1)
                articles.enrich(MISTRAL, [post()], raw, fetch=fetch, now=NOW + articles.FAILURE_SECONDS)
                self.assertEqual(fetch.call_count, 2)

    def test_expired_failures_cannot_starve_unchecked_posts_at_six_hour_polling_boundaries(self):
        items = [post(n) for n in range(6)]
        failed = mock.Mock(side_effect=TimeoutError('owned unavailable page'))
        raw = articles.enrich(MISTRAL, copy.deepcopy(items), fetch=failed, now=NOW)
        self.assertEqual(failed.call_count, 2)
        for cycle, expected in ((1, [2,3]), (2, [4,5])):
            fetch = mock.Mock(return_value=ACQUISITION)
            raw = articles.enrich(MISTRAL, copy.deepcopy(items), raw, fetch=fetch,
                                  now=NOW + cycle * articles.FAILURE_SECONDS)
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [items[index]['url'] for index in expected])
        fetch = mock.Mock(return_value=ACQUISITION)
        articles.enrich(MISTRAL, copy.deepcopy(items), raw, fetch=fetch, now=NOW + 3 * articles.FAILURE_SECONDS)
        # Rotation follows stable addresses, not card positions. Both expired
        # failures must retry exactly once; their internal order is immaterial.
        self.assertCountEqual([call.args[0] for call in fetch.call_args_list], [items[0]['url'], items[1]['url']])

    def test_duplicate_candidate_addresses_consume_one_request_and_cached_hits_still_apply_after_cap(self):
        cached = post(4)
        raw = articles.enrich(MISTRAL, [cached], fetch=lambda *_: ACQUISITION, now=NOW)
        items = [post(0), post(0), post(1), post(2), post(4)]
        fetch = mock.Mock(return_value=ACQUISITION)
        articles.enrich(MISTRAL, items, raw, fetch=fetch, now=NOW + 1)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual([signals.article_match(item) for item in items],
                         ['acquisition', 'acquisition', 'acquisition', '', 'acquisition'])

    def test_expired_results_and_changed_titles_are_rechecked_and_headlines_keep_priority(self):
        item = post()
        raw = articles.enrich(MISTRAL, [item], fetch=lambda *_: ACQUISITION, now=NOW)
        fetch = mock.Mock(return_value=page('No financial context here.'))
        same = post()
        articles.enrich(MISTRAL, [same], raw, fetch=fetch, now=NOW + articles.CACHE_SECONDS)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(signals.article_match(same), '')
        changed = post(title='A changed indirect title')
        articles.enrich(MISTRAL, [changed], raw, fetch=fetch, now=NOW + 1)
        self.assertEqual(fetch.call_count, 2)
        item['title'] = 'New funding announcement'
        self.assertEqual(signals.item_match(item), 'funding')

    def test_total_budget_stops_more_fetches_even_if_a_single_fetch_overruns(self):
        clock = [0.0]
        def fetch(*_):
            clock[0] = articles.REFRESH_SECONDS + .01
            return ACQUISITION
        read = mock.Mock(side_effect=fetch)
        items = [post(n) for n in range(10)]
        raw = articles.enrich(MISTRAL, items, fetch=read, now=NOW, clock=lambda: clock[0])
        self.assertEqual(read.call_count, 1)
        self.assertTrue(all(not signals.article_match(item) for item in items))
        self.assertFalse(json.loads(raw)['entries'][0]['ok'])

    def test_cache_is_bounded_by_count_and_encoded_bytes_and_corrupt_state_is_ignored(self):
        entries = {}
        for index in range(200):
            item = post(index, url='https://mistral.ai/news/' + 'x' * 1800 + str(index))
            url, title = item['url'], signals.article_identity(item)
            entries[url, title] = {'url': url, 'title': title, 'label': 'acquisition', 'checked': NOW, 'ok': True}
        raw = articles._dump(entries)
        self.assertLessEqual(len(raw.encode()), articles.MAX_CACHE_BYTES)
        self.assertLessEqual(len(json.loads(raw)['entries']), articles.MAX_CACHE_ENTRIES)
        self.assertTrue(articles._load(raw, NOW))
        for broken in ('{', '[]', 'X' * (articles.MAX_CACHE_BYTES + 1),
                       json.dumps({'version': 'obsolete', 'entries': []}),
                       json.dumps({'version': signals.ARTICLE_VERSION, 'entries': [None] * 65})):
            self.assertEqual(articles._load(broken, NOW), {})
        for bad in ({'checked': float('nan')}, {'checked': NOW + 60}, {'checked': True},
                    {'url': 'https://127.0.0.1/private'}, {'label': []}, {'ok': 1}):
            entry = {**next(iter(entries.values())), **bad}
            self.assertEqual(articles._load(json.dumps({'version': signals.ARTICLE_VERSION, 'entries': [entry]}), NOW), {})

    def test_disabled_sources_never_fetch_or_consume_the_article_cache(self):
        fetch = mock.Mock(side_effect=AssertionError('outside approved policy'))
        for source in ({**MISTRAL, 'financial_articles': 'False'}, {'type': 'gmail'},
                       {'type': 'rss', 'url': 'https://example.invalid/feed'}):
            self.assertEqual(articles.enrich(source, [post()], fetch=fetch), '')
        fetch.assert_not_called()

    def test_cancellation_is_not_swallowed_or_recorded_as_a_negative_result(self):
        with self.assertRaises(source_transport.SourceCancelled):
            articles.enrich(MISTRAL, [post()], fetch=mock.Mock(side_effect=source_transport.SourceCancelled()))

    def test_background_work_does_not_wait_on_the_calling_thread_and_closes_cleanly(self):
        started, release = threading.Event(), threading.Event()
        def fetch(*_):
            started.set()
            if not release.wait(2):
                raise TimeoutError('owned fixture deadline')
            return ACQUISITION
        worker = dashboard.BackgroundWorker(daemon=False)
        try:
            self.assertTrue(worker.submit(('source', 'fixture'), lambda: articles.enrich(MISTRAL, [post()], fetch=fetch)))
            self.assertTrue(started.wait(1))
            self.assertEqual(worker.poll(), [])
            self.assertTrue(worker.pending)
        finally:
            release.set()
            worker.close()
            for thread in worker.threads:
                thread.join(2)
                self.assertFalse(thread.is_alive())


class TransportBudgetTests(unittest.TestCase):
    def test_article_transport_rechecks_route_policy_before_starting_a_child(self):
        with mock.patch.object(source_transport, 'SourceTransport') as constructor:
            with self.assertRaises(ValueError):
                articles.fetch_article('https://127.0.0.1/private', .25)
            constructor.assert_not_called()

    def test_uses_the_existing_owned_transport_shorter_timeout_and_no_source_credentials(self):
        with closing(source_transport.SourceTransport()) as owner, owner.activate(), \
             mock.patch.object(owner.processes, 'run', return_value=result(metadata={}, body=ACQUISITION)) as run:
            self.assertEqual(articles.fetch_article(post()['url'], .25), ACQUISITION)
            options = run.call_args.kwargs
            self.assertEqual(options['timeout'], .25)
            request = json.loads(options['input'])
            self.assertEqual(request['headers'], {'Accept': 'text/html'})
            self.assertIsNone(request['data'])
            self.assertFalse(request['allow_redirects'])
            self.assertEqual(request['max_bytes'], articles.MAX_HTML_BYTES)

    def test_invalid_or_larger_request_timeouts_fail_before_spawn(self):
        with closing(source_transport.SourceTransport(timeout=2)) as owner, \
             mock.patch.object(owner.processes, 'run') as run:
            for timeout in (0, -1, 3, True, float('nan'), float('inf'), '1'):
                with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                    owner.fetch(post()['url'], timeout=timeout)
            run.assert_not_called()

    def test_real_owned_sleeping_helper_is_terminated_by_short_request_deadline(self):
        command = [sys.executable, '-c', 'import time; time.sleep(30)']
        with closing(source_transport.SourceTransport()) as owner, \
             mock.patch.object(source_transport, 'helper_command', return_value=command):
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                owner.fetch(post()['url'], timeout=.15)
            self.assertLess(time.monotonic() - start, 2)


class RefreshAndQueueTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='signal-dash-finance-articles-')
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'owned.sqlite3'
        self.connection = dashboard.open_cache(self.path)
        self.addCleanup(self.connection.close)
        self.addCleanup(dashboard.clear_content_caches)
        self.source = dict(MISTRAL)

    def state(self):
        dashboard.load_source_state(self.connection, self.source)
        return {field: self.source.get('_' + field, '') for field in dashboard.HTTP_STATE_FIELDS}

    def refresh(self, rows, fetch, *, force=False):
        with mock.patch.object(dashboard, 'source_items', side_effect=lambda *_: copy.deepcopy(rows)), \
             mock.patch.object(articles, 'fetch_article', side_effect=fetch):
            return dashboard.refresh_source(self.source, self.state(), force)

    def test_checked_hints_persist_across_restart_without_replacing_original_bodies_or_flags(self):
        rows = [post()]
        first = self.refresh(rows, lambda *_: ACQUISITION)
        self.assertTrue(dashboard.commit_source_refresh(self.connection, self.source, first))
        item = dashboard.cached_items(self.connection, self.source['id'])[0]
        self.assertEqual(item_body(item), rows[0]['body'])
        for flag in ('read', 'saved', 'hidden'):
            dashboard.set_item_flag(self.connection, self.source['id'], item, flag, True)
        before = self.connection.execute('SELECT data,read,saved,hidden FROM items').fetchall()
        with closing(dashboard.open_cache(self.path)) as restarted:
            dashboard.load_source_state(restarted, self.source)
        update = self.refresh(rows, mock.Mock(side_effect=AssertionError('cached article reloaded')))
        self.assertIsNone(update.items)
        self.assertFalse(dashboard.commit_source_refresh(self.connection, self.source, update))
        self.assertEqual(self.connection.execute('SELECT data,read,saved,hidden FROM items').fetchall(), before)
        forced = self.refresh(rows, mock.Mock(side_effect=AssertionError('manual refresh bypassed cache')), force=True)
        self.assertIsNotNone(forced.items)
        dashboard.commit_source_refresh(self.connection, self.source, forced)
        self.assertEqual(self.connection.execute('SELECT data,read,saved,hidden FROM items').fetchall(), before)

    def test_unchanged_snapshot_still_commits_new_negative_cache_without_rewriting_posts(self):
        rows = [post()]
        first = self.refresh(rows, lambda *_: page('Only technical content.'))
        dashboard.commit_source_refresh(self.connection, self.source, first)
        before = self.connection.execute('SELECT * FROM items').fetchall()
        with self.connection:
            self.connection.execute("UPDATE source_state SET finance_articles='' WHERE source_id=?", (self.source['id'],))
        second = self.refresh(rows, lambda *_: page('Only technical content.'))
        self.assertIsNone(second.items)
        self.assertTrue(second.finance_articles)
        self.assertFalse(dashboard.commit_source_refresh(self.connection, self.source, second))
        self.assertEqual(self.connection.execute('SELECT * FROM items').fetchall(), before)
        self.assertTrue(self.connection.execute('SELECT finance_articles FROM source_state').fetchone()[0])

    def test_failed_article_does_not_fail_feed_or_persist_html_error_details(self):
        rows = [post()]
        update = self.refresh(rows, mock.Mock(side_effect=TimeoutError('PRIVATE_ERROR')))
        self.assertEqual(update.items, rows)
        dashboard.commit_source_refresh(self.connection, self.source, update)
        self.assertEqual(self.connection.execute('SELECT error,failures FROM source_state').fetchone(), ('', 0))
        self.assertNotIn('PRIVATE_ERROR', update.finance_articles)

    def test_source_failure_does_not_replace_previous_article_cache(self):
        first = self.refresh([post()], lambda *_: ACQUISITION)
        dashboard.commit_source_refresh(self.connection, self.source, first)
        before = self.connection.execute('SELECT finance_articles FROM source_state').fetchone()[0]
        with mock.patch.object(dashboard, 'source_items', side_effect=ValueError('broken feed')):
            with self.assertRaises(ValueError):
                dashboard.refresh_source(self.source, self.state())
        dashboard.record_source_error(self.connection, self.source['id'], 'Feed unavailable')
        self.assertEqual(self.connection.execute('SELECT finance_articles FROM source_state').fetchone()[0], before)

    def test_expired_hint_failure_keeps_unread_finance_queue_across_restart_until_successful_negative_recheck(self):
        rows = [post()]
        with mock.patch.object(articles.time, 'time', return_value=NOW):
            first = self.refresh(rows, lambda *_: ACQUISITION)
            dashboard.commit_source_refresh(self.connection, self.source, first)
        selected = dashboard.cached_items(self.connection, self.source['id'])[0]
        dashboard.set_item_flag(self.connection, self.source['id'], selected, 'saved', True)
        before = self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items').fetchall()
        at = NOW + articles.CACHE_SECONDS
        with mock.patch.object(articles.time, 'time', return_value=at):
            failed = self.refresh(rows, mock.Mock(side_effect=TimeoutError('OWN_PRIVATE_ERROR')))
            self.assertIsNone(failed.items, 'failed enrichment changed the original committed feed snapshot')
            self.assertFalse(dashboard.commit_source_refresh(self.connection, self.source, failed))
        self.assertEqual(self.connection.execute('SELECT item_id,data,read,saved,hidden FROM items').fetchall(), before)
        self.assertNotIn('OWN_PRIVATE_ERROR', failed.finance_articles)

        with closing(dashboard.open_cache(self.path)) as restarted, \
             closing(BodyStore(restarted)) as bodies, \
             closing(dashboard.make_queue_store(restarted, [self.source], bodies)) as store:
            store.tick(at)
            self.assertEqual(store.counts()[1]['finance-updates'], (1, 1))
            self.assertEqual(len(store.rows(view='finance-updates')), 1)
            self.assertEqual(bodies.cache_stats()['misses'], 0)
            physical = [{**self.source, '_items': dashboard.cached_items(restarted, self.source['id'])}]
            self.assertEqual(len(dashboard.view_items('finance-updates', physical, now=at)), 1)

        with mock.patch.object(articles.time, 'time', return_value=at + articles.FAILURE_SECONDS):
            corrected = self.refresh(rows, lambda *_: page('Only a technical update; no relevant event.'))
            self.assertIsNotNone(corrected.items)
            dashboard.commit_source_refresh(self.connection, self.source, corrected)
        self.assertEqual(self.connection.execute('SELECT item_id,read,saved,hidden FROM items').fetchall(),
                         [(row[0], *row[2:]) for row in before])
        self.assertEqual(dashboard.cached_items(self.connection, self.source['id'])[0]['body'], rows[0]['body'])
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection, [self.source], bodies)) as store:
            store.tick(at + articles.FAILURE_SECONDS)
            self.assertEqual(store.counts()[1]['finance-updates'], (0, 0))
            self.assertEqual(len(store.rows(view='finance-updates')), 0)

    def test_native_list_badges_and_reader_agree_without_loading_bodies_for_membership(self):
        rows = [post(), post(1, title='New technical model')]
        update = self.refresh(rows, lambda url, _: ACQUISITION if url.endswith('0') else page('Technical only.'))
        dashboard.commit_source_refresh(self.connection, self.source, update)
        sources = [{**self.source, '_items': dashboard.cached_items(self.connection, self.source['id'])}]
        oracle = dashboard.view_items('finance-updates', sources, now=NOW)
        self.assertEqual(len(oracle), 1)
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection, sources, bodies)) as store:
            store.tick(NOW)
            def authorize(action, table, column, *_):
                return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                        and column in {'data', 'summary'} else sqlite3.SQLITE_OK)
            self.connection.set_authorizer(authorize)
            try:
                self.assertEqual(store.counts()[1]['finance-updates'], (1, 1))
                self.assertEqual(len(store.rows(view='finance-updates')), 1)
            finally:
                self.connection.set_authorizer(None)
            item = store.rows(view='finance-updates')[0]
            self.assertEqual(item['title'], oracle[0]['title'])
            self.assertEqual(item['_finance_match'], 'acquisition')
            self.assertEqual(bodies.cache_stats()['misses'], 0)
            for width in (96, 180):
                text = '\n'.join(line for line, _ in dashboard.preview_lines(item, width))
                self.assertIn('Article match: acquisition', text)
                self.assertNotIn('Headline match:', text)
                self.assertIn('OWN_ORIGINAL_BODY_0_END', text)
            self.assertFalse(any(row.get('_finance_match') for row in store.rows(view='ai-updates')))

    def test_incremental_badges_notice_article_only_change_and_read_save_hide_keep_their_rules(self):
        rows = [post()]
        dashboard.cache_items(self.connection, self.source['id'], rows, 30)
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection, [self.source], bodies)) as store:
            store.tick(NOW)
            self.assertEqual(store.counts()[1]['finance-updates'], (0, 0))
            articles.enrich(self.source, rows, fetch=lambda *_: ACQUISITION, now=NOW)
            prepared = dashboard.prepare_cache_items(self.source['id'], rows)
            before = store.source_snapshot(self.source['id'], prepared)
            dashboard.cache_items(self.connection, self.source['id'], prepared, 30)
            store.source_changed(before)
            self.assertEqual(store.counts()[1]['finance-updates'], (1, 1))
            self.assertEqual(store.counts(), store._count_values())
            item = store.rows(view='finance-updates')[0]
            for flag, value, count in (('saved', True, 1), ('read', True, 0), ('read', False, 1), ('hidden', True, 0)):
                before = store.flag_snapshot(item)
                dashboard.set_item_flag(self.connection, self.source['id'], item, flag, value)
                store.flags_changed(before, flag=flag)
                self.assertEqual(store.counts()[1]['finance-updates'][0], count)
                self.assertEqual(store.counts(), store._count_values())

    def test_obsolete_article_versions_drop_out_of_native_and_list_membership_together(self):
        rows = [post()]
        articles.enrich(self.source, rows, fetch=lambda *_: ACQUISITION, now=NOW)
        dashboard.cache_items(self.connection, self.source['id'], rows, 30)
        sources = [{**self.source, '_items': dashboard.cached_items(self.connection, self.source['id'])}]
        with closing(BodyStore(self.connection)) as bodies, \
             closing(dashboard.make_queue_store(self.connection, sources, bodies)) as store:
            store.tick(NOW)
            self.assertEqual(store.counts()[1]['finance-updates'], (1, 1))
            with mock.patch.object(signals, 'ARTICLE_VERSION', 'future'):
                store.invalidate()
                self.assertEqual(dashboard.view_items('finance-updates', sources, now=NOW), [])
                self.assertEqual(store.counts()[1]['finance-updates'], (0, 0))

    def test_article_and_headline_labels_render_in_real_draw_cells_at_both_supported_widths(self):
        rows = [post(), post(1, title='Company announces funding')]
        articles.enrich(self.source, rows, fetch=lambda *_: ACQUISITION, now=NOW)
        for item in rows:
            item['_finance_match'] = signals.item_match(item)
        for width in (96, 180):
            for selected, expected, excluded in ((0, 'Article match: acquisition', 'Headline match:'),
                                                (1, 'Headline match: funding', 'Article match:')):
                grid = GridWindow(width, 30)
                with mock.patch.multiple(curses, ACS_HLINE=0, ACS_VLINE=0, create=True):
                    dashboard.draw(grid, [self.source], 0, rows, selected, 0, 'Owned fixture',
                                   'preview', 'post', [])
                reader = '\n'.join(grid.line(row)[dashboard.pane_layout(width)[1] + 2:] for row in range(2, 27))
                self.assertIn(expected, reader)
                self.assertNotIn(excluded, reader)
                self.assertIn(f'OWN_ORIGINAL_BODY_{selected}_END', reader)
                self.assertNotIn(f'OWN_ORIGINAL_BODY_{1-selected}_END', reader)

    def test_existing_v4_cache_migration_adds_empty_projection_without_reading_originals(self):
        dashboard.cache_items(self.connection, self.source['id'], [post()], 30)
        before = self.connection.execute('SELECT data,summary,read,saved,hidden,updated_at FROM items').fetchall()
        with self.connection:
            self.connection.execute('DROP INDEX items_queue_story')
            self.connection.execute('DROP INDEX items_unread_order')
            self.connection.execute('ALTER TABLE items DROP COLUMN queue_finance')
            self.connection.execute('ALTER TABLE source_state DROP COLUMN finance_articles')
        def authorize(action, table, column, *_):
            return (sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_READ and table == 'items'
                    and column in {'data', 'summary'} else sqlite3.SQLITE_OK)
        self.connection.set_authorizer(authorize)
        try:
            with self.connection:
                dashboard._initialize_cache(self.connection)
        finally:
            self.connection.set_authorizer(None)
        self.assertEqual(self.connection.execute('SELECT data,summary,read,saved,hidden,updated_at FROM items').fetchall(), before)
        self.assertEqual(self.connection.execute('SELECT queue_finance FROM items').fetchone()[0], '')

    def test_refreshed_results_and_cache_round_trip_through_immutable_writer_command(self):
        update = self.refresh([post()], lambda *_: ACQUISITION)
        prepared = update._replace(items=dashboard.prepare_source_items(self.source['id'], update.items))
        packet = cache_jobs.Refresh.freeze(self.source['id'], prepared)
        thawed = dashboard.SourceRefresh(packet.items, packet.request_key, packet.etag, packet.last_modified,
                                        packet.attempt_key, packet.feed_digest, packet.finance_articles)
        self.assertEqual(prepared, thawed)
        dashboard.commit_source_refresh(self.connection, self.source, thawed)
        self.assertEqual(self.state()['finance_articles'], packet.finance_articles)

    def test_per_source_opt_out_rejects_non_boolean_config_and_changes_fetch_identity(self):
        self.assertNotEqual(dashboard.source_request_key(self.source),
                            dashboard.source_request_key({**self.source, 'financial_articles': 'False'}))
        config = Path(self.directory.name) / 'owned.toml'
        config.write_text('[[sources]]\nid="fixture"\ntype="rss"\nurl="https://mistral.ai/rss.xml"\nfinancial_articles="yes"\n')
        with self.assertRaisesRegex(ValueError, 'financial_articles must be a TOML boolean'):
            dashboard.load_sources(config)
