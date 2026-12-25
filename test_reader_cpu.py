"""CPU probe contracts; no machine-specific millisecond pass/fail threshold."""
import os
import unittest

from benchmarks.reader_cpu import complete_probe, cpu_probe


class ReaderCPUProbeTests(unittest.TestCase):
    def test_probe_rejects_unbounded_or_unknown_scenarios_before_launch(self):
        for options in ({'kind':'unknown'},{'action':'mouse'},{'size':1},
                        {'size':5*1024*1024},{'width':1},{'strategy':'unknown'}):
            with self.subTest(options=options),self.assertRaises(ValueError):
                cpu_probe(**options)

    def test_complete_comparison_reports_identical_body_without_a_terminal(self):
        for kind in ('token','hyphens','paragraph'):
            with self.subTest(kind=kind):
                standard=complete_probe(kind,40000,'stdlib')
                current=complete_probe(kind,40000,'current')
                self.assertEqual(standard['complete_sha256'],current['complete_sha256'])
                self.assertEqual(standard['lines'],current['lines'])

    @unittest.skipUnless(os.name=='posix','requires owned curses PTY')
    def test_real_busy_formatter_cancels_without_marking_the_pending_article_read(self):
        result=cpu_probe('hyphens',1024*1024)
        self.assertTrue(result['input_during_work'],'fixture finished before injection; no busy-input proof')
        self.assertTrue(result['body_visible'])
        self.assertTrue(result['body_preserved'])
        self.assertTrue(result['workers_closed'])
        self.assertEqual(result['cancelled'],1)
        self.assertEqual(result['flags'],{'ARTICLE_A':1,'ARTICLE_B':0,'ARTICLE_C':0})


if __name__=='__main__':
    unittest.main()
