"""Shared filesystem paths and cache helpers for Skill Dashboard."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from skilldash.cache_store import MtimeFileCache, atomic_append_line


def _default_port() -> int:
    raw = os.environ.get("SKILL_DASHBOARD_PORT", "").strip()
    if raw:
        try:
            val = int(raw)
            if 1 <= val <= 65535:
                return val
        except ValueError:
            pass
    return 3457


BASE_DIR = Path(__file__).resolve().parent.parent
PORT = _default_port()
STATE_DIR = BASE_DIR / ".data" / "state"
HTML_FILE = BASE_DIR / "index.html"
STATIC_DIR = BASE_DIR / "static"
CACHE_DIR = BASE_DIR / ".data" / "cache"
CONTENT_HASH_FILE = STATE_DIR / "content-hashes.json"
UPSTREAM_HASH_CACHE_FILE = STATE_DIR / "upstream-hash-cache.json"

_HISTORY_CACHE = MtimeFileCache()


def _cache_path(target_path):
    """Get cache file path for a target. Resolves ~ and relative paths first."""
    p = Path(target_path).expanduser().resolve()
    safe = re.sub(r'[^\w]', '_', str(p))
    return CACHE_DIR / f"{safe}.json"


def _load_history_file(path: Path) -> tuple[dict[str, Any], ...]:
    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if isinstance(rec, dict):
                        entries.append(rec)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return ()
    return tuple(entries)


def read_history_entries(hist_file: Path | str | None = None) -> tuple[dict[str, Any], ...]:
    """Read and parse history.jsonl with thread-safe (mtime_ns, size) caching."""
    target = Path(hist_file) if hist_file is not None else (STATE_DIR / "history.jsonl")
    result = _HISTORY_CACHE.get(target, _load_history_file, default=())
    return result if result is not None else ()


def append_history_entry(entry: dict[str, Any], hist_file: Path | str | None = None) -> None:
    """Thread-safely append one JSONL entry to history.jsonl and invalidate cache."""
    target = Path(hist_file) if hist_file is not None else (STATE_DIR / "history.jsonl")
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    atomic_append_line(target, line)
    _HISTORY_CACHE.invalidate(target)
