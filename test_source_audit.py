"""Source-config drift and diagnostic privacy; no accounts or live endpoints."""
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import dashboard
import source_audit


def source(identity='one', url='https://example.com/feed', **extra):
    return {'id': identity, 'title': identity.upper(), 'type': 'rss', 'url': url, **extra}


class SourceAuditTests(unittest.TestCase):
    def test_equal_configs_report_present_ids_without_exposing_endpoints(self):
        shared = [source(), source('two')]
        result = source_audit.audit_sources(copy.deepcopy(shared), shared)
        self.assertEqual((result['configured_sources'], result['shared_sources'], result['shared_ids_present']), (2, 2, 2))
        self.assertEqual(result['custom_sources'], 0)
        self.assertEqual(result['missing_optional_shared_sources'], [])
        self.assertEqual(result['configured_identity_overrides'], [])
        self.assertNotIn('https://', json.dumps(result))

    def test_missing_defaults_keep_reference_order_and_are_not_auto_added(self):
        shared = [source(), source('two'), source('three')]
        configured = [source('two'), source('custom')]
        before = copy.deepcopy((configured, shared))
        result = source_audit.audit_sources(configured, shared)
        self.assertEqual([row['id'] for row in result['missing_optional_shared_sources']], ['one', 'three'])
        self.assertEqual((result['shared_ids_present'], result['custom_sources']), (1, 1))
        self.assertEqual((configured, shared), before)
        self.assertIn('may be intentional', result['scope'])

    def test_custom_mail_contact_paths_and_titles_never_enter_report(self):
        secrets = ('reader@example.com', 'PRIVATE_QUERY', 'PRIVATE_TOKEN', 'PRIVATE_PATH', 'PRIVATE_SOURCE_ID', 'PRIVATE_TITLE')
        configured = [source(), {'id': secrets[4], 'title': secrets[5], 'type': 'gmail',
                                'account': secrets[0], 'query': secrets[1], 'token': secrets[2], 'path': secrets[3]},
                      {'id': 'sec-private', 'title': 'Private filing watch', 'type': 'sec', '_sec_contact': secrets[0]}]
        report = json.dumps(source_audit.audit_sources(configured, [source()]))
        for secret in secrets:
            self.assertNotIn(secret, report)
        self.assertEqual(json.loads(report)['custom_sources'], 2)

    def test_endpoint_override_reports_only_field_names_and_shared_labels(self):
        configured = [source(url='https://private:PRIVATE_TOKEN@example.com/feed?q=PRIVATE_QUERY',
                             title='PRIVATE_TITLE', _sec_contact='reader@example.com')]
        result = source_audit.audit_sources(configured, [source()])
        self.assertEqual(result['configured_identity_overrides'], [
            {'id': 'one', 'title': 'ONE', 'type': 'rss', 'different_fields': ['url']}])
        report = json.dumps(result)
        for secret in ('PRIVATE_TOKEN', 'PRIVATE_QUERY', 'PRIVATE_TITLE', 'reader@example.com', 'https://'):
            self.assertNotIn(secret, report)

    def test_other_identity_changes_are_visible_without_changing_source_settings(self):
        configured = [source(type='index', provider='provider-two', url='https://private.example/',
                             author='PRIVATE_AUTHOR', limit='50', cik='0000000001', forms='["8-K"]')]
        before = copy.deepcopy(configured)
        result = source_audit.audit_sources(configured, [source()])
        self.assertEqual(result['configured_identity_overrides'][0]['different_fields'], list(source_audit.IDENTITY_FIELDS))
        self.assertEqual(configured, before)
        self.assertNotIn('PRIVATE_AUTHOR', json.dumps(result))

    def test_cosmetic_and_runtime_state_do_not_count_as_identity_overrides(self):
        configured = [source(title='Personal label', refresh_minutes='60', _items=[{'body': 'PRIVATE_BODY'}],
                             _error='PRIVATE_ERROR', exclude_title_terms='["test"]')]
        result = source_audit.audit_sources(configured, [source()])
        self.assertEqual(result['configured_identity_overrides'], [])
        self.assertNotIn('PRIVATE_BODY', json.dumps(result))


class SourceAuditCliTests(unittest.TestCase):
    def test_check_runs_before_cache_ui_refresh_or_account_access(self):
        configured = [source(), {'id': 'private', 'title': 'PRIVATE_TITLE', 'type': 'sec', '_sec_contact': 'reader@example.com'}]
        output = io.StringIO()
        with mock.patch.object(sys, 'argv', ['dashboard.py', '--check-sources', '--config', '/private/selected.toml']), \
             mock.patch.object(dashboard, 'load_sources', side_effect=[configured, [source(), source('two')]]) as load, \
             mock.patch.object(dashboard, 'open_cache') as cache, \
             mock.patch.object(dashboard.curses, 'wrapper') as ui, \
             mock.patch.object(dashboard, 'fetch_url') as fetch, \
             mock.patch.object(dashboard, 'load_gmail') as gmail, contextlib.redirect_stdout(output):
            dashboard.main()
        self.assertEqual(load.call_args_list[0], mock.call(Path('/private/selected.toml')))
        self.assertEqual(load.call_args_list[1], mock.call(Path(dashboard.__file__).with_name('dashboard.toml')))
        for action in (cache, ui, fetch, gmail):
            action.assert_not_called()
        result = json.loads(output.getvalue())
        self.assertEqual(result['missing_optional_shared_sources'][0]['id'], 'two')
        self.assertNotIn('reader@example.com', output.getvalue())
        self.assertNotIn('PRIVATE_TITLE', output.getvalue())

    def test_other_input_modes_are_rejected_before_reading_config(self):
        for option in (['--json', 'fixture.json'], ['--feed', 'https://example.com/feed'],
                       ['--self-test'], ['--diagnose-input']):
            with self.subTest(option=option), mock.patch.object(sys, 'argv', ['dashboard.py', '--check-sources', *option]), \
                 mock.patch.object(dashboard, 'load_sources') as load, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    dashboard.main()
                self.assertEqual(result.exception.code, 2)
                load.assert_not_called()

    def test_real_cli_is_read_only_with_private_config_and_existing_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config, cache, credentials = root / 'private.toml', root / 'cache.sqlite3', root / 'credentials.json'
            config.write_text('[sec]\ncontact="reader@example.com"\n'
                              '[[sources]]\nid="private-mail"\ntype="gmail"\ntitle="PRIVATE_TITLE"\n'
                              'query="PRIVATE_QUERY"\naccount="PRIVATE_ACCOUNT"\n'
                              f'credentials="{credentials}"\n'
                              '[[sources]]\nid="private-filings"\ntype="sec"\ncik=1045810\n')
            cache.write_bytes(b'UNCHANGED_CACHE_NOT_A_DATABASE')
            credentials.write_text('PRIVATE_CREDENTIALS_SENTINEL')
            before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (config, cache, credentials)}
            result = subprocess.run([sys.executable, str(Path(dashboard.__file__)), '--check-sources',
                                     '--config', str(config), '--cache', str(cache)],
                                    capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, '')
            report = json.loads(result.stdout)
            self.assertEqual(report['configured_sources'], 2)
            self.assertEqual(report['custom_sources'], 2)
            self.assertGreater(len(report['missing_optional_shared_sources']), 0)
            for secret in ('reader@example.com', 'PRIVATE_', str(credentials), 'private-mail', 'private-filings'):
                self.assertNotIn(secret, result.stdout)
            self.assertEqual({path: (path.read_bytes(), path.stat().st_mtime_ns) for path in before}, before)


if __name__ == '__main__':
    unittest.main()
