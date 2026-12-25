"""Derived duplicate keys; destinations and publisher identities stay intact."""
import hashlib
import re


def review_digest(item):
    digest = item.get('_note_digest', '')
    return digest if (item.get('_kind') == 'release-note' and isinstance(digest, str)
                      and re.fullmatch(r'[0-9a-f]{64}', digest)) else ''


def feed_entry_key(item):
    entry = item.get('_feed_entry_key', '')
    if (item.get('_kind') == 'feed' and isinstance(entry, str) and len(entry) == 64
            and re.fullmatch(r'[0-9a-f]{64}', entry)):
        return entry
    return ''


def group_key(item, canonical):
    if entry := feed_entry_key(item):
        if not isinstance(canonical, str) or not canonical:
            return ''
        # Opaque, feed/page-scoped publisher ID, not a URL to open or fetch. Keep
        # fixed-size queue packets and preserve the real destination verbatim.
        return 'entry:' + entry
    digest = review_digest(item)
    if not digest and item.get('_kind') == 'release-note':
        return ''  # Unknown revisions cannot certify another note as reviewed.
    if isinstance(canonical, str) and canonical and digest:
        # Keep indexed/page-packet keys fixed size even for a long section URL.
        # The real destination remains in metadata and BodyReference.story_url.
        return 'note:' + hashlib.sha256((canonical + '\0' + digest).encode()).hexdigest()
    return canonical
