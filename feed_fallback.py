"""Recognize documented same-origin Atom equivalents; no I/O or source writes.

Only FxEmbed's known public RSS paths qualify. Unknown hosts, credentials,
ports and fragments are not rewritten. Query bytes stay unchanged.
"""

import re
from urllib.parse import urlsplit, urlunsplit

VERSION = '1'
HOSTS = frozenset({'fxtwitter.com', 'fixupx.com'})
PATH = re.compile(r'/[A-Za-z0-9_]{1,15}/(feed|media)\.xml\Z')


def atom_url(url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ''
    if (parsed.scheme != 'https' or parsed.netloc not in HOSTS
            or parsed.fragment or not PATH.fullmatch(parsed.path)):
        return ''
    return urlunsplit((parsed.scheme, parsed.netloc,
                      parsed.path.removesuffix('.xml') + '.atom.xml', parsed.query, ''))
