"""Publisher pages redesigned in late 2026: new markup, unchanged identities."""
import contextlib
from datetime import datetime, timezone
from email.utils import format_datetime
import json
import time
import unittest

import dashboard
import feed_sources
import hn_recovery
import lab_sources


def parse(provider, text):
    return feed_sources.parse_index(provider, text.encode())


class ReleaseNoteLayoutTests(unittest.TestCase):
    def test_gemini_short_anchor_syntax_keeps_the_same_notes(self):
        page = ('> ## AI Agent Context\n\n# Release notes\n\nIntro.\n\n'
                '## December 18, 2026 {%s}\n\n*   **Model GA**: Released FIRST_END.\n\n'
                '## December 8, 2026 {%s}\n\n*   Second note SECOND_END.\n')
        new = parse('gemini-api', page % ('#12-18-2026', '#12-08-2026'))
        old = parse('gemini-api', page % ('% id="12-18-2026" %', '% id="12-08-2026" %'))
        self.assertEqual(new, old)
        self.assertEqual([item['id'] for item in new], ['gemini-api:12-18-2026', 'gemini-api:12-08-2026'])
        for bad in ('#12-18-2026" %', '% id="12-18-2026"', '#', '12-18-2026'):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse('gemini-api', page % (bad, '#12-08-2026'))

    ZAI = ('---\nagent:\n  method: GET\n---\n\n> ## Documentation Index\n\n# New Released\n\n> Follow along\n\n## Models\n\n'
           '**2026-08-26**\n\nGLM-FLASH\n\n* First point FIRST_END.\n\n* Second point.\n\n'
           '**2026-08-18**\n\nGLM-BIG\n\n* Other SECOND_END.\n')

    def test_zai_bold_dates_replace_update_wrappers_without_new_identities(self):
        items = parse('zai-api', self.ZAI)
        self.assertEqual([(item['id'], item['title'], item['published']) for item in items],
                         [('zai-api:2026-08-26', 'GLM-FLASH', '2026-08-26'), ('zai-api:2026-08-18', 'GLM-BIG', '2026-08-18')])
        self.assertIn('FIRST_END', items[0]['body'])
        self.assertNotIn('SECOND_END', items[0]['body'])
        wrapped = parse('zai-api', '# New Released\n\n## Models\n\n<Update label="2026-08-26" description="GLM-FLASH">\n* x\n</Update>\n')
        self.assertEqual(wrapped[0]['id'], items[0]['id'])

    def test_zai_two_models_on_one_day_and_a_following_section(self):
        items = parse('zai-api', self.ZAI.replace('2026-08-18', '2026-08-26') + '\n## Agents\n\n**2026-09-01**\n\nOTHER\n\n* No.\n')
        self.assertEqual([item['id'] for item in items], ['zai-api:2026-08-26', 'zai-api:2026-08-26-glm-big'])
        self.assertNotIn('OTHER', ' '.join(item['body'] for item in items))

    def test_zai_incomplete_entries_reject_the_page(self):
        for bad in (self.ZAI.replace('GLM-FLASH\n', ''), self.ZAI.replace('* Other SECOND_END.\n', ''),
                    self.ZAI.replace('2026-08-26', '2026-02-30'), self.ZAI + '\n**2026-08-01**\n',
                    self.ZAI + '\n```text\nunfinished'):
            with self.subTest(bad=bad[-60:]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse('zai-api', bad)

    OLD_OPENAI = ('# Changelog\n\n## December, 2026\n\n### Dec 21\n\nFeature · Model: m-1 · API: v1/responses\n\n'
                  'Use [the guide](https://developers.openai.com/api/docs/guides/voice#share). FIRST_END\n\n'
                  '```md\n### Dec 1\n```\n\n### Dec 18\n\nFix\n\nSECOND_END [file](https://example.com/readme.md)\n')

    def new_openai(self):
        body = self.OLD_OPENAI.replace('# Changelog\n', '').replace('### Dec 21', '#### Dec 21').replace(
            '### Dec 18', '#### Dec 18').replace('## December', '### December').replace('/voice#share', '/voice.md#share')
        return ('# Updates\n\n> Index.\n\n## What\'s new\n\n### Try a tip\n\n```json\n## Changelog\n```\n\nTIP_END\n\n'
                '## Changelog\n' + body + '\n## Elsewhere\n\n### Not a month\n')

    def test_openai_nested_changelog_keeps_cached_note_identities(self):
        old, new = parse('openai-api', self.OLD_OPENAI), parse('openai-api', self.new_openai())
        self.assertEqual(new, old)
        self.assertIn('voice#share', new[0]['body'])
        self.assertIn('### Dec 1', new[0]['body'])
        self.assertIn('example.com/readme.md', new[1]['body'])  # Only the publisher's own docs links change.
        self.assertNotIn('TIP_END', ' '.join(item['body'] for item in new))

    def test_openai_updates_page_without_its_changelog_is_rejected(self):
        for bad in (self.new_openai().replace('\n## Changelog\n\n###', '\n## Older\n\n###'), '# Updates\n\n## What\'s new\n\n### Tip\n'):
            with self.subTest(size=len(bad)), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse('openai-api', bad)

    @staticmethod
    def mistral_card(slug, day, title, tag='API'):
        return (f'<div><a href="/resources/release-notes/{slug}"></a><div><p><svg><title>bell</title></svg>{day}</p>'
                f'<div><span>{tag}</span></div></div><p>{title}</p><div><p>Learn more</p></div></div>')

    def mistral_page(self, *cards):
        return ('<html><body><nav><a href="/resources/release-notes/menu">Menu</a></nav><main><section id="n2026">'
                + ''.join(cards) + '</section></main></body></html>')

    def test_mistral_cards_skip_notes_already_cached_from_the_old_changelog(self):
        items = parse('mistral-api', self.mistral_page(
            self.mistral_card('2026-12-21-audio', 'December 21, 2026', 'Audio models', 'Models'),
            self.mistral_card('workflows-ga', 'October 30, 2026', 'Workflows'),
            self.mistral_card('sdk-0-12.1', 'October 29, 2026', 'Already cached')))
        self.assertEqual([(item['id'], item['title'], item['published']) for item in items],
                         [('mistral-api:2026-12-21-audio', 'Audio models', '2026-12-21'),
                          ('mistral-api:workflows-ga', 'Workflows', '2026-10-30')])
        self.assertEqual(items[0]['url'], 'https://docs.mistral.ai/resources/release-notes/2026-12-21-audio')
        self.assertTrue(items[0]['body'].startswith('Models\n\n'))

    def test_mistral_incomplete_or_loose_cards_reject_the_page(self):
        good = self.mistral_card('a', 'December 21, 2026', 'Good')
        for bad in (self.mistral_card('b', 'December', 'No day'), self.mistral_card('b', 'December 2, 2026', ''),
                    good.replace('/a"', '/../a"'), '<a href="/resources/release-notes/loose">Loose</a>'):
            with self.subTest(bad=bad[:60]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse('mistral-api', self.mistral_page(f'<div>{good}</div>', bad))


class CompanyAndLabLayoutTests(unittest.TestCase):
    FEATURED = ('<article><div><p><span>Product</span><time datetime="2026-09-21">Sep 21, 2026</time></p><h2>Grok 4.7</h2>'
                '<div><a href="/news/grok-4-7"><span aria-hidden="true">x</span><span>Read post</span></a></div></div></article>')
    CARD = ('<li><p><time datetime="2026-10-22">Oct 22, 2026</time></p><h2>Partner network</h2>'
            '<a href="/news/partners">Read post</a></li>')
    ROW = ('<li><a href="/news/{0}"><span><span>Product</span><time datetime="2026-08-26">Aug 26, 2026</time></span>'
           '<span>Archive {0}</span><span aria-hidden="true">+</span></a></li>')
    TIMELINE = '<ol><li><a href="/news/grok-4-7"><span><span>4.7</span><time datetime="2026-09-21">Sep 2026</time></span></a></li></ol>'

    def page(self, *parts):
        return ('<html><body><nav><li><a href="/news/menu">Menu</a></li></nav>' + ''.join(parts)
                + '<footer><a href="/news/foot">Foot</a></footer></body></html>')

    def test_xai_featured_card_archive_and_timeline_layouts(self):
        items = parse('xai-news', self.page(self.FEATURED, self.CARD, self.TIMELINE, '<ul>', self.ROW.format('old'), '</ul>'))
        self.assertEqual([(item['_announcement_id'], item['title'], item['published'], item['url']) for item in items],
                         [('xai-news:partners', 'Partner network', '2026-10-22', 'https://x.ai/news/partners'),
                          ('xai-news:grok-4-7', 'Grok 4.7', '2026-09-21', 'https://x.ai/news/grok-4-7'),
                          ('xai-news:old', 'Archive old', '2026-08-26', 'https://x.ai/news/old')])

    def test_xai_linked_post_without_a_complete_card_rejects_the_page(self):
        for bad in (self.TIMELINE.replace('grok-4-7', 'unlisted'), '<a href="/news/loose">Loose</a>',
                    self.CARD.replace('partners', 'x').replace('2026-10-22', 'someday'),
                    self.CARD.replace('Partner network', 'Different title')):
            with self.subTest(bad=bad[:70]), self.assertRaisesRegex(ValueError, 'keeping cached content'):
                parse('xai-news', self.page(self.FEATURED, self.CARD, bad))

    def test_minimax_wrapped_cards_with_the_heading_in_the_page_header(self):
        card = ('<a href="/blog/{0}"><article><img src="x"><div><h2>Title {0}</h2><footer>'
                '<time datetime="{1}T12:00:00.000Z">{1}</time><span>Learn More &gt;</span></footer></div></article></a>')
        page = ('<html><body><header><a href="/blog/menu"><span>Menu</span></a></header><div><header><h1>MiniMax Research</h1></header>'
                + card.format('m4', '2026-12-04') + card.format('older', '2026-10-01')
                + '</div><footer><a href="/blog/m4">M4</a></footer></body></html>')
        items = parse('minimax-research', page)
        self.assertEqual([(item['title'], item['published'], item['url']) for item in items],
                         [('Title m4', '2026-12-04', 'https://www.minimax.io/blog/m4'),
                          ('Title older', '2026-10-01', 'https://www.minimax.io/blog/older')])
        self.assertNotIn('Learn More', items[0]['body'])
        with self.assertRaisesRegex(ValueError, 'keeping cached content'):
            parse('minimax-research', page.replace('>2026-12-04<', '>soon<'))

    def test_cohere_post_listed_with_and_without_its_excerpt_is_one_post(self):
        def item(excerpt, title='Post'):
            return lab_sources._item('cohere-blog', 'id-1', title, '2026-12-01', '/blog/post', excerpt, ['News'])
        for order in ((item('EXCERPT'), item('')), (item(''), item('EXCERPT'))):
            merged = lab_sources.merge_publications(([row] for row in order), 10)
            self.assertEqual(len(merged), 1)
            self.assertIn('EXCERPT', merged[0]['body'])
        for other in (item('DIFFERENT'), item('', 'Changed title')):
            with self.assertRaisesRegex(ValueError, 'conflicting'):
                lab_sources.merge_publications([[item('EXCERPT')], [other]], 10)


class HackerNewsIdentityTests(unittest.TestCase):
    SOURCE = {'id': 'hacker-news', 'title': 'Hacker News', 'type': 'rss', 'url': 'https://hnrss.org/frontpage?points=150&count=10'}

    def setUp(self):
        self.stamp = int(time.time()) - 600
        self.when = datetime.fromtimestamp(self.stamp, timezone.utc)

    def rss(self, points):
        talk = 'https://news.ycombinator.com/item?id=5'
        body = f'<p>Points: {points}</p>\n<p># Comments: 9</p>'
        feed = (f'<rss><channel><item><title>Story</title><description><![CDATA[{body}]]></description><link>https://fixture.invalid/a</link>'
                f'<pubDate>{format_datetime(self.when)}</pubDate><comments>{talk}</comments><guid>{talk}</guid></item></channel></rss>')
        return dashboard.source_items(self.SOURCE, lambda _: feed.encode())

    def recovery(self, points):
        hit = {'objectID': '5', 'title': 'Story', 'url': 'https://fixture.invalid/a', 'author': 'u', 'points': points,
               'num_comments': 9, 'created_at_i': self.stamp, 'created_at': self.when.isoformat(), '_tags': ['front_page']}
        payload = json.dumps({'page': 0, 'hitsPerPage': 10, 'nbHits': 1, 'hits': [hit]}).encode()
        return hn_recovery.parse(payload, hn_recovery.options(self.SOURCE['url']), time.time(), self.SOURCE['url'])

    def rows(self, *snapshots):
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection:
            for index, items in enumerate(snapshots):
                dashboard.cache_items(connection, 'hacker-news', items, 30)
                if not index:
                    dashboard.set_item_flag(connection, 'hacker-news', dashboard.cached_items(connection, 'hacker-news')[0], 'read', True)
            return connection.execute('SELECT read FROM items').fetchall()

    def test_story_seen_through_rss_and_recovery_is_one_row_and_stays_read(self):
        self.assertEqual(self.rows(self.recovery(160), self.rss(170), self.recovery(180), self.rss(190)), [(1,)])
        self.assertEqual(self.rows(self.rss(160), self.recovery(170)), [(1,)])

    def test_recovered_row_cached_before_the_fix_is_adopted_not_duplicated(self):
        old = [{key: value for key, value in item.items() if key not in {'_feed_id_key', '_feed_origin_key'}}
               for item in self.recovery(160)]
        self.assertEqual(self.rows(old, self.rss(170)), [(1,)])


if __name__ == '__main__':
    unittest.main()
