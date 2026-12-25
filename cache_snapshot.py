"""Immutable, short-lived cache rows prepared without SQLite/terminal ownership.

Serialized originals retain complete content. Sequence access decodes on demand;
the cache writer uses originals directly without decoding article JSON. Optional
publisher/article-identity sidecars contain only immutable metadata addresses.
"""

from collections.abc import Sequence
from dataclasses import dataclass
import json
from typing import NamedTuple


class FeedIdentity(NamedTuple):
    legacy: str
    publisher: str
    origin: str
    page: str
    body_digest: str
    published: str | None
    empty_body_repair: bool = False
    variant: str = ''
    conflict: bool = False
    volatile_body: bool = False


class ArticleIdentity(NamedTuple):
    url: str
    title_digest: str


class PreparedRow(NamedTuple):
    identity: str
    data: str
    summary: str
    projection: tuple
    review_digest: str = ""
    feed: FeedIdentity | None = None
    article: ArticleIdentity | None = None


@dataclass(frozen=True, slots=True, weakref_slot=True)
class PreparedItems(Sequence):
    source_id: str
    rows: tuple[PreparedRow, ...]
    newest_at: float | None
    summary_version: int
    projection_version: int
    newest_published: str = ""
    oldest_at: float | None = None
    oldest_published: str = ""
    dated_count: int | None = None

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [json.loads(row.data) for row in self.rows[index]]
        return json.loads(self.rows[index].data)
