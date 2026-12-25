"""Complete-record evidence for broken publisher IDs, not semantic event IDs."""
import hashlib
import json


FIELDS = ('title', 'url', 'published', 'author', 'categories', '_feed_image_key')


def publisher_keys(base_url, url, identity):
    """Fixed-size identity evidence, not a URL, fetch authority or grouping key."""
    page = url.split('#', 1)[0]
    return {'_feed_id_key': hashlib.sha256((page + '\0' + identity).encode()).hexdigest(),
            '_feed_origin_key': hashlib.sha256((base_url + '\0' + page + '\0' + identity).encode()).hexdigest()}


def evidence(item):
    return (*(item.get(field, '') for field in FIELDS), item.get('body', ''))


def content_key(publisher, item, digest=None):
    if digest is None:
        digest = hashlib.sha256(item.get('body', '').encode('utf-8', errors='surrogatepass')).hexdigest()
    fields = [publisher, *(item.get(field, '') for field in FIELDS), digest]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()


def entry_key(origin, variant):
    return hashlib.sha256((origin + '\0conflicting-feed-record\0' + variant).encode()).hexdigest()


def mark(item):
    variant = content_key(item['_feed_id_key'], item)
    item['_feed_variant_key'] = variant
    if item.get('url'):
        item['_feed_entry_key'] = entry_key(item['_feed_origin_key'], variant)
    else:
        item.pop('_feed_entry_key', None)
