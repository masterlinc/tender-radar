"""进程内限流（单机试点足够；多副本需换共享存储）。"""
from __future__ import annotations

import threading
import time
from collections import deque

_LOCK = threading.Lock()
_HITS: dict[str, deque] = {}
_FAILS: dict[str, deque] = {}


def allow(key: str, limit: int, window: int) -> bool:
    now = time.time()
    with _LOCK:
        q = _HITS.setdefault(key, deque())
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


def fail(key: str, window: int = 900) -> int:
    now = time.time()
    with _LOCK:
        q = _FAILS.setdefault(key, deque())
        while q and now - q[0] > window:
            q.popleft()
        q.append(now)
        return len(q)


def blocked(key: str, limit: int = 5, window: int = 900) -> bool:
    now = time.time()
    with _LOCK:
        q = _FAILS.get(key)
        if not q:
            return False
        while q and now - q[0] > window:
            q.popleft()
        return len(q) >= limit


def clear(key: str) -> None:
    with _LOCK:
        _FAILS.pop(key, None)


def reset_all() -> None:
    with _LOCK:
        _HITS.clear()
        _FAILS.clear()
