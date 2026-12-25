"""Opt-in generated-workload attribution must not change reads or retain data."""
from contextlib import closing,redirect_stdout
import gc
import io
import json
import sqlite3
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

from benchmarks import member_steps
from benchmarks import session_soak as soak


class MemberStepContracts(unittest.TestCase):
    def setUp(self):
        self.connection=sqlite3.connect(':memory:')
        self.addCleanup(self.connection.close)
        self.store=SimpleNamespace(connection=self.connection)
        self.times=soak.OperationTimes(limit=3,slow_limit=2)

    def read(self,store,sql,arguments=()):
        cursor=store.connection.execute(sql,arguments)
        try:return list(cursor)
        finally:cursor.close()

    def test_identical_sql_bindings_values_and_connection_with_inclusive_step_counts(self):
        statements=[]
        self.connection.set_trace_callback(statements.append)
        function=member_steps.member_load(self.times,self.read)
        self.times.begin('j')
        values=function(self.store,'SELECT ? UNION ALL SELECT ?',('日本語\0"\\',2**53+1))
        self.times.finish(10,focus='items',source='fixture')
        self.assertEqual(values,[('日本語\0"\\',),(2**53+1,)])
        self.assertIs(self.store.connection,self.connection)
        self.assertEqual(len(statements),1,'attribution must not issue extra queries')
        report=self.times.report()
        for name,total in (('page_members',1),('member_sql_execute',1),('member_sql_step',3)):
            self.assertEqual(report['operation_work'][name]['samples_total'],total)
            self.assertEqual(report['operation_thread_cpu_work'][name]['samples_total'],total)
        self.assertEqual(report['worst_key_turn']['operations']['member_sql_step']['calls'],3)
        self.assertEqual(function.__name__,'read')

    def test_fetch_modes_and_cursor_attributes_remain_available(self):
        def fetch(store):
            cursor=store.connection.execute('SELECT 1 AS own UNION ALL SELECT 2 UNION ALL SELECT 3')
            try:
                self.assertEqual(cursor.description[0][0],'own')
                return cursor.fetchone(),cursor.fetchmany(1),cursor.fetchall()
            finally:cursor.close()
        self.assertEqual(member_steps.member_load(self.times,fetch)(self.store),((1,),[(2,)],[(3,)]))
        work=self.times.report()['operation_work']
        for name in ('member_sql_fetchone','member_sql_fetchmany','member_sql_fetchall'):
            self.assertEqual(work[name]['samples_total'],1)
        self.assertEqual(work['member_sql_step']['samples_total'],0)
        self.assertIs(self.store.connection,self.connection)

    def test_execute_failure_propagates_without_retaining_the_connection_proxy(self):
        function=member_steps.member_load(self.times,self.read)
        with self.assertRaises(sqlite3.OperationalError):function(self.store,'SELECT missing_owned_column')
        self.assertIs(self.store.connection,self.connection)
        work=self.times.report()['operation_work']
        self.assertEqual(work['page_members']['samples_total'],1)
        self.assertEqual(work['member_sql_execute']['samples_total'],1)

    def test_row_step_failure_preserves_the_error_and_restores_the_connection(self):
        def value(number):
            if number==2:raise ValueError('owned step failure')
            return number
        self.connection.create_function('owned_value',1,value)
        function=member_steps.member_load(self.times,self.read)
        with self.assertRaises(sqlite3.OperationalError):
            function(self.store,'WITH values_(n) AS (VALUES(1),(2)) SELECT owned_value(n) FROM values_')
        self.assertIs(self.store.connection,self.connection)
        self.assertEqual(self.times.report()['operation_work']['member_sql_step']['samples_total'],1)

    def test_caller_failure_after_one_row_still_restores_the_exact_connection(self):
        def broken(store):
            cursor=store.connection.execute('SELECT 1 UNION ALL SELECT 2')
            try:
                self.assertEqual(next(cursor),(1,))
                raise ValueError('owned caller failure')
            finally:cursor.close()
        with self.assertRaisesRegex(ValueError,'owned caller failure'):
            member_steps.member_load(self.times,broken)(self.store)
        self.assertIs(self.store.connection,self.connection)
        self.assertEqual(self.times.report()['operation_work']['member_sql_step']['samples_total'],1)

    def test_worker_calls_do_not_substitute_connections_or_start_timers(self):
        values,errors=[],[]
        def call(store,value):
            self.assertIs(store.connection,self.connection)
            return value
        function=member_steps.member_load(self.times,call)
        def work():
            try:values.append(function(self.store,42))
            except BaseException as error:errors.append(error)
        with mock.patch.object(member_steps,'_Connection',side_effect=AssertionError('worker proxy')), \
                mock.patch.object(soak.time,'perf_counter',side_effect=AssertionError('worker timer')):
            thread=threading.Thread(target=work)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(values,[42])
        self.assertEqual(self.times.report()['operation_work']['page_members'],{'samples_total':0})

    def test_stopped_attribution_has_no_proxy_or_timing_work(self):
        function=member_steps.member_load(self.times,self.read)
        self.times.stop()
        with mock.patch.object(member_steps,'_Connection',side_effect=AssertionError('proxy after stop')), \
                mock.patch.object(soak.time,'perf_counter',side_effect=AssertionError('timer after stop')):
            self.assertEqual(function(self.store,'SELECT 1'),[(1,)])
        self.assertIs(self.store.connection,self.connection)
        self.assertEqual(self.times.report()['operation_work']['page_members'],{'samples_total':0})

    def test_report_does_not_keep_sql_parameters_or_payload_text(self):
        function=member_steps.member_load(self.times,self.read)
        marker='PRIVATE_OWNED_FIXTURE_MUST_NOT_BE_RETAINED'
        self.assertEqual(function(self.store,'SELECT ? AS PRIVATE_SQL_LABEL',(marker,)),[(marker,)])
        encoded=json.dumps(self.times.report())
        self.assertNotIn(marker,encoded)
        self.assertNotIn('PRIVATE_SQL_LABEL',encoded)
        self.assertNotIn('SELECT',encoded)

    def test_thousand_cursor_lifetimes_do_not_survive_bounded_scalar_timing_windows(self):
        references=[]
        def read_one(store):
            cursor=store.connection.execute('SELECT 1')
            references.append(weakref.ref(cursor._cursor))
            try:return cursor.fetchone()
            finally:cursor.close()
        function=member_steps.member_load(self.times,read_one)
        for _ in range(1000):self.assertEqual(function(self.store),(1,))
        gc.collect()
        self.assertTrue(all(reference() is None for reference in references))
        for name in ('page_members','member_sql_execute','member_sql_fetchone'):
            work=self.times.report()['operation_work'][name]
            self.assertEqual(work['samples_total'],1000)
            self.assertEqual(work['samples_retained'],3)

    def test_invalid_step_options_cannot_create_any_fixture(self):
        for value in (None,0,1,'yes'):
            with self.subTest(value=value),mock.patch.object(soak.tempfile,'TemporaryDirectory',
                    side_effect=AssertionError('fixture before validation')),self.assertRaises(ValueError):
                soak.run(member_steps=value)

    def test_cli_option_reaches_the_runner_and_is_off_by_default(self):
        for options,expected in (([],False),(['--attribute-members'],True)):
            with self.subTest(options=options),mock.patch.object(sys,'argv',['session_soak.py',*options]), \
                    mock.patch.object(soak,'run',return_value={'owned':True}) as run,redirect_stdout(io.StringIO()):
                soak.main()
            self.assertEqual(run.call_args.kwargs['member_steps'],expected)


if __name__=='__main__':unittest.main()
