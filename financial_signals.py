"""Explainable financial hints, not financial-event verification.

Only Finance updates uses these rules, and only on AI-group sources. SQLite
evaluates fixed globs plus rare suffix-currency amounts natively. Optional,
bounded official-article checks supply a separate compact metadata hint; queue
reads never fetch pages or load article bodies.
"""
from dataclasses import dataclass
from fnmatch import translate
import hashlib
import json
import math
import re
from urllib.parse import urlsplit


def _word_pattern(phrase):
    # Explicit ASCII boundaries keep "earnings" out of "learnings". Padding
    # also handles a matching word at either end of a headline.
    return '*[^a-z0-9]' + phrase + '[^a-z0-9]*'


@dataclass(frozen=True)
class Rule:
    label: str
    phrases: tuple[str, ...]
    needles: tuple[str, ...]
    exclusions: tuple[str, ...] = ()


RULES = (
    Rule('funding', ('funding', 'fundraise', 'fundraising', 'financing', 'credit facility', 'credit facilities',
                     'raises [$€£¥][0-9]*', 'raised [$€£¥][0-9]*', 'secures [$€£¥][0-9]*'), ('fund', 'financ', 'rais', 'secures', 'credit')),
    Rule('earnings', ('earnings', 'financial results', 'quarterly results', 'annual results'), ('earnings', 'results')),
    Rule('acquisition', ('acquisition', 'acquisitions', 'acquires', 'to acquire', 'acquired by'),
         ('acqui',),
         ('data acquisition', 'knowledge acquisition', 'skill acquisition', 'skills acquisition',
          'language acquisition', 'image acquisition', 'signal acquisition', 'customer acquisition',
          'talent acquisition')),
    Rule('investment', ('ownership stake', 'equity stake',
                        'invests [$€£¥][0-9]*', 'invested [$€£¥][0-9]*'), ('invest', 'stake')),
)

ARTICLE_VERSION = '1'
LABELS = frozenset(rule.label for rule in RULES)
_ARTICLE_PATHS = {'mistral.ai': '/news/', 'cohere.com': '/blog/'}


def article_url(value):
    """Exact public publisher routes, not arbitrary feed-supplied destinations."""
    if (not isinstance(value, str) or len(value) > 2048 or not value.isascii()
            or any(ord(char) <= 32 or ord(char) >= 127 for char in value)):
        return ''
    try:
        parsed = urlsplit(value)
        prefix = _ARTICLE_PATHS.get(parsed.hostname, '')
        if (parsed.scheme != 'https' or not prefix or parsed.netloc != parsed.hostname
                or parsed.query or not re.fullmatch(re.escape(prefix) + r'[a-zA-Z0-9_-]+/?', parsed.path)):
            return ''
    except ValueError:
        return ''
    return parsed._replace(fragment='').geturl()


def article_identity(item):
    return hashlib.sha256(str(item.get('title', '')).encode('utf-8', errors='surrogatepass')).hexdigest()


def article_claim(raw, url, title):
    """Validate a bounded observation against its public article identity."""
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        return None
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if (not isinstance(value, dict) or set(value).difference({'observed'}) != {'version', 'url', 'title', 'label'}
            or value['version'] != ARTICLE_VERSION or not isinstance(value['label'], str)
            or value['label'] not in LABELS | {''} or not url
            or value['url'] != url or value['title'] != title):
        return None
    if 'observed' in value:
        time = value['observed']
        if type(time) not in (float, int) or not 0 < time <= 253402300799 or not math.isfinite(time):
            return None
    return value


def _article_claim(item, field):
    raw = item.get(field, '')
    return article_claim(raw, article_url(item.get('url', '')), article_identity(item)) if raw else None


def article_match(item):
    """Accept only bounded, current hints bound to this exact title and URL."""
    value = article_evidence(item)
    return value['label'] if value else ''


def article_evidence(item):
    value = _article_claim(item, '_finance_article')
    return value if value and value['label'] else None


def article_no_match(item):
    value = _article_claim(item, '_finance_no_match')
    return value is not None and value['label'] == ''


def item_match(item):
    return headline_match(item.get('title', '')) or article_match(item)


def sql_item_match(title_column, article_column):
    # Both arguments are code-owned identifiers; original bodies are untouched.
    labels = ' '.join('WHEN ' + _literal(ARTICLE_VERSION + ':' + label) + ' THEN ' + _literal(label)
                      for label in sorted(LABELS))
    return (f'COALESCE(NULLIF({sql_match(title_column)},\'\'), '
            f"CASE {article_column} {labels} ELSE '' END)")

# fnmatch uses [!...] for negation; SQLite GLOB uses [^...]. Everything else
# in these fixed patterns has the same semantics. Compile only these rules.
_COMPILED = tuple((rule.label,
                   tuple(re.compile(translate(_word_pattern(word).replace('[^', '[!'))) for word in rule.phrases),
                   tuple(re.compile(translate(_word_pattern(word).replace('[^', '[!'))) for word in rule.exclusions))
                  for rule in RULES)

_CURRENCIES = '$€£¥'
_NUMBER_CHARS = '0123456789.,kmbtn'
_QUANTITY = re.compile(r'[0-9]+(?:[.,][0-9]+)*(?:k|m|b|t|bn|mn|tn)?\Z')
_MONEY_VERBS = {'funding': ('raises', 'raised', 'secures'), 'investment': ('invests', 'invested')}
_SUFFIX_VERB = {label: re.compile(r'(?<![a-z0-9])(?:' + '|'.join(verbs) + r') \Z')
                for label, verbs in _MONEY_VERBS.items()}
_CURRENCY_PARTS = re.compile(r'[$€£¥]')
_SUFFIX_GUARDS = {label: tuple('*[^a-z0-9]' + verb + ' [0-9]*[$€£¥]*' for verb in verbs)
                  for label, verbs in _MONEY_VERBS.items()}
_SUFFIX_COMPILED = {label: tuple(re.compile(translate(pattern.replace('[^', '[!'))) for pattern in patterns)
                    for label, patterns in _SUFFIX_GUARDS.items()}


def _suffix_amount(text, label):
    if not any(pattern.fullmatch(text) for pattern in _SUFFIX_COMPILED[label]):
        return False
    # Split at money symbols rather than repeatedly scanning word pairs. The
    # final part has no following symbol and cannot establish a money amount.
    for part in _CURRENCY_PARTS.split(text)[:-1]:
        prefix = part.rstrip(_NUMBER_CHARS)
        if _SUFFIX_VERB[label].search(prefix) and _QUANTITY.fullmatch(part[len(prefix):]):
            return True
    return False


def headline_match(title):
    # SQLite GLOB treats NUL as the end of text. Keep the fallback identical
    # even for malformed custom JSON headlines; do not inspect a hidden suffix.
    text = (' ' + title.casefold() + ' ').split('\x00', 1)[0]
    for label, patterns, exclusions in _COMPILED:
        matched = any(pattern.fullmatch(text) for pattern in patterns)
        if label in _MONEY_VERBS and not matched:
            matched = _suffix_amount(text, label)
        if matched and not any(pattern.fullmatch(text) for pattern in exclusions):
            return label
    return ''


def _literal(value):
    return "'" + value.replace("'", "''") + "'"


def _suffix_sql(column, verbs):
    # Quote headline data as JSON before splitting. Truncate at SQLite's visible
    # NUL boundary, exactly like headline_match. Only code-owned SQL is expanded.
    document = f'json_quote(substr({column},1,length({column})))'
    for symbol in _CURRENCIES:
        document = f"replace({document}, {_literal(symbol)}, '\",\"')"
    document = "'[' || " + document + " || ']'"
    prefix_match = ' OR '.join("(' ' || prefix) GLOB " + _literal('*[^a-z0-9]' + verb + ' ') for verb in verbs)
    return f'''EXISTS (
      WITH money_document AS MATERIALIZED (
        SELECT document,json_array_length(document)-1 AS last_part FROM (SELECT {document} AS document)
      ), parts AS (
        SELECT value AS part FROM money_document, json_each(document) WHERE key < last_part
      ), amounts AS (
        SELECT prefix,substr(part,length(prefix)+1) AS quantity FROM (
          SELECT part,rtrim(part,{_literal(_NUMBER_CHARS)}) AS prefix FROM parts)
      ), numbers AS (
        SELECT prefix,CASE WHEN substr(quantity,-2) IN ('bn','mn','tn') THEN substr(quantity,1,length(quantity)-2)
          WHEN substr(quantity,-1) IN ('k','m','b','t') THEN substr(quantity,1,length(quantity)-1)
          ELSE quantity END AS number FROM amounts)
      SELECT 1 FROM numbers WHERE CASE WHEN number GLOB '[0-9]*' AND number GLOB '*[0-9]'
        AND number NOT GLOB '*[^0-9.,]*' AND number NOT GLOB '*[.,][.,]*'
        THEN ({prefix_match}) ELSE 0 END
    )'''


def sql_match(column):
    """Native CASE expression for an internal, already casefolded column.

    The caller supplies a code-owned SQL identifier, never user input. All
    patterns/labels below are fixed literals, not configuration or headlines.
    """
    def matches(phrases):
        return '(' + ' OR '.join("(' ' || " + column + " || ' ') GLOB " + _literal(_word_pattern(word))
                                for word in phrases) + ')'

    clauses = []
    for rule in RULES:
        condition = matches(rule.phrases)
        if rule.label in _MONEY_VERBS:
            visible = "(' ' || substr(" + column + ',1,length(' + column + ')))'
            suffix_guard = ' OR '.join(visible + ' GLOB ' + _literal(pattern) for pattern in _SUFFIX_GUARDS[rule.label])
            # Keep the common fixed-word/prefix path cheap; only a plausible
            # trailing-currency event enters the statement-local segment parser.
            condition = f'(CASE WHEN {condition} THEN 1 WHEN {suffix_guard} THEN {_suffix_sql(column, _MONEY_VERBS[rule.label])} ELSE 0 END)'
        if rule.exclusions:
            condition += ' AND NOT ' + matches(rule.exclusions)
        # Most AI headlines are technical. CASE guarantees the cheap substring
        # rejection runs before allocating padded strings/evaluating globs.
        # The guard never establishes a match: the complete rules still decide.
        guard = ' OR '.join('instr(' + column + ', ' + _literal(needle) + ') > 0' for needle in rule.needles)
        clauses.append('WHEN CASE WHEN ' + guard + ' THEN ' + condition + ' ELSE 0 END THEN ' + _literal(rule.label))
    return 'CASE ' + ' '.join(clauses) + " ELSE '' END"
