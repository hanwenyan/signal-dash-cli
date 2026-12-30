"""Deterministic publication-date policy; preserve original supplied strings.

Explicit offsets represent real instants. Missing offsets use UTC as an ordering
convention, not a claim about publisher location. Day-only values retain day
precision and have an exclusive next-midnight upper bound for Today membership.
"""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re

DAY_SECONDS = 86400
_DAY = re.compile(r'\d{4}-\d{2}-\d{2}')
_MAIL = re.compile(r'(?:[A-Za-z]+,|\d{1,2} [A-Za-z]{3} \d{4} )')  # The weekday is optional.


def day_only(value):
    return isinstance(value,str) and _DAY.fullmatch(value) is not None


def seconds(value):
    if not isinstance(value,str) or not value:
        return None
    try:
        stamp = parsedate_to_datetime(value) if ',' in value or _MAIL.match(value) else datetime.fromisoformat(value.replace('Z','+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    except (TypeError,ValueError,OverflowError,OSError):
        return None


def until(value,stamp):
    return stamp + DAY_SECONDS if stamp is not None and day_only(value) else stamp


def in_today(value,stamp,cutoff):
    if stamp is None:
        return False
    return until(value,stamp) > cutoff if day_only(value) else stamp >= cutoff


def day_age(value,now):
    """Calendar-day labels, never inferred hours/minutes for a supplied day."""
    current = datetime.fromtimestamp(now,timezone.utc).date()
    published = datetime.fromisoformat(value).date()
    elapsed = max(0,(current-published).days)
    return 'now' if elapsed==0 else f'{elapsed}d'
