"""Shared thread-safe caching, singleflight deduplication, and atomic file I/O.

Zero-dependency stdlib primitives shared across discovery, inspectors, source_ops,
and HTTP route handlers:
  - atomic_write_bytes / atomic_write_text / atomic_write_json / atomic_append_line
  - SingleFlight: deduplicate concurrent expensive work by key
  - MtimeFileCache: (mtime_ns, size) validated thread-safe file cache
  - get_path_lock: per-path threading.Lock registry
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def get_path_lock(path: Path | str) -> threading.Lock:
    """Return a stable threading.Lock associated with a normalized file path."""
    try:
        key = str(Path(path).expanduser().resolve())
    except OSError:
        key = str(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def file_stat_sig(path: Path | str) -> tuple[int, int] | None:
    """Return (st_mtime_ns, st_size) for an existing file, or None if missing."""
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def atomic_write_bytes(path: Path | str, data: bytes, *, fsync: bool = True) -> Path:
    """Atomically write bytes to path using a same-directory temp file + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=str(target.parent),
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if fsync:
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def atomic_write_text(
    path: Path | str,
    text: str,
    *,
    encoding: str = "utf-8",
    fsync: bool = True,
) -> Path:
    """Atomically write UTF-8 text to path."""
    return atomic_write_bytes(path, text.encode(encoding), fsync=fsync)


def atomic_write_json(
    path: Path | str,
    payload: Any,
    *,
    indent: int | None = None,
    ensure_ascii: bool = False,
    fsync: bool = True,
) -> Path:
    """Atomically serialize payload as JSON and replace target path."""
    separators = (",", ":") if indent is None else None
    raw = json.dumps(
        payload,
        ensure_ascii=ensure_ascii,
        indent=indent,
        separators=separators,
    ).encode("utf-8")
    return atomic_write_bytes(path, raw, fsync=fsync)


def atomic_append_line(
    path: Path | str,
    line: str,
    *,
    lock: threading.Lock | None = None,
    encoding: str = "utf-8",
) -> Path:
    """Thread-safely append a single line (e.g. JSONL record) to path."""
    target = Path(path)
    guard = lock if lock is not None else get_path_lock(target)
    payload = line if line.endswith("\n") else line + "\n"
    raw = payload.encode(encoding)
    with guard:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "ab") as f:
            f.write(raw)
            f.flush()
    return target


class _FlightCall:
    __slots__ = ("event", "result", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None


class SingleFlight:
    """Deduplicate concurrent executions for the same key across threads.

    If thread A is already running ``fn()`` for ``key``, concurrent callers wait
    for thread A to finish and receive the same return value (or re-raise the
    same exception) without triggering duplicate work.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[Any, _FlightCall] = {}

    def is_in_flight(self, key: Any = "default") -> bool:
        with self._lock:
            return key in self._inflight

    def do(self, key: Any, fn: Callable[[], T]) -> T:
        with self._lock:
            call = self._inflight.get(key)
            if call is not None:
                is_owner = False
            else:
                call = _FlightCall()
                self._inflight[key] = call
                is_owner = True

        if not is_owner:
            call.event.wait()
            if call.error is not None:
                raise call.error
            return call.result

        try:
            call.result = fn()
            return call.result
        except BaseException as exc:
            call.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            call.event.set()


class MtimeFileCache:
    """Thread-safe file content cache invalidated by ``(st_mtime_ns, st_size)``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[tuple[int, int], Any]] = {}
        self._flight = SingleFlight()

    def get(
        self,
        path: Path | str,
        loader: Callable[[Path], T],
        *,
        default: Any = None,
    ) -> T:
        p = Path(path)
        key = str(p)
        sig = file_stat_sig(p)
        if sig is None:
            with self._lock:
                self._entries.pop(key, None)
            return default

        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached[0] == sig:
                return cached[1]

        def _load() -> Any:
            cur_sig = file_stat_sig(p)
            if cur_sig is None:
                with self._lock:
                    self._entries.pop(key, None)
                return default
            with self._lock:
                cur_cached = self._entries.get(key)
                if cur_cached is not None and cur_cached[0] == cur_sig:
                    return cur_cached[1]
            value = loader(p)
            with self._lock:
                self._entries[key] = (cur_sig, value)
            return value

        return self._flight.do(key, _load)

    def invalidate(self, path: Path | str | None = None) -> None:
        with self._lock:
            if path is None:
                self._entries.clear()
            else:
                self._entries.pop(str(Path(path)), None)
