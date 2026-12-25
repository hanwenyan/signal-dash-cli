"""Cooperative tokenization must preserve the complete standard reader output."""
import itertools
import random
import textwrap
import unittest
from unittest import mock

import reader_work


class ReaderTokenTests(unittest.TestCase):
    def compare(self, values, widths=(1, 7, 40, 106), scan=32):
        with mock.patch.object(reader_work, '_SCAN_CHARS', scan):
            for value in values:
                for width in widths:
                    with self.subTest(width=width, value=value[:70]):
                        self.assertEqual(reader_work._Wrapper(width, lambda: None).wrap(value),
                                         textwrap.wrap(value, width))

    def test_long_space_and_dash_runs_and_default_unicode_letter_rules(self):
        values=['A'*2000, '-'*2000, ' '*2000, '\u2003'*2000,
                'a'+'-'*2000+'b', '!'+'-'*2000+'_', '('+'-'*2000+'b',
                'A'*300+' '*2000+'B'*300,
                'abc-def-gh-ij-klmn-'*200, 'a-b-c-d-e-f-g-h'*200,
                '漢字-日本語--漢字-仮名-'*200, '_a-_b-a_b--_a-'*200,
                'Ⅳ²-Ⅳ²--Ⅳ²-²Ⅳ-'*200, '１２-１２--１２-'*200,
                'line\t' * 300, 'A\nB\rC\vD\fE\tF'*200]
        self.compare(values)

    def test_many_boundary_positions_keep_exact_default_hyphen_chunks(self):
        forms=('a-bc', 'ab-cd', 'a-b-cd', 'a--b', 'a---b', 'a-1b', 'ab-Ⅳ²',
               '!----b', '(----b', 'ab--_x', 'ab--²x', '_a-bc', 'a_-bc',
               'a-b-c-d-ef', 'aa-b-cd', 'a.b--x', 'aa---', '-aa-bb')
        values=['x'*padding+' '+form+' '+'y'*40
                for padding in range(25) for form in forms]
        self.compare(values, widths=(3, 11), scan=16)

    def test_deterministic_mixed_inputs_force_bounded_and_long_word_paths(self):
        randomizer=random.Random(11879)
        alphabet=('alpha', 'b', '-', '--', '---', ' ', '  ', '\t', '日本語',
                  '１２', 'Ⅳ²', '_', '!', '.', '(', '\u00a0', '\u2003', 'Z'*70)
        values=[''.join(randomizer.choice(alphabet) for _ in range(45)) for _ in range(500)]
        self.compare(values, widths=(1, 7, 31), scan=24)

    def test_small_exhaustive_token_chunks_match_standard_library(self):
        # Small artificial windows exercise long-token boundaries exhaustively
        # without making a million-character fixture part of ordinary CI.
        with mock.patch.object(reader_work, '_SCAN_CHARS', 3):
            expected=textwrap.TextWrapper()
            actual=reader_work._Wrapper(40, lambda: None)
            for chars in itertools.product('a-b_!', repeat=6):
                value=''.join(chars)
                self.assertEqual(actual._split_chunks(value), expected._split_chunks(value),value)

    def test_every_standard_regex_input_is_bounded_even_for_a_large_paragraph(self):
        sizes=[]
        original=textwrap.TextWrapper._split
        def split(wrapper, value):
            sizes.append(len(value))
            self.assertLessEqual(len(value),reader_work._SCAN_CHARS)
            return original(wrapper,value)
        with mock.patch.object(textwrap.TextWrapper,'_split',split):
            reader_work._Wrapper(106,lambda:None).wrap('Article text with long-word parts. '*6000)
            reader_work._Wrapper(106,lambda:None).wrap('a-bc--def-'*20000)
            reader_work._Wrapper(106,lambda:None).wrap('A'*200000)
        self.assertTrue(sizes)

    def test_production_scan_size_preserves_complete_large_token_chunks(self):
        randomizer=random.Random(44501)
        tokens=('a-bc', 'ab-cd', 'a-b-c-d-ef', '--', '----', '_a-_b',
                '日本語-漢字', 'Ⅳ²-Ⅳ²', '１２-１２', '!', '(', '\u2003')
        values=[''.join(randomizer.choice(tokens) for _ in range(2600)) for _ in range(20)]
        values.extend('a'*padding+'ab-cd--ef-gh'+'b'*reader_work._SCAN_CHARS
                      for padding in range(reader_work._SCAN_CHARS-4,reader_work._SCAN_CHARS+4))
        expected=textwrap.TextWrapper()
        actual=reader_work._Wrapper(106,lambda:None)
        for value in values:
            with self.subTest(prefix=value[:40]):
                self.assertGreater(len(value),reader_work._SCAN_CHARS)
                self.assertEqual(actual._split_chunks(value),expected._split_chunks(value))

    def test_cancellation_during_scans_precedes_long_word_output(self):
        for value in ('A'*200000, ' '*200000, 'a'+'-'*200000+'b',
                      'alpha-beta--gamma-'*20000, 'A complete paragraph. '*20000):
            calls=[]
            def check():
                calls.append(1)
                if len(calls)==4:
                    raise reader_work.ReaderCancelled('superseded')
            with self.subTest(value=value[:30]), mock.patch.object(reader_work._Wrapper,'_wrap_chunks',
                                                       side_effect=AssertionError('started output before cancellation')):
                with self.assertRaises(reader_work.ReaderCancelled):
                    reader_work._Wrapper(106,check).wrap(value)
                self.assertEqual(len(calls),4)


if __name__=='__main__':
    unittest.main()
