"""One session-local hide receipt: exact row identities, never article bodies."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RestoredHide:
    count: int
    bookmark: dict
    sources: frozenset


class HideUndo:
    def __init__(self):
        self.targets = ()

    def clear(self):
        self.targets = ()

    def capture(self, connection, source_id, item, item_id):
        if item.get('_kind') == 'health':
            return ()
        members = item.get('_group_items')
        members = members if isinstance(members, list) else [item]
        targets = dict.fromkeys((member.get('_source_id', source_id),
                                 member.get('_item_id') or item_id(member.get('_source_id', source_id), member))
                                for member in members)
        # Read the actual previous flag, not a possibly older displayed copy.
        # Already-hidden and missing members must not be resurrected by Undo.
        return tuple(target for target in targets if connection.execute(
            'SELECT hidden FROM items WHERE source_id=? AND item_id=?', target).fetchone() == (0,))

    def remember(self, targets):
        # Publish only after the hide transaction succeeds. A failed/empty hide
        # keeps the preceding successful receipt available.
        if targets:
            self.targets = targets

    def restore(self, connection):
        restored = []
        with connection:
            for identity in self.targets:
                cursor = connection.execute(
                    'UPDATE items SET hidden=0 WHERE source_id=? AND item_id=? AND hidden=1', identity)
                try:
                    if cursor.rowcount:
                        restored.append(identity)
                finally:
                    cursor.close()
        # A failed transaction retains the receipt so the user can retry.
        self.clear()
        return RestoredHide(len(restored),
                            dict(zip(('_source_id', '_item_id'), restored[0])) if restored else {},
                            frozenset(identity[0] for identity in restored))
