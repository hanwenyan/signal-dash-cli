"""Conservative HTTP destination identities, never redirect or fetch targets.

Preserve unknown query syntax and resource distinctions. The small tracking
allowlist is an application policy, not a claim of general URI equivalence.
"""
import re
from urllib.parse import unquote_to_bytes, urlsplit, urlunsplit


TRACKING_KEYS = frozenset(('fbclid', 'gclid', 'mc_cid', 'mc_eid'))
PLATFORMS = ('reddit.com', 'techmeme.com')


def parts(url):
    if not isinstance(url, str) or not url or '\\' in url or any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return None
        parsed.port  # Validate malformed/out-of-range ports without guessing.
    except ValueError:
        return None
    return parsed


def platform(url):
    parsed = parts(url)
    host = parsed.hostname if parsed else ''
    return next((domain for domain in PLATFORMS if host == domain or host.endswith('.' + domain)), '')


def tracking(component):
    # A semicolon can carry application-specific subparameters. Do not drop
    # that whole segment based only on its first apparent key.
    if ';' in component:
        return False
    try:
        key = unquote_to_bytes(component.partition('=')[0].replace('+', ' ')).decode('ascii').lower()
    except UnicodeDecodeError:
        return False
    return re.fullmatch(r'utm_[a-z0-9_]+', key) is not None or key in TRACKING_KEYS


def canonical(url, *, kind='', release_scope=''):
    parsed = parts(url)
    if parsed is None:
        return ''
    if kind == 'release-note' and (release_scope == 'model' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,255}', parsed.fragment)):
        return ''
    host = parsed.hostname
    if ':' in host:
        host = '[' + host + ']'
    port = parsed.port
    if port is not None and port != {'http': 80, 'https': 443}[parsed.scheme]:
        host += ':' + str(port)
    has_query = '?' in url.partition('#')[0]
    components = [component for component in parsed.query.split('&') if not tracking(component)] if has_query else []
    query = '&'.join(components)
    result = urlunsplit((parsed.scheme, host, parsed.path or '/', query, ''))
    # urlunsplit removes undefined/empty distinctions. Keep deliberately empty
    # delimiters; only a query made solely of known tracking keys disappears.
    if not query and components:
        result += '?'
    if '#' in url:
        result += '#' + parsed.fragment
    return result
