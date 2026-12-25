"""Bounded public quarterly-results pointers, never PDF/report downloads.

NVIDIA's ReportDate is a catalogue/fiscal-period field, not announcement time.
Do not promote it (or the fetch time) to a publication date.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import urlencode, urlsplit, urlunsplit

MAX_REPORTS = 4
MAX_BYTES = 256 * 1024
QUARTERS = {'First Quarter': 'Q1', 'Second Quarter': 'Q2', 'Third Quarter': 'Q3', 'Fourth Quarter': 'Q4'}
RESULT_URLS = {'nvidia-results': 'https://investor.nvidia.com/feed/FinancialReport.svc/GetFinancialReportList?' + urlencode({
    'LanguageId': 1, 'reportTypes': '|'.join(QUARTERS), 'year': -1, 'excludeSelection': 1,
    'pageSize': MAX_REPORTS, 'pageNumber': 0})}


def result_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or any(ord(char) <= 32 or 127 <= ord(char) <= 159 for char in value):
        return ''
    try:
        url = urlsplit(value)
        if (url.scheme != 'https' or url.hostname != 'nvidianews.nvidia.com' or url.username is not None
                or url.password is not None or url.port is not None or
                not re.fullmatch(r'/news/[A-Za-z0-9][A-Za-z0-9-]{0,255}', url.path.rstrip('/'))):
            return ''
    except ValueError:
        return ''
    return urlunsplit(('https', url.hostname, url.path.rstrip('/'), '', ''))


def parse_results(provider, payload):
    if provider not in RESULT_URLS:
        raise ValueError('unknown quarterly-results provider')
    if len(payload) > MAX_BYTES:
        raise ValueError('quarterly-results metadata exceeds 256 KiB; keeping cached content')
    try:
        value = json.loads(payload)
    except (ValueError, RecursionError):
        raise ValueError('quarterly-results metadata is not valid JSON; keeping cached content') from None
    records = value.get('GetFinancialReportListResult') if isinstance(value, dict) else None
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_REPORTS:
        raise ValueError('quarterly-results metadata has an empty or changed schema; keeping cached content')
    items, seen = {}, {}
    for report in records:
        if not isinstance(report, dict):
            raise ValueError('invalid quarterly report record; keeping cached content')
        identity, year, quarter = report.get('ReportId'), report.get('ReportYear'), report.get('ReportSubType')
        if (type(identity) is not int or not 0 < identity < 2 ** 63 or type(year) is not int or not 1980 <= year <= 2100
                or not isinstance(quarter, str) or quarter not in QUARTERS or
                type(report.get('LanguageId')) is not int or report['LanguageId'] != 1):
            raise ValueError('invalid quarterly report identity or period; keeping cached content')
        documents = report.get('Documents')
        if not isinstance(documents, list) or len(documents) > 32 or any(not isinstance(doc, dict) for doc in documents):
            raise ValueError('invalid quarterly report documents; keeping cached content')
        links = []
        for document in documents:
            if document.get('DocumentCategory') != 'news':
                continue  # PDFs, charts, transcripts and webcast are not fetched or rendered.
            if type(document.get('LanguageId')) is not int or document['LanguageId'] != 1:
                raise ValueError('invalid results notice language; keeping cached content')
            url = result_url(document.get('DocumentPath'))
            if not url:
                raise ValueError('invalid results notice link; keeping cached content')
            links.append(url)
        links = list(dict.fromkeys(links))
        if len(links) > 1:
            raise ValueError('ambiguous results notice links; keeping cached content')
        signature = year, quarter, tuple(links)
        if identity in seen and seen[identity] != signature:
            raise ValueError('conflicting quarterly report identities; keeping cached content')
        seen[identity] = signature
        if not links:
            continue  # Future catalogue placeholders are not financial announcements.
        period = f'FY{year} {QUARTERS[quarter]}'
        note = (f'Financial results for {period}.\n\n'
                'Official quarterly-results listing. Announcement date is not supplied; '
                'the fiscal period and catalogue date are not publication dates.\n\n'
                'Open original for the results notice. Financial figures, PDFs, transcripts and webcast are not downloaded.')
        items[identity] = {'title': f'NVIDIA · {period} financial results', 'url': links[0], 'published': '',
                           'body': html.escape(note), '_kind': 'feed', '_announcement_id': str(identity),
                           '_financial_period': period}
    if not items:
        raise ValueError('quarterly-results listing contains no results notices; keeping cached content')
    return list(items.values())  # Publisher order, not an invented publication chronology.
