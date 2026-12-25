#!/usr/bin/env python3
"""Opt-in Oracle news and Oracle/Broadcom SEC metadata checks, not financial advice.

One public GET per selected source; --revalidate permits one further read.
SEC uses SIGNAL_DASH_SEC_CONTACT, never private config or account credentials.
Reports exclude contact/header values and filing/announcement bodies. Only a
disposable in-memory cache is written; no linked reports, scripts or media.
"""
import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import finance_sources

TICKERS = {'oracle-filings':'ORCL', 'broadcom-filings':'AVGO'}


def probe(source, revalidate):
    requests, payloads = [], []
    original = dashboard.fetch_source_metadata

    def fetch(row, url, headers=None, response_metadata=None):
        assert row['id'] == source['id'] and url == source['url'], 'attempted another endpoint'
        entry = {'conditional':bool(headers), 'decoded_bytes':0, 'not_modified':False}
        requests.append(entry)
        try:
            payload = original(row, url, headers, response_metadata)
        except dashboard.SourceNotModified:
            entry['not_modified'] = True
            raise
        entry['decoded_bytes'] = len(payload)
        payloads.append(payload)
        return payload

    started = time.monotonic()
    try:
        with contextlib.closing(dashboard.open_cache(':memory:')) as connection, \
                mock.patch.object(dashboard, 'fetch_source_metadata', side_effect=fetch):
            first = dashboard.refresh_source(source)
            assert first.items is not None
            data = json.loads(payloads[0])
            if source['type'] == 'sec':
                assert str(data['cik']).zfill(10) == source['cik']
                assert TICKERS[source['id']] in data['tickers']
                actual = data['filings']['recent']
                forms = set(json.loads(source['forms']))
                expected = len(set(accession for accession, form in zip(actual['accessionNumber'], actual['form'])
                                   if form.removesuffix('/A') in forms))
                expected = min(expected, int(source['limit']))
                assert all(item['_sec_cik'] == source['cik'] for item in first.items)
            else:
                records = data['GetPressReleaseListResult']
                expected = len({record['PressReleaseId'] for record in records})
                assert all(item['body'] == '' for item in first.items)
                assert {item['_announcement_id'] for item in first.items} == {str(record['PressReleaseId']) for record in records}
            assert len(first.items) == expected, 'publisher inventory differs from parser output'
            assert all(not dashboard.item_images(item) and not item.get('video') for item in first.items)
            cached_at = time.monotonic()
            dashboard.cache_items(connection, source['id'], first.items, 30, http_state=first)
            rows = dashboard.cached_items(connection, source['id'])
            fields = ('title', 'body', 'url', 'published', '_kind', '_announcement_id', '_sec_accession')
            assert [tuple(row.get(key, '') for key in fields) for row in rows] == [
                tuple(row.get(key, '') for key in fields) for row in first.items]
            round_trip_ms = (time.monotonic()-cached_at)*1000
            revalidation, item_writes = 'not requested', None
            if revalidate:
                dashboard.load_source_state(connection, source)
                state = {key:source.get('_'+key, '') for key in dashboard.HTTP_STATE_FIELDS}
                second = dashboard.refresh_source(source, state)
                if second.items is None:
                    revalidation = 'HTTP 304' if requests[-1]['not_modified'] else 'identical validated snapshot'
                    statements = []
                    connection.set_trace_callback(statements.append)
                    try:
                        dashboard.record_source_unchanged(connection, source['id'], second)
                    finally:
                        connection.set_trace_callback(None)
                    item_writes = sum(sql.lstrip().upper().startswith(('INSERT INTO ITEMS ', 'UPDATE ITEMS ', 'DELETE FROM ITEMS '))
                                      for sql in statements)
                    assert item_writes == 0
                else:
                    assert second.items == first.items, 'publisher changed between the two finite reads'
                    revalidation = 'same parsed metadata; server did not return 304'
            result = {'status':'ok', 'source_id':source['id'], 'items':len(first.items),
                      'publisher_selected_inventory':expected, 'response_sha256':hashlib.sha256(payloads[0]).hexdigest(),
                      'newest_publication':first.items[0]['published'], 'oldest_publication':first.items[-1]['published'],
                      'requests':requests, 'cache_round_trip':'passed', 'round_trip_ms':round(round_trip_ms,3),
                      'revalidation':revalidation, 'unchanged_item_writes':item_writes,
                      'seconds':round(time.monotonic()-started,3)}
            if source['type'] == 'sec':
                result.update(company=data['name'], ticker=TICKERS[source['id']], cik=source['cik'],
                              selected_forms=json.loads(source['forms']), report_bodies_downloaded=0)
    except Exception as error:
        result = {'status':'failed', 'source_id':source['id'], 'error_type':type(error).__name__,
                  'http_status':getattr(error, 'code', None), 'requests':requests,
                  'seconds':round(time.monotonic()-started,3)}
    finally:
        dashboard.clear_content_caches()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--filings', action='store_true', help='also check Oracle/Broadcom SEC; requires the contact environment variable')
    parser.add_argument('--revalidate', action='store_true')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not args.live:
        parser.error('--live is required; this check makes public requests')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('--output must be inside the system temporary directory')
    sources = [next(row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('dashboard.toml'))
                    if row['id'] == 'oracle-investor')]
    if args.filings:
        finance_sources.sec_user_agent()  # Fail before any requests when contact is missing.
        sources += [row for row in dashboard.load_sources(Path(dashboard.__file__).with_name('sec-watchlist.toml'))
                    if row['id'] in TICKERS]
    result = {'checked_at':datetime.now(timezone.utc).isoformat(), 'python':sys.version.split()[0],
              'sqlite':dashboard.sqlite3.sqlite_version, 'sources':[probe(source, args.revalidate) for source in sources],
              'scope':'Finite public production HTTP/parser/disposable in-memory cache checks. No private config/cache, accounts, '
                      'filing bodies, linked reports, scripts, media or paid calls. Metadata only, not financial outcomes, AI relevance, '
                      'publisher completeness, native latency or long-session memory proof. Contact/header values are not reported.'}
    output = json.dumps(result, indent=2)+'\n'
    if args.output:
        args.output.write_text(output)
    print(output, end='')
    return 0 if all(row['status'] == 'ok' for row in result['sources']) else 1


if __name__ == '__main__':
    sys.exit(main())
