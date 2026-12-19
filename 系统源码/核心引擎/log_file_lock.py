"""Coordinate append, rotation and snapshots across desktop and web processes."""
from contextlib import contextmanager
import os
import errno
import threading
import time
import weakref

_locks = weakref.WeakValueDictionary()
_registry_lock = threading.Lock()
LOCK_WAIT_SECONDS = 3.0


class LogBusy(TimeoutError):
    """Another process or thread held the ledger longer than the wait budget."""


def append_line(path, payload):
    """A torn last line must not swallow the next complete JSON record."""
    with path.open("a+b") as handle:
        if handle.tell():
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                payload = b"\n" + payload
        handle.write(payload)


@contextmanager
def log_file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name("." + path.name + ".lock")
    with _registry_lock:
        local = _locks.setdefault(str(lock_path.resolve()).casefold() if os.name == "nt"
                                  else str(lock_path.resolve()), threading.Lock())
    deadline = time.monotonic()+LOCK_WAIT_SECONDS
    if not local.acquire(timeout=LOCK_WAIT_SECONDS):
        raise LogBusy("本地日志正在被其他任务使用")
    try:
        with lock_path.open("a+b") as handle:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                def acquire():
                    msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
                def release():
                    msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                def acquire():
                    fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
                def release():
                    fcntl.flock(handle,fcntl.LOCK_UN)
            while True:
                try:
                    acquire()
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES,errno.EAGAIN,errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise LogBusy("本地日志正由其他进程处理") from exc
                    time.sleep(0.03)
            try:
                yield
            finally:
                release()
    finally:
        local.release()
