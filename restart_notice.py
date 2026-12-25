"""Passive session staleness detection; metadata only, never hot reload.

One bounded stat pass every 30 seconds until a change is found. No contents,
credentials, directory scan, worker, cache, process control or filesystem write.
"""
from pathlib import Path
import sys
import time

CHECK_SECONDS=30
NOTICE='Restart required · q then relaunch'


def _signature(path):
    try:
        value=path.stat()
        return value.st_dev,value.st_ino,value.st_size,value.st_mtime_ns
    except OSError:
        return None  # Removal/unavailability after a readable baseline is a change.


class RestartNotice:
    def __init__(self,paths,*,interval=CHECK_SECONDS,now=None):
        self.paths=tuple(dict.fromkeys(Path(path).absolute() for path in paths))
        self.baseline=tuple(_signature(path) for path in self.paths)
        self.interval=interval
        self.next_check=(time.monotonic() if now is None else now)+interval
        self.message=''

    @classmethod
    def for_session(cls,root,config=None):
        root=Path(root).resolve()
        paths=[]
        for module in tuple(sys.modules.values()):
            value=getattr(module,'__file__',None)
            if isinstance(value,str) and value.endswith('.py'):
                path=Path(value).absolute()
                try:
                    in_project=path.parent.resolve()==root
                except (OSError,RuntimeError):
                    in_project=False
                if in_project:
                    paths.append(path)
        # The shared catalogue supplies grouping even with private/CLI sources.
        paths.append(root/'dashboard.toml')
        if config is not None:
            paths.append(Path(config))
        return cls(paths)

    def poll(self,now=None):
        if self.message:
            return False  # Sticky notice; no more filesystem work this session.
        now=time.monotonic() if now is None else now
        if now<self.next_check:
            return False
        self.next_check=now+self.interval
        if any(_signature(path)!=before for path,before in zip(self.paths,self.baseline)):
            self.message=NOTICE
            return True
        return False
