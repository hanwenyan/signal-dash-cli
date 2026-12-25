"""MiniMax SSR research cards: complete own metadata, no JS/media/network."""
import contextlib
import html
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import urllib.error

import dashboard
import feed_sources
import lab_sources
from test_dashboard import GridWindow, TerminalHarness
from test_http_cache import headers, requests, response


PROVIDER = 'minimax-research'
URL = 'https://www.minimax.io/blog'
SOURCE = {'id': PROVIDER, 'title': 'MiniMax · Research', 'type': 'index', 'provider': PROVIDER,
          'url': URL, 'refresh_minutes': '15'}


def card(identity='fixture-a', *, title='Fixture A', date='2026-10-11', summary='RESEARCH_A_OWN_COMPLETE_END',
         tags=('AI', 'Model Release'), href=None, **options):
    pieces = ['<a href="'+html.escape(href if href is not None else '/blog/'+identity, quote=True)+'"><section>']
    pieces += ['<section>'+''.join('<span>'+html.escape(tag)+'</span>' for tag in tags)+
               ('<span>'+html.escape(date)+'</span>' if date is not None else '')+'</section>']
    if title is not None:
        pieces.append('<h3>'+html.escape(title)+'</h3>')
    if summary is not None:
        pieces.append('<article><div>'+html.escape(summary)+'</div></article>')
    pieces.append('<div><span>Read More</span></div></section></a>')
    return ''.join(pieces)


def page(*cards, title='MiniMax Research', noise=True):
    ignored = ('<header>'+card('nav', title='NAVIGATION_FOREIGN_TITLE', summary='NAVIGATION_FOREIGN_BODY')+'</header>'
               '<script>const fake = "SCRIPT_FOREIGN_BODY";</script><style>STYLE_FOREIGN_BODY</style>') if noise else ''
    return ('<html><head><title>Research</title></head><body>'+ignored+'<h1>'+html.escape(title)+'</h1>'+
            ''.join(cards)+'<footer><a href="/blog/footer">FOOTER_FOREIGN_BODY</a></footer></body></html>').encode()


def parse(payload):
    return feed_sources.parse_index(PROVIDER, payload)


class MiniMaxResearchTests(unittest.TestCase):
    def test_distinct_cards_keep_own_titles_dates_excerpts_and_categories(self):
        rows = parse(page(card(), card('fixture-b', title='Fixture B', date='2026-10-10',
                                       summary='RESEARCH_B_OWN_COMPLETE_END', tags=('Agent',))))
        self.assertEqual([(row['title'], row['published']) for row in rows],
                         [('Fixture A', '2026-10-11'), ('Fixture B', '2026-10-10')])
        self.assertIn('RESEARCH_A_OWN_COMPLETE_END', rows[0]['body'])
        self.assertNotIn('RESEARCH_B_', rows[0]['body'])
        self.assertIn('RESEARCH_B_OWN_COMPLETE_END', rows[1]['body'])
        self.assertEqual(json.loads(rows[0]['categories']), ['AI', 'Model Release'])
        self.assertEqual(json.loads(rows[1]['categories']), ['Agent'])
        self.assertNotIn('FOREIGN_', repr(rows))
        self.assertNotIn('Read More', repr(rows))

    def test_plaintext_markup_and_controls_cannot_create_media_or_terminal_sequences(self):
        rows = parse(page(card(title='Title\x1bCONTROL', summary='OWN <img src="https://fixture.invalid/tracker"> & <b>literal</b>')))
        item = rows[0]
        self.assertNotIn('\x1b', repr(item))
        self.assertIn('&lt;img', item['body'])
        dashboard.enrich_media(item)
        self.assertEqual(dashboard.item_images(item), [])
        self.assertFalse(item.get('video'))

    def test_canonical_permalink_identity_survives_title_excerpt_changes_not_url_moves(self):
        original = parse(page(card()))[0]
        changed = parse(page(card(title='Corrected heading', summary='CORRECTED_OWN_END',
                                  href='/blog/fixture-a?utm_source=test#read')))[0]
        moved = parse(page(card('new-permalink')))[0]
        self.assertEqual(original['_announcement_id'], changed['_announcement_id'])
        self.assertEqual(dashboard.item_id(PROVIDER, original), dashboard.item_id(PROVIDER, changed))
        self.assertNotEqual(original['_announcement_id'], moved['_announcement_id'])
        self.assertEqual(changed['url'], URL+'/fixture-a')

    def test_all_known_url_restrictions_reject_a_bad_tail_instead_of_partial_success(self):
        for link in ('http://www.minimax.io/blog/a', '//evil.invalid/blog/a', '/news/a', '/zh/blog/a',
                     'javascript:alert(1)', 'https://user@www.minimax.io/blog/a',
                     'https://www.minimax.io:443/blog/a', '/blog/../a', '/blog/%2e%2e', '/blog/a b'):
            with self.subTest(link=link), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse(page(card(), card('bad', href=link)))

    def test_invalid_dates_duplicate_dates_and_missing_fields_reject_the_complete_snapshot(self):
        for options in ({'date':None}, {'date':'2026-02-30'}, {'date':'Oct 11, 2026'},
                        {'title':None}, {'title':''}, {'summary':None}, {'tags':('2026-10-10',)}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse(page(card(), card('bad', **options)))

    def test_duplicate_complete_cards_deduplicate_but_conflicting_fields_fail(self):
        self.assertEqual(len(parse(page(card(), card()))), 1)
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            parse(page(card(), card(summary='CONFLICTING_BODY')))

    def test_empty_excerpt_is_labeled_and_no_date_is_inferred_from_global_schema(self):
        item = parse(page(card(summary='')))[0]
        self.assertIn('no article text', item['body'])
        payload = page(card(date=None)).replace(b'</head>', b'<script type="application/ld+json">'
                                              b'{"dateModified":"2026-10-11"}</script></head>')
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parse(payload)

    def test_css_and_unknown_model_names_are_not_part_of_the_parser_contract(self):
        payload = page(card('future-model', title='Future arbitrary model', tags=('New modality',)), noise=False)
        payload = payload.replace(b'<section>', b'<section class="completely-changed-css">')
        payload = payload.replace(b'<h3>', b'<h3 class="new-design"><strong>').replace(b'</h3>', b'</strong></h3>')
        self.assertEqual(parse(payload)[0]['title'], 'Future arbitrary model')

    def test_hidden_script_navigation_and_image_dates_cannot_become_records(self):
        payload = page(card()).replace(b'<h3>Fixture A', b'<img src="/2099-12-31-cover.png"><h3>Fixture A')
        item = parse(payload)[0]
        self.assertEqual(item['published'], '2026-10-11')
        self.assertNotIn('2099', repr(item))

    def test_changed_index_login_invalid_utf8_and_truncated_html_fail_visibly(self):
        for payload in (page(), page(card(), title='Login'), b'\xff', page(card())[:-7],
                        page(card()).replace(b'</article>', b''),
                        page(card(),noise=False).replace(b'</a>', b'<a href="/blog/nested"></a></a>', 1)):
            with self.subTest(length=len(payload)), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse(payload)

    def test_field_category_nesting_response_and_collection_limits_fail_before_partial_commit(self):
        bad = (card(title='x'*2001), card(summary='x'*4001), card(tags=tuple('Tag '+str(i) for i in range(33))),
               card(tags=('x'*257,)))
        for invalid in bad:
            with self.subTest(length=len(invalid)), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse(page(card(), invalid))
        with self.assertRaisesRegex(ValueError, 'nesting'):
            parse(b'<div>'*129)
        with self.assertRaisesRegex(ValueError, 'record count'):
            parse(page(*(card(f'fixture-{index}') for index in range(201))))
        with mock.patch.object(feed_sources, 'MAX_INDEX_BYTES', 3), self.assertRaisesRegex(ValueError, '2 MiB'):
            parse(page(card()))

    def test_entire_recognized_collection_is_validated_even_beyond_display_limit(self):
        cards = [card(f'fixture-{i}', date='2026-10-11') for i in range(120)]
        self.assertEqual(len(parse(page(*cards))), 100)
        cards[-1] = card('bad-tail', date='2026-02-30')
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parse(page(*cards))


class MiniMaxResearchIntegrationTests(unittest.TestCase):
    def test_shared_provider_uses_one_existing_bounded_metadata_request(self):
        with mock.patch.object(dashboard, 'fetch_url', return_value=page(card())) as fetch:
            items = dashboard.source_items(SOURCE)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.args, (URL,))
        self.assertEqual(fetch.call_args.kwargs['max_bytes'], 2*1024*1024)
        self.assertEqual(items[0]['source'], SOURCE['title'])
        self.assertEqual(dashboard.refresh_interval(SOURCE), 900)
        sources = dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
        self.assertEqual(next(row for row in sources if row['id']==PROVIDER)['url'], URL)

    def test_http_304_reuses_committed_items_without_parsing_or_rewriting_flags(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            with requests(response(page(card()),ETag='"research"',url=URL)):
                first = dashboard.refresh_prepared_source(SOURCE)
            dashboard.commit_source_refresh(connection,SOURCE,first)
            chosen = dashboard.cached_items(connection,PROVIDER)[0]
            dashboard.set_item_flag(connection,PROVIDER,chosen,'saved',True)
            before = connection.execute('SELECT * FROM items').fetchall()
            current = dict(SOURCE)
            dashboard.load_source_state(connection,current)
            state = {field:current.get('_'+field,'') for field in dashboard.HTTP_STATE_FIELDS}
            unchanged = urllib.error.HTTPError(URL,304,'Not Modified',headers(etag='"research"'),io.BytesIO())
            with requests(unchanged) as opener, mock.patch.object(lab_sources,'parse_minimax_research',
                    side_effect=AssertionError('304 must not parse a body')):
                update = dashboard.refresh_prepared_source(SOURCE,state)
            self.assertIsNone(update.items)
            self.assertFalse(dashboard.commit_source_refresh(connection,SOURCE,update))
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(),before)
            self.assertEqual(opener.open.call_args.args[0].get_header('If-none-match'),'"research"')

    def test_flags_original_body_and_last_good_health_survive_corrections_and_bad_tail(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            initial = dashboard.SourceRefresh(parse(page(card())))
            dashboard.commit_source_refresh(connection, SOURCE, initial)
            cached = dashboard.cached_items(connection, PROVIDER)[0]
            for flag in ('read', 'saved', 'hidden'):
                dashboard.set_item_flag(connection, PROVIDER, cached, flag, True)
            corrected = dashboard.SourceRefresh(parse(page(card(title='Corrected', summary='CORRECTED_BODY_END'))))
            dashboard.commit_source_refresh(connection, SOURCE, corrected)
            self.assertEqual(connection.execute('SELECT read,saved,hidden FROM items').fetchone(), (1,1,1))
            original = connection.execute('SELECT * FROM items').fetchall()
            with mock.patch.object(dashboard, 'fetch_url', return_value=page(card(), card('bad', date=None))):
                with self.assertRaisesRegex(ValueError, 'keeping cached content'):
                    dashboard.refresh_prepared_source(SOURCE)
            self.assertEqual(connection.execute('SELECT * FROM items').fetchall(), original)
            self.assertIn('CORRECTED_BODY_END', connection.execute('SELECT data FROM items').fetchone()[0])

    def test_draw_uses_each_selected_own_excerpt_at_narrow_and_wide_sizes(self):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            dashboard.cache_items(connection, PROVIDER, parse(page(card(),card('fixture-b', title='Fixture B',
                date='2026-10-10',summary='RESEARCH_B_OWN_COMPLETE_END'))), 30)
            rows = dashboard.cached_items(connection, PROVIDER)
            for width in (96,180):
                for selected in (0,1):
                    window = GridWindow(width,40)
                    source = {**SOURCE, '_items':rows}
                    with mock.patch.object(dashboard.curses, 'ACS_HLINE', 0, create=True), \
                            mock.patch.object(dashboard.curses, 'ACS_VLINE', 0, create=True):
                        dashboard.draw(window,[source],0,rows,selected,0,'Fixture index','preview','post',[])
                    boundary = dashboard.pane_layout(width)[1]+2
                    preview = ' '.join(' '.join(window.line(y)[boundary:] for y in range(window.height)).split())
                    own, other = ('A','B') if selected==0 else ('B','A')
                    self.assertIn(f'RESEARCH_{own}_OWN_COMPLETE_END',preview)
                    self.assertNotIn(f'RESEARCH_{other}_OWN_COMPLETE_END',preview)

    def test_real_curses_read_save_and_bad_refresh_retain_cached_own_context(self):
        payload = page(card(),card('fixture-b',title='Fixture B',date='2026-10-10',summary='RESEARCH_B_OWN_COMPLETE_END'))
        bad = page(card(),card('bad',date=None))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config,cache = root/'config.toml',root/'cache.sqlite3'
            config.write_text('[[sources]]\nid="minimax-research"\ntitle="MiniMax Research"\ntype="index"\nprovider="minimax-research"\n')
            bootstrap = ('import dashboard\ndashboard.time.time=lambda:1791676800\n'
                         f'payloads=iter([{payload!r},{bad!r}])\n'
                         'dashboard.fetch_url=lambda *a,**k:next(payloads)\ndashboard.main()\n')
            with TerminalHarness('--config',str(config),'--cache',str(cache),bootstrap=bootstrap) as terminal:
                terminal.read_until(b'RESEARCH_A_OWN_COMPLETE_END')
                terminal.write(b'\tjr')
                terminal.read_until(b'RESEARCH_B_OWN_COMPLETE_END')
                terminal.read_until(b'keeping cached content')
                terminal.write(b'sq')
                self.assertEqual(terminal.wait(),0)
                self.assertNotIn(b'Traceback',terminal.output)
            with contextlib.closing(sqlite3.connect(cache)) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM items').fetchone(),(2,))
                saved = json.loads(connection.execute('SELECT data FROM items WHERE saved=1').fetchone()[0])
                self.assertIn('RESEARCH_B_OWN_COMPLETE_END',saved['body'])


if __name__ == '__main__':
    unittest.main()
