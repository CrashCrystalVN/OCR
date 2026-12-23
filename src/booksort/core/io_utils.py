# -*- coding: utf-8 -*-
"""Tiện ích ghi tệp nguyên tử + khóa liên tiến trình (an toàn trên Windows)."""

import json
import os
import threading
import time
import logging
import weakref
from contextlib import contextmanager

_LOG = logging.getLogger(__name__)

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = weakref.WeakValueDictionary()
_LOCAL = threading.local()


def _thread_lock_for(abs_path: str) -> threading.RLock:
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(abs_path)
        if lk is None:
            lk = threading.RLock()
            _THREAD_LOCKS[abs_path] = lk
        return lk


@contextmanager
def file_lock(path: str, timeout: float = 10.0):
    """Khóa ghi độc quyền liên tiến trình cho tệp `path` (dùng tệp `.lock` bên cạnh)."""
    abs_path = os.path.abspath(str(path))
    parent = os.path.dirname(abs_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    lock_path = abs_path + ".lock"
    tlock = _thread_lock_for(abs_path)
    with tlock:
        held = getattr(_LOCAL, "held", None)
        if held is None:
            held = {}
            _LOCAL.held = held
        depth = held.get(abs_path, 0)
        fd = None
        if depth == 0:
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if os.name == "nt":
                    import msvcrt
                    deadline = time.monotonic() + max(0.1, float(timeout))
                    while True:
                        try:
                            os.lseek(fd, 0, os.SEEK_SET)
                            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                raise TimeoutError(f"Không lấy được khóa tệp: {lock_path}") from None
                            time.sleep(0.03)
                else:
                    import fcntl
                    deadline = time.monotonic() + max(0.1, float(timeout))
                    while True:
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            break
                        except BlockingIOError:
                            if time.monotonic() >= deadline:
                                raise TimeoutError(f"Không lấy được khóa tệp: {lock_path}") from None
                            time.sleep(0.03)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
        held[abs_path] = depth + 1
        try:
            yield
        finally:
            held[abs_path] = held.get(abs_path, 1) - 1
            if held[abs_path] <= 0:
                held.pop(abs_path, None)
                if fd is not None:
                    try:
                        if os.name == "nt":
                            import msvcrt
                            os.lseek(fd, 0, os.SEEK_SET)
                            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl
                            fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                    finally:
                        try:
                            os.close(fd)
                        except OSError:
                            pass


def atomic_write_json(
    path: str,
    data,
    *,
    indent=None,
    separators=None,
    ensure_ascii: bool = False,
    create_parent: bool = True,
    retries: int = 3,
) -> bool:
    """Ghi JSON nguyên tử kèm khóa liên tiến trình; os.replace() đảm bảo không đọc phải tệp dở."""
    abs_path = os.path.abspath(str(path))
    parent = os.path.dirname(abs_path)
    if parent and not os.path.isdir(parent):
        if not create_parent:
            return False
        try:
            os.makedirs(parent, exist_ok=True)
        except OSError:
            _LOG.debug("Không tạo được thư mục cho %s", abs_path, exc_info=True)
            return False

    tmp_path = f"{abs_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    dump_kwargs = {"ensure_ascii": ensure_ascii}
    if indent is not None:
        dump_kwargs["indent"] = indent
    if separators is not None:
        dump_kwargs["separators"] = separators

    try:
        with file_lock(abs_path):
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, **dump_kwargs)
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass

                attempts = max(1, int(retries))
                for attempt in range(attempts):
                    try:
                        os.replace(tmp_path, abs_path)
                        return True
                    except PermissionError:
                        if attempt + 1 >= attempts:
                            raise
                        time.sleep(0.03 * (attempt + 1))
                return True
            finally:
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
    except (OSError, TypeError, ValueError, TimeoutError):
        _LOG.debug("Không ghi được JSON nguyên tử: %s", abs_path, exc_info=True)
        return False
