"""Opt-in scalar cursor timings for generated workload member loads only.

Never log SQL, parameters, rows or exceptions. The caller's timer retains only
bounded scalar work samples. These wrappers add measurement overhead; they are
not installed by the dashboard or ordinary workload runs.
"""
import functools
import threading


class _Cursor:
    def __init__(self,cursor,times):
        self._cursor=cursor
        self._next=times.wrap('member_sql_step',cursor.__next__)
        self._one=times.wrap('member_sql_fetchone',cursor.fetchone)
        self._many=times.wrap('member_sql_fetchmany',cursor.fetchmany)
        self._all=times.wrap('member_sql_fetchall',cursor.fetchall)

    def __getattr__(self,name):return getattr(self._cursor,name)
    def __iter__(self):return self
    def __next__(self):return self._next()
    def fetchone(self,*args,**kwargs):return self._one(*args,**kwargs)
    def fetchmany(self,*args,**kwargs):return self._many(*args,**kwargs)
    def fetchall(self,*args,**kwargs):return self._all(*args,**kwargs)


class _Connection:
    def __init__(self,connection,times):
        self._connection,self._times=connection,times
        self._execute=times.wrap('member_sql_execute',connection.execute)

    def __getattr__(self,name):return getattr(self._connection,name)

    def execute(self,*args,**kwargs):
        return _Cursor(self._execute(*args,**kwargs),self._times)


def member_load(times,function):
    """Wrap only the creating UI thread, restoring its exact connection always."""
    measured=times.wrap('page_members',function)
    @functools.wraps(function)
    def load(store,*args,**kwargs):
        if not times.recording or threading.get_ident()!=times.owner:
            return function(store,*args,**kwargs)
        original=store.connection
        store.connection=_Connection(original,times)
        try:
            return measured(store,*args,**kwargs)
        finally:
            store.connection=original
    return load
