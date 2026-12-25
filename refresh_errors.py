"""Safe source-cache failure hints; never echo row data, URLs or credentials."""
import sqlite3


def cache_error_message(error: Exception, *, retry: str = 'r Retry.') -> str:
    if isinstance(error, sqlite3.Error):
        code = getattr(error, 'sqlite_errorcode', 0)
        code = code & 255 if isinstance(code, int) else 0
        if code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            return f'Cache is busy; previous content retained. {retry}'
        if code == sqlite3.SQLITE_READONLY:
            return f'Cache is read-only; check cache permissions. {retry}'
        if code == sqlite3.SQLITE_FULL:
            return f'Cache storage is full; free disk space. {retry}'
        if code == sqlite3.SQLITE_IOERR:
            return f'Cache storage write failed; check disk and permissions. {retry}'
        return f'Cache update failed; previous content retained. {retry}'
    if isinstance(error, (TypeError, ValueError)):
        return 'Refresh snapshot is invalid or changed during collection; r Reload.'
    return f'Cache access failed; check disk and permissions. {retry}'
