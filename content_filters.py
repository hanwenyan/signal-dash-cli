"""Conservative, explainable noise hints from supplied metadata only.

Unknown means visible. These rules do not measure truth, quality or personal
relevance. Python and SQLite consume the same fixed patterns, without fetching
articles, scanning bodies, calling a model, or persisting classifications.
"""
from fnmatch import translate
import json
import re

import financial_signals


CATEGORIES = ('customer story', 'customer stories', 'customer-story', 'customer-stories',
              'customer success', 'success stories', 'webinar', 'webinars', 'events',
              'careers', 'awards')
HEADLINES = (
    ('event invitation', ('join us', 'save the date', 'register now', 'register for',
                          'celebrate the launch', 'celebrating the launch')),
    ('office announcement', ('opens * office', 'opens * hub', 'opening * office')),
    ('customer promotion', ('customer spotlight', 'customer success story',
                            'how * is using *', 'how * is building *', 'how * is reimagining *')),
    ('routine promotion', ('graduate fellowships', 'company awards')),
)
# A useful article may use a promotional form. Positive evidence wins, even at
# the expense of letting more promotion through. Do not infer it from length.
PROTECTED = ('research', 'paper', 'benchmark', 'benchmarks', 'evaluation', 'evals',
             'engineering', 'architecture', 'postmortem', 'post-mortem', 'lessons',
             'code', 'coding', 'compiler', 'inference', 'prompt caching', 'security',
             'vulnerability', 'vulnerabilities', 'api', 'sdk', 'model', 'models',
             'release', 'releases', 'released', 'deprecation', 'deprecated',
             'open source', 'open-source', 'open-weight', 'gpu', 'gpus', 'chips',
             'compute', 'gigawatt', 'megawatt')
PROTECTED_CATEGORIES = ('research', 'open science', 'engineering', 'technical',
                        'security', 'safety', 'safety & alignment', 'publication',
                        'paper', 'product launch', 'release notes', 'api updates')


def enabled(source):
    return source.get('curate', False) in (True, 'True')


def _pattern(phrase):
    return '*[^a-z0-9]' + phrase + '[^a-z0-9]*'


def _compile(phrase):
    return re.compile(translate(_pattern(phrase).replace('[^', '[!')))


_PROTECTED = tuple(_compile(phrase) for phrase in PROTECTED)
_HEADLINES = tuple((label, tuple((phrase, _compile(phrase)) for phrase in phrases))
                   for label, phrases in HEADLINES)


def metadata_reason(title, categories, *, finance=''):
    """Accept already casefolded title/categories, as the queue projection does."""
    text = (' ' + title + ' ').split('\x00', 1)[0]
    reason = ''
    for category in CATEGORIES:
        if category in categories:
            reason = f'Likely promotion: publisher category {category!r}'
            break
    if not reason:
        for label, rules in _HEADLINES:
            for phrase, pattern in rules:
                if pattern.fullmatch(text):
                    reason = f'Likely {label}: headline matches {phrase!r}'
                    break
            if reason:
                break
    if not reason:
        return ''
    if (finance or set(categories).intersection(PROTECTED_CATEGORIES)
            or any(pattern.fullmatch(text) for pattern in _PROTECTED)
            or financial_signals.headline_match(title)):
        return ''
    return reason


def item_reason(source, item):
    if not enabled(source) or source.get('type') not in {'rss', 'index', 'huggingface', 'sec'}:
        return ''
    try:
        categories = json.loads(item.get('categories', '[]'))
    except (TypeError, ValueError):
        categories = []
    categories = {value.strip().casefold() for value in categories if isinstance(value, str)} if isinstance(categories, list) else set()
    return metadata_reason(str(item.get('title', '')).casefold(), categories,
                           finance=financial_signals.article_match(item))


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def sql_reason(title='i.queue_title', categories='i.queue_categories', finance='i.queue_finance'):
    """Native SQL over code-owned column identifiers; no per-row Python UDF."""
    text = "(' ' || " + title + " || ' ')"
    labels = ' '.join('WHEN ' + _literal(category) + ' THEN '
                      + _literal(f'Likely promotion: publisher category {category!r}') for category in CATEGORIES)
    order = ' '.join('WHEN ' + _literal(category) + ' THEN ' + str(index)
                     for index, category in enumerate(CATEGORIES))
    category_reason = ('(SELECT CASE value ' + labels + ' END FROM json_each(' + categories
                       + ') WHERE value IN (' + ','.join(map(_literal, CATEGORIES))
                       + ') ORDER BY CASE value ' + order + ' END LIMIT 1)')
    clauses = []
    for label, phrases in HEADLINES:
        for phrase in phrases:
            clauses.append('WHEN ' + text + ' GLOB ' + _literal(_pattern(phrase)) + ' THEN '
                           + _literal(f'Likely {label}: headline matches {phrase!r}'))
    candidate = 'COALESCE(' + category_reason + ', CASE ' + ' '.join(clauses) + " ELSE '' END)"
    protected = ' OR '.join(text + ' GLOB ' + _literal(_pattern(phrase)) for phrase in PROTECTED)
    # The candidate is computed once. Only candidate matches pay for protected
    # headline/financial checks; normal reads never load bodies or rewrite rows.
    category_protected = ('EXISTS (SELECT 1 FROM json_each(' + categories + ') WHERE value IN ('
                          + ','.join(map(_literal, PROTECTED_CATEGORIES)) + '))')
    return ("(SELECT CASE WHEN noise = '' THEN '' WHEN " + category_protected + ' OR ' + protected + ' OR '
            + financial_signals.sql_item_match(title, finance) + " != '' THEN '' ELSE noise END "
            + 'FROM (SELECT ' + candidate + ' AS noise LIMIT 1))')
