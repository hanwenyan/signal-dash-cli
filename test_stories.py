"""Same-story grouping and ranking. The pairs are based on real headlines from 13 to 25 December 2026.

SIMILAR was chosen on 952 posts from those days. 0.26 began to join unrelated
posts. 0.34 missed pairs that 0.30 finds, such as two reports on one Nvidia letter.
"""
import unittest

import stories

HOUR = 3600
FILLER = [('Year in a word: Lower-value human capital', 'FT'), ('What’s New in Ruby 4.1', 'HN'), ('Freenet 1.0', 'HN'),
          ('Can the Bible teach AI right from wrong?', 'FT'), ('Starship Caught', 'HN'), ('GTA VI Now Playable at 30 FPS on Linux', 'HN'),
          ('Korea Customs Service says a suspected hack exposed personal data of 860K people', 'TM'),
          ('Plaud raised a $73M Series A at a $1B valuation', 'TM'), ('The Blood programming language', 'HN'),
          ('Small businesses fuel rise in AI slop on the high street', 'FT')]


def post(title, source='TM', hours=1.0, text='', **fields):
    return stories.Post(title, (source,), title, 1_000_000 - hours * HOUR, text, **fields)


def filler():
    return [post(title, source, 5 + index) for index, (title, source) in enumerate(FILLER)]


class GroupTests(unittest.TestCase):
    def together(self, *posts):
        return any(set(posts) <= set(members) for members in stories.group([*posts, *filler()]))

    def test_two_outlets_on_one_story_are_joined(self):
        for first, second in (
            ('Oracle to refund $13.3bn to customers after US tightens AI chip export rules',
             'Filings: Oracle will refund customers ~$13.3B after the US restricted Chinese companies\' access to AI chips'),
            ('Axa chief says using Chinese AI is ‘unavoidable’',
             'Axa CEO Thomas Buberl says using Chinese models may become "unavoidable" (Financial Times)'),
            ('Judge Bans Meta Glasses Effective Immediately in the Netherlands', 'Meta Glasses Banned in the Netherlands'),
        ):
            with self.subTest(first=first):
                self.assertTrue(self.together(post(first, 'FT'), post(second, 'TM', 3)))

    def test_related_but_separate_news_stays_apart(self):
        for first, second in (
            ('Sources: Howard Lutnick did little in response to a March warning that Nvidia chips were being diverted to China',
             'Howard Lutnick says he expects a rule within weeks requiring chipmakers to add "location verification software" to chips'),
            ('Tell HN: Merry Christmas', 'Reverse-engineering a tiny 1980s chip that plays Christmas tunes (2021)'),
        ):
            with self.subTest(first=first):
                self.assertFalse(self.together(post(first), post(second, 'HN', 3)))

    def test_text_a_feed_repeats_does_not_join_its_posts(self):
        same = 'Official API changelog; edited notes appear as new revisions.'
        self.assertFalse(self.together(post('Voxtral 3.1 audio models', 'M', text=same), post('Workflows General Availability', 'M', 2, text=same)))

    def test_the_same_words_days_apart_are_separate(self):
        self.assertTrue(self.together(post('Kimi K3.2 Flash'), post('Kimi K3.2 Flash', 'HN', 20)))
        self.assertFalse(self.together(post('Kimi K3.2 Flash'), post('Kimi K3.2 Flash', 'HN', 60)))


class RankTests(unittest.TestCase):
    def test_wider_coverage_beats_votes_and_says_why(self):
        ranked = stories.rank([*filler(), post('Tell HN: Merry Christmas', 'HN', text='Points: 1456'),
                               post('Oracle to refund $13.3bn to customers', 'FT', 3), post('Oracle will refund customers $13.3bn', 'TM', 4)], 1_000_000)
        self.assertEqual([(story.lead.title, story.reason) for story in ranked[:2]],
                         [('Oracle will refund customers $13.3bn', '2 sources'), ('Tell HN: Merry Christmas', '1,456 points')])
        self.assertEqual(len(ranked[0].others), 1)

    def test_a_recognised_release_ranks_and_newer_wins_between_equals(self):
        ranked = stories.rank([post('Older', 'TM', 8), post('Newer', 'TM', 2),
                               post('Release', 'TM', 8, signal='model release', weight=3.0)], 1_000_000)
        self.assertEqual([story.lead.title for story in ranked], ['Release', 'Newer', 'Older'])
        self.assertEqual(ranked[0].reason, 'model release')

    def test_one_source_does_not_fill_the_top(self):
        ranked = stories.rank([post(f'{word} launch', 'HN', text='Points: 900') for word in ('Alpha', 'Bravo', 'Cedar', 'Delta', 'Ember')]
                              + [post('Harbour closes', 'FT')], 1_000_000)
        self.assertIn('FT', {story.lead.outlets[0] for story in stories.top(ranked, 4)})
        self.assertEqual(stories.top([], 5), [])


if __name__ == '__main__':
    unittest.main()
