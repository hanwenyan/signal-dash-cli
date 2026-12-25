"""The pilot uses cached public evidence and leaves article state on the lead."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import brief
import dashboard
import financial_signals
from item_store import BodyStore, item_body
import metadata_pages
import queue_handoff
import source_groups


NOW = dashboard.timestamp_seconds('2026-12-02T04:00:00Z')


def source(identity, group='AI labs & APIs', source_type='rss', **policy):
    return dict(id=identity, title=identity, type=source_type, group=group, **policy)


def post(title, url, published='2026-12-01T17:00:00Z'):
    return dict(title=title, url=url, published=published, body=f'{title} own body', _kind='feed')


class BriefTests(unittest.TestCase):
    def setUp(self):
        directory=self.enterContext(tempfile.TemporaryDirectory())
        self.cache=self.enterContext(closing(dashboard.open_cache(Path(directory)/'brief.sqlite3')))
        self.sources=[source('primary'),source('recaps','Daily brief'),source('tips','Workflows & ideas'),
                      source('muted',paused=True),source('mail',source_type='gmail'),source('reddit','Reddit'),
                      source('filtered',exclude_title_terms='["gpt"]')]
        self.seed('primary',post('Introducing GPT‑6.2 Astra','https://openai.com/release'),
                  post('Introducing GPT-6.2 Astra in private preview','https://openai.com/preview'),
                  post('Introducing GPT-6.2 Sol','https://openai.com/sol'),
                  post('NVIDIA Announces Third Quarter Fiscal 2027 Financial Results','https://investor.nvidia.com/result'),
                  post('NVIDIA Sets Conference Call for Financial Results','https://investor.nvidia.com/event'),
                  post('NVIDIA opens a new office','https://nvidia.com/office'))
        self.seed('recaps',post('OpenAI releases GPT 6.2 Astra','https://example.com/coverage'),
                  post('New model from OpenAI','https://openai.com/release?utm_source=rss'),
                  post('Nvidia Q3 FY27 earnings','https://example.com/earnings'),
                  post('Introducing GPT 6.3 Astra','https://example.com/old','2026-11-28T18:00:00Z'),
                  post('Introducing GPT 6.4 Astra','https://example.com/future','2026-12-02T10:00:00Z'),
                  post('Introducing GPT 6.5 Astra','https://example.com/undated',''))
        self.seed('tips',post('How I use Claude Code worktrees','https://example.com/worktrees'),
                  post('General news story about Claude','https://example.com/routine'))
        for identity in ('mail','reddit','filtered','muted'):
            self.seed(identity,post('Introducing GPT 6.6 Astra','https://example.com/'+identity))
        self.bodies=self.enterContext(closing(BodyStore(self.cache)))
        self.queues=self.enterContext(closing(dashboard.make_queue_store(self.cache,self.sources,self.bodies)))

    def seed(self,identity,*items):
        dashboard.cache_items(self.cache,identity,list(items))

    def test_brief_groups_specific_releases_and_earnings_and_keeps_milestones_separate(self):
        items=self.queues.brief_items(NOW)
        self.assertEqual({item['url'] for item in items},{'https://openai.com/release','https://openai.com/preview',
                         'https://openai.com/sol','https://investor.nvidia.com/result','https://example.com/worktrees'})
        self.assertTrue(all(item['_brief_reason'].startswith('Watch') for item in items[:-1]))
        self.assertTrue(items[-1]['_brief_reason'].startswith('Try'))
        by_url={item['url']:item for item in items}
        self.assertIn('1 related article',by_url['https://openai.com/release']['_brief_reason'])
        self.assertIn('1 related article',by_url['https://investor.nvidia.com/result']['_brief_reason'])
        self.assertNotIn('_group_items',by_url['https://openai.com/release'])
        self.assertEqual(self.bodies.cache_stats()['misses'],0)
        self.assertEqual(item_body(by_url['https://openai.com/release']),'Introducing GPT‑6.2 Astra own body')

    def test_hidden_rows_stay_hidden_and_ordinary_reads_are_unchanged(self):
        items=self.queues.brief_items(NOW)
        lead=next(item for item in items if item['url']=='https://openai.com/release')
        self.assertTrue(dashboard.set_item_flag(self.cache,'virtual',lead,'read',True))
        self.assertEqual(self.cache.execute('SELECT source_id FROM items WHERE read=1').fetchall(),[('primary',)])
        self.assertTrue(dashboard.set_item_flag(self.cache,'virtual',lead,'hidden',True))
        self.assertNotIn(lead['url'],[item['url'] for item in self.queues.brief_items(NOW)])
        self.queues.set_include_filtered(True)
        self.assertIn('https://example.com/filtered',[item['url'] for item in self.queues.brief_items(NOW)])

    def test_three_launch_representations_produce_one_primary_story(self):
        self.seed('primary',post('Introducing GPT-6.2 Astra and Sol','https://openai.com/launch'),
                  {**post('Use GPT-6.2 Astra for complex work, or GPT-6.2 Sol for everyday work.',
                          'https://developers.openai.com/changelog'), '_kind':'release-note'})
        self.seed('recaps',post('OpenAI debuts GPT‑6.2 Astra and Sol, saying it is faster than GPT-6 Astra',
                                'https://openai.com/launch/'))
        matches=[item for item in self.queues.brief_items(NOW) if 'GPT' in item['title']]
        self.assertEqual([item['url'] for item in matches],['https://openai.com/launch'])
        self.assertIn('2 related articles',matches[0]['_brief_reason'])

    def test_ipo_pricing_and_closing_are_distinct_developments(self):
        self.seed('primary',post('Anthropic prices initial public offering','https://anthropic.com/pricing'),
                  post('Anthropic announces closing of its initial public offering','https://anthropic.com/closing'))
        self.seed('recaps',post('Anthropic prices its upsized IPO','https://example.com/pricing'),
                  post('Anthropic closes up after its Nasdaq debut','https://example.com/debut'))
        items=self.queues.brief_items(NOW)
        self.assertEqual({item['_brief_reason'].split(' · ')[1] for item in items if 'IPO' in item['_brief_reason']},
                         {'IPO pricing','IPO closing','IPO debut'})

    def test_new_recap_does_not_restart_an_existing_development_but_a_new_stage_does(self):
        self.seed('primary',post('Intel to Acquire Example Systems','https://www.intc.com/deal',
                                 '2026-11-30T21:00:00Z'),
                  post('Intel completes the acquisition of Example Systems','https://www.intc.com/deal-complete'))
        self.seed('recaps',post('Intel agrees to acquire quantum computing startup Example Systems',
                                'https://example.com/intel-deal'))
        matches = [item['_brief_reason'] for item in self.queues.brief_items(NOW)
                   if 'acquisition' in item['_brief_reason']]
        self.assertEqual(matches, ['Watch · acquisition completed · publisher link'])

    def test_first_article_hint_reopens_a_development_without_changing_the_read_article(self):
        old = post('An update for our customers','https://mistral.ai/news/an-update','2026-11-20')
        self.seed('primary',old)
        saved = next(item for item in dashboard.cached_items(self.cache,'primary') if item['url']==old['url'])
        dashboard.set_item_flag(self.cache,'primary',saved,'read',True)
        self.assertNotIn(old['url'], {item['url'] for item in self.queues.brief_items(NOW)})

        def annotate(observed):
            claim = dict(version=financial_signals.ARTICLE_VERSION, url=old['url'],
                         title=financial_signals.article_identity(old), label='acquisition', observed=observed)
            update = {**old, '_finance_article':json.dumps(claim)}
            with mock.patch.object(dashboard.time, 'time', return_value=observed):
                dashboard.cache_items(self.cache,'primary',[update], http_state=dashboard.SourceRefresh(
                    [update], finance_articles='supported fixture'))

        annotate(NOW - 60)
        shown = next(item for item in self.queues.brief_items(NOW) if item['url']==old['url'])
        self.assertEqual(shown['_read'], '1')
        self.assertIn('newly classified acquisition', shown['_brief_reason'])
        annotate(NOW + brief.WINDOW)
        self.assertNotIn(old['url'], {item['url'] for item in self.queues.brief_items(NOW + brief.WINDOW)})

    def test_yearless_earnings_named_model_and_publisher_link_variants_group(self):
        self.seed('primary',post('AMD reports third quarter 2026 financial results','https://ir.amd.com/report'),
                  post('OpenAI to acquire Example Systems, Inc.','https://openai.com/index/example-systems'),
                  post('Amazon releases Meridian, a new model','https://aboutamazon.com/meridian'))
        self.seed('recaps',post('AMD reports Q3 revenue above estimates','https://example.com/amd-earnings'),
                  post('OpenAI to acquire Example Systems','https://openai.com/index/example-systems/'),
                  post('Amazon releases its first open-weight model, Meridian','https://example.com/meridian'))
        rows=[row for row in self.queues.brief_items(NOW) if row['_brief_reason'].startswith('Watch')]
        self.assertEqual({row['url'] for row in rows},{'https://ir.amd.com/report','https://aboutamazon.com/meridian',
                                                     'https://openai.com/index/example-systems'})

    def test_yearless_earnings_does_not_merge_two_explicit_periods(self):
        self.seed('primary',post('AMD reports third quarter 2025 financial results','https://ir.amd.com/2025'),
                  post('AMD reports third quarter 2026 financial results','https://ir.amd.com/2026'))
        self.seed('recaps',post('AMD reports Q3 revenue above estimates','https://example.com/amd-earnings'))
        self.assertEqual(sum(row['_brief_reason'].startswith('Watch') for row in self.queues.brief_items(NOW)),3)

    def test_brief_is_beside_today_and_refresh_targets_its_public_scope(self):
        dashboard.add_combined_views(self.sources,self.queues)
        sidebar=source_groups.Sidebar(self.sources)
        self.assertEqual(self.sources[0]['view'],'today')
        position=sidebar.move(0,1)
        self.assertEqual(self.sources[position]['view'],brief.VIEW)
        self.assertEqual({row['id'] for row in source_groups.refresh_members(self.sources[position],self.sources)},
                         {'primary','recaps','tips','filtered'})

    def test_owned_metadata_path_resolves_rows_under_the_current_epoch(self):
        session=queue_handoff.Session.start(self.cache)
        self.queues.tick(NOW)
        scope=queue_handoff.Scope.from_store(self.queues)
        counts=queue_handoff._freeze_counts(self.queues.counts())
        snapshot=queue_handoff.Snapshot(session.observe(self.cache).mark,scope,counts,None)
        self.cache.execute('PRAGMA query_only=ON').close()
        frames=queue_handoff.ReaderFrames(self.queues)
        pages=metadata_pages.Pages(self.bodies.readonly_uri,self.queues,dashboard.deduplicate_items)
        self.addCleanup(lambda: self.assertTrue(pages.close(2)))
        with frames.frame(snapshot,scope) as pinned:
            self.assertTrue(pinned)
            self.assertFalse(pages.ensure_brief(snapshot,0)[1].ready)
        self.assertTrue(pages.received.wait(3))
        with frames.frame(snapshot,scope) as pinned:
            self.assertTrue(pinned)
            rows, ready=pages.ensure_brief(snapshot,0)
            self.assertTrue(ready.ready,ready.error)
            self.assertEqual(len(rows),5)
            self.assertEqual(rows[-1]['title'],'How I use Claude Code worktrees')
            self.assertEqual(pages.ensure_brief(snapshot,0)[0],rows)
        self.assertEqual(pages.started,1)
