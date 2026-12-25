"""Conservative destination identity; no network or redirect assumptions."""
from contextlib import closing
import copy
import json
import unittest
from unittest import mock

import dashboard
from item_store import BodyReference, BodyStore
import story_keys


def post(url, **fields):
    return {'title': 'Own post', 'body': 'OWN_COMPLETE_BODY_END', '_kind': 'feed', 'url': url, **fields}


class StoryURLTests(unittest.TestCase):
    def tearDown(self): dashboard.clear_content_caches()

    def distinct(self, first, second):
        items = [post(first), post(second)]
        original = copy.deepcopy(items)
        self.assertNotEqual(dashboard.story_url(items[0]), dashboard.story_url(items[1]))
        self.assertEqual(len(dashboard.deduplicate_items(items)), 2)
        self.assertEqual(items, original)

    def test_generic_source_and_reference_parameters_remain_content_identity(self):
        for key in ('source', 'ref', 'ref_src', 'ref_url', 'Source'):
            with self.subTest(key=key):
                self.distinct('https://fixture.invalid/post?' + key + '=first',
                              'https://fixture.invalid/post?' + key + '=second')

    def test_unverified_scheme_www_slash_and_path_case_aliases_are_not_guessed(self):
        for first, second in (('http://fixture.invalid/post', 'https://fixture.invalid/post'),
                              ('https://www.fixture.invalid/post', 'https://fixture.invalid/post'),
                              ('https://fixture.invalid/post/', 'https://fixture.invalid/post'),
                              ('https://fixture.invalid/Post', 'https://fixture.invalid/post')):
            with self.subTest(first=first): self.distinct(first, second)

    def test_query_order_repetition_raw_encoding_and_empty_values_are_preserved(self):
        for first, second in (('a=1&b=2', 'b=2&a=1'), ('a=first&a=second', 'a=second&a=first'),
                              ('a', 'a='), ('a=one+two', 'a=one%20two'), ('a=%FF', 'a=%FE'),
                              ('a=%2F', 'a=/'), ('a=%26b%3D2', 'a=&b=2'), ('a=1&&b=2', 'a=1&b=2')):
            with self.subTest(first=first):
                self.distinct('https://fixture.invalid/post?' + first, 'https://fixture.invalid/post?' + second)

    def test_empty_query_and_fragment_delimiters_are_not_discarded(self):
        for suffix in ('?', '#', '?#'):
            with self.subTest(suffix=suffix): self.distinct('https://fixture.invalid/post' + suffix, 'https://fixture.invalid/post')

    def test_ordinary_fragment_routes_remain_distinct(self):
        self.distinct('https://fixture.invalid/#/post/one', 'https://fixture.invalid/#/post/two')
        self.distinct('https://fixture.invalid/post#summary', 'https://fixture.invalid/post#details')

    def test_only_known_tracking_components_are_removed_without_reencoding_other_data(self):
        url = 'https://fixture.invalid/post?z=%FF&utm_source=feed&a=one+two&ref=chapter&gclid=click&b=%2f'
        expected = 'https://fixture.invalid/post?z=%FF&a=one+two&ref=chapter&b=%2f'
        self.assertEqual(dashboard.story_url(post(url)), expected)
        for key in ('utm_source', 'UTM_CAMPAIGN', '%75tm_medium', 'fbclid', 'gclid', 'mc_cid', 'mc_eid'):
            with self.subTest(key=key):
                self.assertEqual(dashboard.story_url(post('https://fixture.invalid/post?' + key + '=track')),
                                 'https://fixture.invalid/post')
        self.assertEqual(dashboard.story_url(post(expected)), expected)

    def test_semicolon_ambiguity_and_nonascii_query_keys_are_preserved(self):
        for query in ('utm_source=feed;article=first', '%FF=first', '日本語=値', 'a=1;utm_source=feed', 'utm_=first', 'utm_%00=first'):
            with self.subTest(query=query):
                self.assertEqual(dashboard.story_url(post('https://fixture.invalid/post?' + query)),
                                 'https://fixture.invalid/post?' + query)
        self.assertEqual(dashboard.story_url(post('https://fixture.invalid/post?utm_source=feed&')), 'https://fixture.invalid/post?')

    def test_case_and_scheme_specific_default_ports_normalize_but_cross_ports_do_not(self):
        for url, expected in (('HTTP://FIXTURE.INVALID:80', 'http://fixture.invalid/'),
                              ('HTTPS://FIXTURE.INVALID:443/', 'https://fixture.invalid/'),
                              ('https://fixture.invalid:80/post', 'https://fixture.invalid:80/post'),
                              ('http://fixture.invalid:443/post', 'http://fixture.invalid:443/post'),
                              ('https://fixture.invalid:0/post', 'https://fixture.invalid:0/post')):
            with self.subTest(url=url): self.assertEqual(dashboard.story_url(post(url)), expected)
        self.distinct('https://fixture.invalid:80/post', 'https://fixture.invalid/post')

    def test_ipv6_brackets_and_ports_keep_valid_distinct_destinations(self):
        for url in ('http://[2001:db8::1]/', 'https://[2001:db8::1]:80/post'):
            with self.subTest(url=url): self.assertEqual(dashboard.story_url(post(url)), url)
        self.distinct('https://[2001:db8::1]:80/post', 'https://[2001:db8::1]/post')

    def test_malformed_control_and_credential_urls_are_not_grouped(self):
        for url in ('https://person:secret@fixture.invalid/post', 'https://fixture.invalid:bad/post',
                    'https://[bad/post', 'https://fixture.invalid:99999/post', ' https://fixture.invalid/post',
                    'https://fixture.invalid/po\nst', 'https://fixture.invalid/a b', 'https://fixture.invalid\\post'):
            with self.subTest(url=url):
                rows = [post(url), post(url)]
                self.assertEqual(dashboard.story_url(rows[0]), '')
                self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)

    def test_platform_links_use_the_exact_external_destination_not_generic_tracking_guesses(self):
        first = post('https://reddit.com/r/owned/comments/one/', body='<a href="https://fixture.invalid/post?source=one">Article</a>')
        second = post('https://techmeme.com/260101/p1', body='<a href="https://fixture.invalid/post?source=two">Article</a>')
        self.assertNotEqual(dashboard.story_url(first), dashboard.story_url(second))
        second['body'] = '<a href="https://fixture.invalid/post?source=one&amp;utm_source=feed">Article</a>'
        self.assertEqual(dashboard.story_url(first), dashboard.story_url(second))
        self.assertEqual(len(dashboard.deduplicate_items([first, second])), 1)

    def test_group_display_and_open_copy_actions_keep_the_leading_original_verbatim(self):
        first = post('https://fixture.invalid/post?utm_source=one&a=%2f', title='LEAD', body='LEAD_OWN_BODY')
        second = post('https://fixture.invalid/post?a=%2f&utm_source=two', title='SECOND', body='SECOND_BODY')
        group = dashboard.deduplicate_items([first, second])[0]
        self.assertEqual(group['url'], first['url'])
        self.assertEqual((group['title'], group['body']), ('LEAD', 'LEAD_OWN_BODY'))
        self.assertEqual([link['url'] for link in json.loads(group['_source_links'])], [first['url'], second['url']])
        with mock.patch.object(dashboard.webbrowser, 'open', return_value=True) as open_link, \
             mock.patch.object(dashboard.shutil, 'which', return_value='/owned/pbcopy'), \
             mock.patch.object(dashboard.subprocess, 'run') as copy_link:
            dashboard.activate_reader_action(group, 0)
            dashboard.activate_reader_action(group, 1)
        open_link.assert_called_once_with(first['url'])
        self.assertEqual(copy_link.call_args.kwargs['input'], first['url'].encode())

    def test_release_digest_and_publisher_entry_guards_still_distinguish_content(self):
        rows = [post('https://fixture.invalid/notes#release', _kind='release-note', _note_digest=digest * 64)
                for digest in ('a', 'b')]
        self.assertEqual(len(dashboard.deduplicate_items(rows)), 2)
        self.assertEqual(dashboard.story_url(rows[0]), rows[0]['url'])
        self.assertEqual(dashboard.story_url(post('https://fixture.invalid/notes', _kind='release-note')), '')
        self.assertEqual(dashboard.story_url({**rows[0], '_release_scope': 'model'}), '')
        entries = [post('https://fixture.invalid/shared', _feed_entry_key=digest * 64) for digest in ('c', 'd')]
        self.assertEqual(len(dashboard.deduplicate_items(entries)), 2)
        for row in entries:
            self.assertTrue(story_keys.group_key(row, dashboard.story_url(row)).startswith('entry:'))

    def test_lazy_story_lookup_and_nonarticle_kinds_never_load_bodies(self):
        with closing(dashboard.open_cache(':memory:')) as connection:
            row = post('https://fixture.invalid/post?source=own')
            dashboard.cache_items(connection, 'owned', [row], 30)
            with closing(BodyStore(connection)) as bodies:
                item = dashboard.cached_items(connection, 'owned', body_store=bodies)[0]
                with mock.patch.object(BodyReference, 'load', side_effect=AssertionError('body loaded')):
                    self.assertEqual(dashboard.story_url(item), row['url'])
                    for kind in ('gmail', 'filing', 'health', 'local'):
                        self.assertEqual(dashboard.story_url({**item, '_kind': kind}), '')
                self.assertEqual(bodies.cache_stats()['misses'], 0)


if __name__ == '__main__': unittest.main()
