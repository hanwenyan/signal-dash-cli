"""Native model-query optimization must retain every original headline decision."""
from contextlib import closing
import itertools
import random
import sqlite3
import unittest

import model_signals


def original_sql(column):
    def literal(value):return "'"+value.replace("'","''")+"'"
    def matches(phrases):
        return '('+' OR '.join("(' ' || "+column+" || ' ') GLOB "+literal(model_signals._pattern(phrase))
                              for phrase in phrases)+')'
    return ('CASE WHEN instr('+column+",'model')=0 THEN '' WHEN "+matches(model_signals.MODELS)+' AND '+
        matches(model_signals.ANNOUNCEMENTS)+' AND NOT '+matches(model_signals.EXCLUSIONS)+
        " THEN 'model update' ELSE '' END")


class NativeModelTests(unittest.TestCase):
    def setUp(self):
        self.connection=sqlite3.connect(':memory:')
        self.addCleanup(self.connection.close)
        self.sql=('WITH row(title) AS (VALUES (?)) SELECT '+model_signals.sql_match('title')+', '+
                  original_sql('title')+' FROM row')

    def parity(self,title):
        actual,original=self.connection.execute(self.sql,(title.casefold(),)).fetchone()
        self.assertEqual(actual,original,title)
        self.assertEqual(actual,model_signals.headline_match(title),title)

    def test_all_rule_words_and_singular_plural_exclusions_preserve_original_matches(self):
        for verb,model,prefix in itertools.product(model_signals.ANNOUNCEMENTS,
                ('model','models','modelss','modelsmodels','remodels','modeling'),('',*model_signals.NON_AI)):
            self.parity(f'Company {verb} {prefix+" " if prefix else ""}{model}')

    def test_boundaries_repeated_occurrences_unicode_and_nul_keep_the_same_visible_text(self):
        titles=('Company introduces business modelss and a new model',
            'Company launches modelsmodels and a model', 'Company announces business modelss',
            'Company releases operating modeling tools and a model',
            'models\x00 releases', 'releases models\x00 suffix', 'release\x00 models',
            'modelsmodels', 'modelss', 'releases modelsé', 'releases modelssé',
            'releases MODELſ', 'releases MODELS', 'releases models\n', 'models releases model',
            'Company launches a pricing models feature and a new model',
            'Company launches a pricing modelsmodels feature and a new model')
        for title in titles:
            for edge in ('','[',"'",'a','2','é','🔥','\x00'):
                self.parity(edge+title+edge)
        randomizer=random.Random(17)
        words=('models','model','modelss','modeling','modelsmodels','unmodels','pricing','business',
            'announces','releases','expands','first','second','smartphone','\x00','é','🔥')
        for _ in range(2000):self.parity(' '.join(randomizer.choices(words,k=9)))

    def test_reused_statement_has_no_cross_row_or_cross_execution_headline_state(self):
        self.connection.execute('CREATE TABLE titles(title TEXT)').close()
        values=('Lab releases models','Company introduces pricing models','Company reports earnings',
            'Lab expands its model family','Company launches smartphone models')
        self.connection.executemany('INSERT INTO titles VALUES (?)',((value.casefold(),) for value in values)).close()
        query='SELECT title,'+model_signals.sql_match('title')+' FROM titles ORDER BY rowid'
        for _ in range(3):
            with closing(self.connection.execute(query)) as cursor:
                self.assertEqual(cursor.fetchall(),[(value.casefold(),model_signals.headline_match(value)) for value in values])
        self.connection.execute("UPDATE titles SET title='lab unveils a model' WHERE rowid=2").close()
        rows=self.connection.execute(query).fetchall()
        self.assertEqual(rows[1],('lab unveils a model','model update'))
        self.assertEqual(rows[0],('lab releases models','model update'))

    def test_native_projection_normalizes_once_and_never_registers_a_python_function(self):
        self.connection.execute('CREATE TABLE titles(title TEXT)').close()
        query='SELECT '+model_signals.sql_match('title')+' FROM titles'
        with closing(self.connection.execute('EXPLAIN '+query)) as cursor:operations=cursor.fetchall()
        normalizers=[row for row in operations if row[1]=='Function' and row[5]=='replace(3)']
        self.assertEqual(len(normalizers),1)
        self.assertFalse(any(row[1]=='OpenEphemeral' for row in operations))
        self.assertTrue(any(row[1]=='InitCoroutine' for row in operations))
        self.assertEqual(self.connection.execute('SELECT '+model_signals.sql_match('NULL')).fetchone()[0],'')


if __name__=='__main__':unittest.main()
