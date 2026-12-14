#!/usr/bin/env python3
"""Skill Dashboard — 零依赖本地 WebUI，可视化管理 AI skill 文件。

HTTP 入口与基础设施:路由表分发、CSRF、静态文件、JSON 响应、运行态缓存。
各 domain 的 handler 在 skilldash/routes/*(DashboardHandler 多继承);
GitHub 业务在 skilldash/source_ops;扫描/治理在 skilldash 子模块。
"""

import argparse
import errno
import gzip
import hashlib
import json
import re
import signal
import sys
import threading
import time
import urllib.parse
import webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from skilldash.cache_store import MtimeFileCache, SingleFlight, atomic_write_json, get_path_lock
from skilldash.paths import (
    CACHE_DIR,
    HTML_FILE,
    PORT,
    STATE_DIR,
    STATIC_DIR,
    append_history_entry,
)
from skilldash.routes.cleanup import CleanupRoutes, invalidate_cleanup_plan_cache
from skilldash.routes.scan import ScanRoutes
from skilldash.routes.skill import SkillRoutes
from skilldash.routes.source import SourceRoutes
from skilldash.routes.system import SystemRoutes

MAX_JSON_BODY_BYTES = 10 * 1024 * 1024  # 10 MB request body cap
GZIP_MIN_BYTES = 512
_COMPRESSIBLE_PREFIXES = (
    "text/",
    "application/json",
    "application/javascript",
    "image/svg+xml",
)

# ── 运行态缓存(/api/targets & /api/source-aggregations 缓存)──
_CACHE_TTL_SECONDS = 180
_TARGETS_SNAPSHOT_SCHEMA = 1
_TARGETS_SNAPSHOT_NAME = "targets-snapshot.json"
_TARGETS_LOCK = threading.Lock()
_TARGETS_FLIGHT = SingleFlight()
_TARGETS_BG_LOCK = threading.Lock()
_TARGETS_BG_IN_FLIGHT = False
_targets_cache = None  # {"base": dict, "rendered": {variant_key: (raw, gz, etag)}}
_targets_cache_ts = 0.0

_SOURCE_AGG_SNAPSHOT_SCHEMA = 1
_SOURCE_AGG_SNAPSHOT_NAME = "source-aggregations-snapshot.json"
_SOURCE_AGG_LOCK = threading.Lock()
_SOURCE_AGG_FLIGHT = SingleFlight()
_SOURCE_AGG_BG_LOCK = threading.Lock()
_SOURCE_AGG_BG_IN_FLIGHT = False
_source_aggregations_cache = None  # {"data": dict, "raw": bytes, "gz": bytes|None, "etag": str}
_source_aggregations_cache_ts = 0.0

_STATIC_FILE_CACHE = MtimeFileCache()


class _PayloadTooLargeError(Exception):
    """Raised when an HTTP request body exceeds MAX_JSON_BODY_BYTES."""


def _make_etag(raw: bytes) -> str:
    digest = hashlib.blake2b(raw, digest_size=8).hexdigest()
    return f'"{digest}"'


def _encode_json_bytes(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _compress_if_worth(raw: bytes, content_type: str = "application/json") -> bytes | None:
    if len(raw) < GZIP_MIN_BYTES:
        return None
    if not any(content_type.startswith(p) for p in _COMPRESSIBLE_PREFIXES):
        return None
    return gzip.compress(raw, compresslevel=6)


def _etag_matches(header_value: str, etag: str) -> bool:
    if not header_value or not etag:
        return False
    target = etag.strip()
    if target.startswith("W/"):
        target = target[2:].strip()
    for part in header_value.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == target:
            return True
    return False


class DashboardServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with clean shutdown and fast socket reuse."""

    allow_reuse_address = True
    daemon_threads = True


class DashboardHandler(SkillRoutes, SourceRoutes, CleanupRoutes, ScanRoutes, SystemRoutes, BaseHTTPRequestHandler):
    """Serve index.html and API endpoints."""

    def _active_port(self) -> int:
        srv = getattr(self, "server", None)
        if srv is not None and getattr(srv, "server_port", None):
            return int(srv.server_port)
        return int(PORT)

    def _read_json(self):
        """Read and parse JSON body from request. Returns dict or None.

        Raises _PayloadTooLargeError (handled as HTTP 413 in _dispatch) when
        Content-Length exceeds MAX_JSON_BODY_BYTES.
        """
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            return None
        if length < 0:
            return None
        if length > MAX_JSON_BODY_BYTES:
            raise _PayloadTooLargeError(f"Content-Length {length} exceeds {MAX_JSON_BODY_BYTES}")
        try:
            body = self.rfile.read(length).decode("utf-8") if length else "{}"
            return json.loads(body)
        except Exception:
            return None

    @staticmethod
    def _path_part(path, index):
        parts = path.split("/")
        if len(parts) <= index:
            return ""
        return urllib.parse.unquote(parts[index])

    @staticmethod
    def _validate_skill_name(name):
        """Sanitize skill name from URL. Rejects path traversal attempts."""
        if not name or '..' in name or '/' in name or '\\' in name:
            return None
        if name.startswith('.') or name.startswith('-'):
            return None
        # Allow chars observed in skill directory names while blocking paths.
        if not re.match(r'^[a-zA-Z0-9._@+\-()]+$', name):
            return None
        return name

    def _check_csrf(self):
        """Reject cross-origin write requests. Returns True if safe."""
        origin = self.headers.get("Origin", "")
        referer = self.headers.get("Referer", "")
        # Allow requests with no Origin/Referer (curl, CLI tools, direct browser nav)
        if not origin and not referer:
            return True
        port = self._active_port()
        # Check Origin first (preferred)
        if origin:
            allowed = (f"http://127.0.0.1:{port}", f"http://localhost:{port}")
            return origin in allowed
        # Fallback to Referer
        if referer:
            parsed = urlparse(referer)
            return parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == port
        return True

    def _csrf_reject(self):
        """Send a 403 CSRF rejection response."""
        self._json_response({"error": "CSRF check failed — cross-origin request rejected"}, status=403)

    # ── 路由表:(method, rule) → (handler, param) ──
    # rule 为 str:精确匹配;为 (prefix, suffix):前缀+后缀,suffix="" 表示纯前缀
    # param: None=无参;"name"=解析路径第3段为 skill 名并校验;"path"=传完整 path
    _ROUTES_EXACT = {
        ("GET", "/"):                           ("_serve_index", None),
        ("GET", "/index.html"):                 ("_serve_index", None),
        ("GET", "/api/history"):                ("_serve_history", None),
        ("GET", "/api/targets"):                ("_list_targets", None),
        ("GET", "/api/source-aggregations"):    ("_source_aggregations", None),
        ("GET", "/api/cleanup-plan"):           ("_cleanup_plan", None),
        ("GET", "/api/cleanup-execution-plan"): ("_cleanup_execution_plan", None),
        ("GET", "/api/fast-scan"):              ("_fast_scan", None),
        ("GET", "/api/operation-stats"):        ("_serve_operation_stats", None),
        ("GET", "/api/governance-stats"):       ("_serve_governance_stats", None),
        ("GET", "/api/openapi"):                ("_openapi", None),
        ("GET", "/api/understand"):             ("_serve_understanding", None),
        ("GET", "/api/source/skills"):          ("_list_source_skills", None),
        ("GET", "/api/search-skills"):          ("_search_skills", None),
        ("GET", "/api/recent-skills"):          ("_recent_skills", None),
        ("GET", "/api/custom-sources"):         ("_get_custom_sources", None),
        ("GET", "/api/global-stats"):           ("_global_stats", None),
        ("GET", "/api/installed-plugins"):      ("_installed_plugins_api", None),
        ("GET", "/api/mcp-inventory"):          ("_mcp_inventory_api", None),
        ("GET", "/api/scan-result"):            ("_scan_result", None),
        ("GET", "/api/trash"):                  ("_list_trash", None),
        ("GET", "/api/trash/stats"):            ("_trash_stats", None),
        ("GET", "/api/open"):                   ("_open_in_finder", None),
        ("GET", "/api/preview"):                ("_preview_route", None),
        ("POST", "/api/target"):                ("_set_target", None),
        ("POST", "/api/scan-run"):              ("_run_scan", None),
        ("POST", "/api/upstream-cache/clear"):  ("_clear_upstream_cache", None),
        ("POST", "/api/upstream/batch-update"): ("_update_upstream_batch", None),
        ("POST", "/api/cleanup-execute"):       ("_cleanup_execute", None),
        ("POST", "/api/steal"):                 ("_steal_skill", None),
        ("POST", "/api/steal-npx"):             ("_steal_npx", None),
        ("POST", "/api/code-search"):           ("_code_search", None),
        ("POST", "/api/search-source"):         ("_search_source", None),
        ("POST", "/api/probe-source"):          ("_probe_source", None),
        ("POST", "/api/attach-source"):         ("_attach_source", None),
        ("POST", "/api/copy-skill"):            ("_copy_skill", None),
        ("POST", "/api/skill/export-batch"):    ("_export_batch", None),
        ("POST", "/api/install/import"):        ("_import_skill_zip", None),
        ("POST", "/api/custom-sources"):        ("_add_custom_source", None),
        ("DELETE", "/api/custom-sources"):      ("_remove_custom_source", None),
        ("DELETE", "/api/trash"):               ("_empty_trash", None),
    }

    _ROUTES_PREFIX = [
        # (method, prefix, suffix, handler, param)  suffix="" 表示纯前缀
        ("GET", "/static/", "", "_serve_static", "path"),
        ("GET", "/api/skill/", "/content", "_serve_skill_content", "name"),
        ("GET", "/api/skill/", "/export", "_export_skill", "name"),
        ("GET", "/api/skill/", "/upstream", "_check_skill_upstream", "name"),
        ("POST", "/api/trash/", "/restore", "_restore_trash", "path"),
        ("POST", "/api/skill/", "/rehash", "_rehash_skill", "name"),
        ("DELETE", "/api/skill/", "", "_delete_skill", "name"),
        ("DELETE", "/api/trash/", "", "_delete_trash", "path"),
        ("PATCH", "/api/skill/", "/update", "_update_upstream", "name"),
        ("PATCH", "/api/skill/", "/fix", "_fix_skill", "name"),
    ]

    def _dispatch(self, method):
        """路由分发:先查精确表,再遍历前缀表。"""
        path = urlparse(self.path).path
        try:
            route = self._ROUTES_EXACT.get((method, path))
            if route:
                self._invoke(route[0], route[1], path)
                return
            for m, prefix, suffix, handler_name, param in self._ROUTES_PREFIX:
                if m != method or not path.startswith(prefix):
                    continue
                if suffix and not path.endswith(suffix):
                    continue
                self._invoke(handler_name, param, path)
                return
            self.send_error(404)
        except _PayloadTooLargeError:
            self._json_response(
                {"error": f"Request body too large (max {MAX_JSON_BODY_BYTES} bytes)"},
                status=413,
            )

    def _invoke(self, handler_name, param, path):
        """按 param 约定调用 handler。"""
        handler = getattr(self, handler_name)
        if param is None:
            handler()
        elif param == "name":
            name = self._validate_skill_name(self._path_part(path, 3))
            if not name:
                self.send_error(400, "Invalid skill name")
                return
            handler(name)
        else:  # "path"
            handler(path)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        if not self._check_csrf():
            self._csrf_reject()
            return
        self._dispatch("POST")

    def do_DELETE(self):
        if not self._check_csrf():
            self._csrf_reject()
            return
        self._dispatch("DELETE")

    def _client_accepts_gzip(self) -> bool:
        ae = self.headers.get("Accept-Encoding", "") if getattr(self, "headers", None) else ""
        return "gzip" in ae.lower()

    def _send_bytes_response(
        self,
        raw: bytes,
        *,
        content_type: str,
        status: int = 200,
        gzip_bytes: bytes | None = None,
        etag: str | None = None,
        cache_control: str | None = None,
        cors: bool = False,
        enable_etag: bool = True,
    ):
        """Send a byte response with optional ETag/304 and gzip compression."""
        computed_etag = etag if etag is not None else (_make_etag(raw) if (enable_etag and status == 200) else None)
        if computed_etag and status == 200 and getattr(self, "command", "GET") in ("GET", "HEAD"):
            inm = self.headers.get("If-None-Match", "") if getattr(self, "headers", None) else ""
            if _etag_matches(inm, computed_etag):
                try:
                    self.send_response(304)
                    self.send_header("ETag", computed_etag)
                    if cache_control:
                        self.send_header("Cache-Control", cache_control)
                    self.send_header("Vary", "Accept-Encoding")
                    if cors:
                        self._allow_origin_header()
                    self.end_headers()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return

        compressible = any(content_type.startswith(p) for p in _COMPRESSIBLE_PREFIXES)
        use_gzip = compressible and len(raw) >= GZIP_MIN_BYTES and self._client_accepts_gzip()
        payload = raw
        if use_gzip:
            payload = gzip_bytes if gzip_bytes is not None else gzip.compress(raw, compresslevel=6)

        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
            if compressible:
                self.send_header("Vary", "Accept-Encoding")
            if computed_etag:
                self.send_header("ETag", computed_etag)
            if cache_control:
                self.send_header("Cache-Control", cache_control)
            if cors:
                self._allow_origin_header()
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ── 路由 handler 包装(从原 do_ 内联业务抽离)──
    def _serve_index(self):
        """Serve index.html,给 /static/*.js|*.css 注入 ?v=<mtime> 做 cache-busting。

        文件一改 mtime 变 → URL 变 → 浏览器强制重下。_dispatch 已用
        urlparse 剥 query,_serve_static 收到的 path 不含 ?v=,不受影响。
        """
        try:
            html = HTML_FILE.read_text("utf-8")
            def _add_v(m):
                rel = m.group(1)
                try:
                    v = str(int((STATIC_DIR / rel).stat().st_mtime))
                except Exception:
                    v = "0"
                return f"/static/{rel}?v={v}"
            html = re.sub(r"/static/([\w./-]+\.(?:js|css))", _add_v, html)
            data = html.encode("utf-8")
            self._send_bytes_response(
                data,
                content_type="text/html; charset=utf-8",
                cache_control="no-cache",
            )
        except FileNotFoundError:
            self.send_error(404, "index.html not found")

    # ── API implementations ──

    def _serve_file(self, filepath, content_type, cache_control="no-cache"):
        def _loader(p: Path):
            raw = p.read_bytes()
            return (raw, _compress_if_worth(raw, content_type), _make_etag(raw))

        cached = _STATIC_FILE_CACHE.get(filepath, _loader, default=None)
        if cached is None:
            self.send_error(404, f"File not found: {filepath}")
            return
        raw, gz, etag = cached
        self._send_bytes_response(
            raw,
            content_type=content_type,
            gzip_bytes=gz,
            etag=etag,
            cache_control=cache_control,
        )

    def _serve_static(self, path):
        """Serve static frontend assets without exposing arbitrary files."""
        rel = path.removeprefix("/static/").lstrip("/")
        if not rel or ".." in rel or rel.startswith("."):
            self.send_error(404)
            return
        filepath = (STATIC_DIR / rel).resolve()
        try:
            if not filepath.is_relative_to(STATIC_DIR.resolve()):
                self.send_error(404)
                return
        except Exception:
            self.send_error(404)
            return
        suffix = filepath.suffix.lower()
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".svg": "image/svg+xml",
        }.get(suffix, "application/octet-stream")
        query = parse_qs(urlparse(self.path).query)
        has_version = bool(query.get("v", [""])[0])
        cache_control = "public, max-age=31536000, immutable" if has_version else "no-cache"
        self._serve_file(filepath, content_type, cache_control=cache_control)

    def _serve_json(self, filepath):
        try:
            raw = filepath.read_bytes()
            self._send_bytes_response(
                raw,
                content_type="application/json; charset=utf-8",
                cors=True,
                cache_control="no-cache",
            )
        except FileNotFoundError:
            self._json_response(
                {"error": "state file not found, switch target to generate data"},
                status=200,
            )

    def _log_history(self, op, paths=None, count=0, source="", status="ok", detail=None):
        """Append one operation entry to history.jsonl (thread-safe)."""
        try:
            hist_file = STATE_DIR / "history.jsonl"
            home = str(Path.home())
            rel_paths = []
            for p in (paths or []):
                s = str(p)
                if s.startswith(home):
                    s = "~" + s[len(home):]
                rel_paths.append(s)
            entry = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "op": op,
                "source": source,
                "status": status,
                "count": count,
                "paths": rel_paths[:50],
                "detail": detail or {},
            }
            append_history_entry(entry, hist_file)
        except Exception:
            pass

    # ── Runtime Caches (Thread-Safe + SingleFlight + Pre-Serialized Bytes + SWR Disk Snapshot) ──

    @staticmethod
    def _targets_snapshot_path() -> Path:
        return CACHE_DIR / _TARGETS_SNAPSHOT_NAME

    @classmethod
    def _load_targets_disk_snapshot(cls) -> dict | None:
        """Load persisted /api/targets base snapshot if schema & home match."""
        snap_path = cls._targets_snapshot_path()
        try:
            if not snap_path.is_file():
                return None
            payload = json.loads(snap_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return None
            if payload.get("schema") != _TARGETS_SNAPSHOT_SCHEMA:
                return None
            if payload.get("home") != str(Path.home().resolve()):
                return None
            base = payload.get("base")
            if not isinstance(base, dict) or not isinstance(base.get("targets"), list):
                return None
            return base
        except Exception:
            return None

    @classmethod
    def _save_targets_disk_snapshot(cls, base: dict) -> None:
        """Atomically persist /api/targets base snapshot for fast cold-restart SWR."""
        snap_path = cls._targets_snapshot_path()
        payload = {
            "schema": _TARGETS_SNAPSHOT_SCHEMA,
            "home": str(Path.home().resolve()),
            "ts": time.time(),
            "base": base,
        }
        try:
            with get_path_lock(snap_path):
                atomic_write_json(snap_path, payload, fsync=False)
        except Exception:
            pass

    @classmethod
    def _schedule_targets_bg_refresh(cls, compute_fn) -> bool:
        """Kick off a singleflight-guarded background daemon refresh of targets."""
        global _TARGETS_BG_IN_FLIGHT
        with _TARGETS_BG_LOCK:
            if _TARGETS_BG_IN_FLIGHT:
                return False
            _TARGETS_BG_IN_FLIGHT = True

        def _worker():
            global _TARGETS_BG_IN_FLIGHT, _targets_cache, _targets_cache_ts
            try:
                base = _TARGETS_FLIGHT.do("targets:bg", compute_fn)
                entry = {"base": base, "rendered": {}}
                with _TARGETS_LOCK:
                    _targets_cache = entry
                    _targets_cache_ts = time.time()
                cls._save_targets_disk_snapshot(base)
            except Exception:
                pass
            finally:
                with _TARGETS_BG_LOCK:
                    _TARGETS_BG_IN_FLIGHT = False

        threading.Thread(target=_worker, name="targets-swr-refresh", daemon=True).start()
        return True

    def _targets_cache_get_or_compute(self, force_refresh=False, compute_fn=None):
        """Thread-safe + singleflight + SWR disk-snapshot getter for base targets."""
        global _targets_cache, _targets_cache_ts
        now = time.time()
        if not force_refresh:
            with _TARGETS_LOCK:
                if _targets_cache is not None and (now - _targets_cache_ts) < _CACHE_TTL_SECONDS:
                    return _targets_cache

            # Cold memory cache: try persisted SWR disk snapshot (<5ms) + background refresh
            snap_base = self._load_targets_disk_snapshot()
            if snap_base is not None:
                entry = {"base": snap_base, "rendered": {}}
                with _TARGETS_LOCK:
                    if _targets_cache is None or (time.time() - _targets_cache_ts) >= _CACHE_TTL_SECONDS:
                        _targets_cache = entry
                        _targets_cache_ts = time.time()
                    else:
                        entry = _targets_cache
                if compute_fn is not None:
                    self._schedule_targets_bg_refresh(compute_fn)
                return entry

        if compute_fn is None:
            return None

        def _build():
            global _targets_cache, _targets_cache_ts
            if not force_refresh:
                with _TARGETS_LOCK:
                    if _targets_cache is not None and (time.time() - _targets_cache_ts) < _CACHE_TTL_SECONDS:
                        return _targets_cache
            base = compute_fn()
            entry = {"base": base, "rendered": {}}
            with _TARGETS_LOCK:
                _targets_cache = entry
                _targets_cache_ts = time.time()
            self._save_targets_disk_snapshot(base)
            return entry

        flight_key = "targets:refresh" if force_refresh else "targets:default"
        return _TARGETS_FLIGHT.do(flight_key, _build)

    def _targets_cache_get_rendered(self, entry, variant_key, render_fn):
        """Return pre-serialized (raw_bytes, gz_bytes, etag) for a targets variant."""
        with _TARGETS_LOCK:
            cached = entry["rendered"].get(variant_key)
            if cached is not None:
                return cached
        payload = render_fn()
        raw = _encode_json_bytes(payload)
        gz = _compress_if_worth(raw, "application/json; charset=utf-8")
        etag = _make_etag(raw)
        rendered = (raw, gz, etag)
        with _TARGETS_LOCK:
            # Cap variant map so arbitrary query params can't grow memory unboundedly
            if len(entry["rendered"]) >= 16:
                entry["rendered"].clear()
            entry["rendered"][variant_key] = rendered
        return rendered

    def _targets_cache_hit(self, force_refresh=False):
        """Backward-compatible helper returning cached base dict if valid, else None."""
        global _targets_cache, _targets_cache_ts
        if force_refresh:
            return None
        with _TARGETS_LOCK:
            if _targets_cache is not None and (time.time() - _targets_cache_ts) < _CACHE_TTL_SECONDS:
                return _targets_cache["base"]
        return None

    def _targets_cache_store(self, data):
        global _targets_cache, _targets_cache_ts
        with _TARGETS_LOCK:
            _targets_cache = {"base": data, "rendered": {}}
            _targets_cache_ts = time.time()

    @staticmethod
    def _source_agg_snapshot_path() -> Path:
        return CACHE_DIR / _SOURCE_AGG_SNAPSHOT_NAME

    @classmethod
    def _load_source_agg_disk_snapshot(cls) -> dict | None:
        """Load persisted /api/source-aggregations snapshot if schema & home match."""
        snap_path = cls._source_agg_snapshot_path()
        try:
            if not snap_path.is_file():
                return None
            payload = json.loads(snap_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return None
            if payload.get("schema") != _SOURCE_AGG_SNAPSHOT_SCHEMA:
                return None
            if payload.get("home") != str(Path.home().resolve()):
                return None
            data = payload.get("data")
            if not isinstance(data, dict):
                return None
            return data
        except Exception:
            return None

    @classmethod
    def _save_source_agg_disk_snapshot(cls, data: dict) -> None:
        """Atomically persist /api/source-aggregations snapshot for fast cold-restart SWR."""
        snap_path = cls._source_agg_snapshot_path()
        payload = {
            "schema": _SOURCE_AGG_SNAPSHOT_SCHEMA,
            "home": str(Path.home().resolve()),
            "ts": time.time(),
            "data": data,
        }
        try:
            with get_path_lock(snap_path):
                atomic_write_json(snap_path, payload, fsync=False)
        except Exception:
            pass

    @classmethod
    def _schedule_source_agg_bg_refresh(cls, compute_fn) -> bool:
        """Kick off a singleflight-guarded background daemon refresh of source-aggregations."""
        global _SOURCE_AGG_BG_IN_FLIGHT
        with _SOURCE_AGG_BG_LOCK:
            if _SOURCE_AGG_BG_IN_FLIGHT:
                return False
            _SOURCE_AGG_BG_IN_FLIGHT = True

        def _worker():
            global _SOURCE_AGG_BG_IN_FLIGHT, _source_aggregations_cache, _source_aggregations_cache_ts
            try:
                data = _SOURCE_AGG_FLIGHT.do("source_agg:bg", compute_fn)
                raw = _encode_json_bytes(data)
                gz = _compress_if_worth(raw, "application/json; charset=utf-8")
                etag = _make_etag(raw)
                entry = {"data": data, "raw": raw, "gz": gz, "etag": etag}
                with _SOURCE_AGG_LOCK:
                    _source_aggregations_cache = entry
                    _source_aggregations_cache_ts = time.time()
                cls._save_source_agg_disk_snapshot(data)
            except Exception:
                pass
            finally:
                with _SOURCE_AGG_BG_LOCK:
                    _SOURCE_AGG_BG_IN_FLIGHT = False

        threading.Thread(target=_worker, name="source-agg-swr-refresh", daemon=True).start()
        return True

    def _source_aggregations_cache_get_or_compute(self, force_refresh=False, compute_fn=None):
        """Thread-safe + singleflight + SWR disk-snapshot cache for /api/source-aggregations."""
        global _source_aggregations_cache, _source_aggregations_cache_ts
        now = time.time()
        if not force_refresh:
            with _SOURCE_AGG_LOCK:
                if _source_aggregations_cache is not None and (now - _source_aggregations_cache_ts) < _CACHE_TTL_SECONDS:
                    return _source_aggregations_cache

            # Cold memory cache: try persisted SWR disk snapshot (<5ms) + background refresh
            snap_data = self._load_source_agg_disk_snapshot()
            if snap_data is not None:
                raw = _encode_json_bytes(snap_data)
                gz = _compress_if_worth(raw, "application/json; charset=utf-8")
                etag = _make_etag(raw)
                entry = {"data": snap_data, "raw": raw, "gz": gz, "etag": etag}
                with _SOURCE_AGG_LOCK:
                    if _source_aggregations_cache is None or (time.time() - _source_aggregations_cache_ts) >= _CACHE_TTL_SECONDS:
                        _source_aggregations_cache = entry
                        _source_aggregations_cache_ts = time.time()
                    else:
                        entry = _source_aggregations_cache
                if compute_fn is not None:
                    self._schedule_source_agg_bg_refresh(compute_fn)
                return entry

        if compute_fn is None:
            return None

        def _build():
            global _source_aggregations_cache, _source_aggregations_cache_ts
            if not force_refresh:
                with _SOURCE_AGG_LOCK:
                    if _source_aggregations_cache is not None and (time.time() - _source_aggregations_cache_ts) < _CACHE_TTL_SECONDS:
                        return _source_aggregations_cache
            data = compute_fn()
            raw = _encode_json_bytes(data)
            gz = _compress_if_worth(raw, "application/json; charset=utf-8")
            etag = _make_etag(raw)
            entry = {"data": data, "raw": raw, "gz": gz, "etag": etag}
            with _SOURCE_AGG_LOCK:
                _source_aggregations_cache = entry
                _source_aggregations_cache_ts = time.time()
            self._save_source_agg_disk_snapshot(data)
            return entry

        flight_key = "source_agg:refresh" if force_refresh else "source_agg:default"
        return _SOURCE_AGG_FLIGHT.do(flight_key, _build)

    def _source_aggregations_cache_hit(self, force_refresh=False):
        """Backward-compatible helper returning cached dict if valid, else None."""
        global _source_aggregations_cache, _source_aggregations_cache_ts
        if force_refresh:
            return None
        with _SOURCE_AGG_LOCK:
            if _source_aggregations_cache is not None and (time.time() - _source_aggregations_cache_ts) < _CACHE_TTL_SECONDS:
                return _source_aggregations_cache["data"]
        return None

    def _source_aggregations_cache_store(self, data):
        global _source_aggregations_cache, _source_aggregations_cache_ts
        raw = _encode_json_bytes(data)
        gz = _compress_if_worth(raw, "application/json; charset=utf-8")
        etag = _make_etag(raw)
        with _SOURCE_AGG_LOCK:
            _source_aggregations_cache = {"data": data, "raw": raw, "gz": gz, "etag": etag}
            _source_aggregations_cache_ts = time.time()

    def _invalidate_source_aggregations_cache(self):
        """Invalidate /api/source-aggregations cache (attach 补来源后调)."""
        global _source_aggregations_cache, _source_aggregations_cache_ts
        with _SOURCE_AGG_LOCK:
            _source_aggregations_cache = None
            _source_aggregations_cache_ts = 0.0
        try:
            self._source_agg_snapshot_path().unlink()
        except FileNotFoundError:
            pass
        except Exception:
            pass

    def _invalidate_runtime_caches(self):
        """Invalidate filesystem-derived caches after moving/deleting skills."""
        global _targets_cache, _targets_cache_ts
        global _source_aggregations_cache, _source_aggregations_cache_ts
        with _TARGETS_LOCK:
            _targets_cache = None
            _targets_cache_ts = 0.0
        with _SOURCE_AGG_LOCK:
            _source_aggregations_cache = None
            _source_aggregations_cache_ts = 0.0
        invalidate_cleanup_plan_cache()
        for cache_name in ("global-categories.json", _TARGETS_SNAPSHOT_NAME, _SOURCE_AGG_SNAPSHOT_NAME):
            try:
                (CACHE_DIR / cache_name).unlink()
            except FileNotFoundError:
                pass
            except Exception:
                pass

    def _current_target(self):
        """Read current target from dedicated state file, fallback to ~/.claude/skills."""
        # 1) Dedicated state file (most reliable)
        try:
            ct = json.loads((STATE_DIR / "current-target.json").read_text("utf-8"))
            tp = ct.get("path", "")
            if tp.startswith("~"):
                tp = str(Path.home() / tp[2:])
            if tp and Path(tp).is_dir():
                return tp
        except Exception:
            pass
        # 2) Fallback
        return str(Path.home() / ".claude/skills")

    def do_PATCH(self):
        """Handle skill update actions."""
        if not self._check_csrf():
            self._csrf_reject()
            return
        self._dispatch("PATCH")

    def _allow_origin_header(self):
        """Emit Access-Control-Allow-Origin only for the same-host local origin."""
        origin = self.headers.get("Origin", "") if getattr(self, "headers", None) else ""
        port = self._active_port()
        if origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def _json_bytes_response(self, raw: bytes, *, gzip_bytes: bytes | None = None, etag: str | None = None, status: int = 200):
        """Zero-copy fast path for pre-serialized JSON bytes."""
        self._send_bytes_response(
            raw,
            content_type="application/json; charset=utf-8",
            status=status,
            gzip_bytes=gzip_bytes,
            etag=etag,
            cache_control="no-cache",
            cors=True,
        )

    def _json_response(self, data, status=200):
        raw = _encode_json_bytes(data)
        self._send_bytes_response(
            raw,
            content_type="application/json; charset=utf-8",
            status=status,
            cache_control="no-cache",
            cors=True,
        )

    def log_message(self, fmt, *args):
        """Quieter logging — only show API calls, not static file requests."""
        msg = fmt % args
        if "/api/" in msg or "POST" in msg or "DELETE" in msg:
            sys.stderr.write(f"  {msg}\n")


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Skill Dashboard local HTTP server")
    parser.add_argument(
        "--port",
        type=int,
        default=PORT,
        help=f"Port to bind (default: {PORT}, or env SKILL_DASHBOARD_PORT)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host interface to bind (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not automatically open the browser on startup",
    )
    return parser.parse_args(argv)


def main(argv=None):
    global PORT
    args = _parse_args(argv)
    PORT = args.port

    if not STATE_DIR.exists():
        print(f"⚠ State dir not found: {STATE_DIR}")
        print(f"  Creating {STATE_DIR}...")
        STATE_DIR.mkdir(parents=True, exist_ok=True)

    try:
        server = DashboardServer((args.host, args.port), DashboardHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            sys.stderr.write(
                f"❌ Port {args.port} on {args.host} is already in use.\n"
                f"   Inspect the listener with:\n"
                f"     lsof -nP -iTCP:{args.port} -sTCP:LISTEN\n"
                f"   Or start on another port:\n"
                f"     python3 serve.py --port {args.port + 1}\n"
            )
            sys.exit(1)
        sys.stderr.write(f"❌ Failed to bind {args.host}:{args.port}: {exc}\n")
        sys.exit(1)

    url = f"http://{args.host}:{args.port}"
    print(f"🚀 Skill Dashboard running at {url}")
    print(f"   Data source: {STATE_DIR}")
    print(f"   Install: POST /api/steal {{\"source\": \"https://github.com/...\"}}")
    print(f"   Update:  PATCH /api/skill/{{name}}/update")
    print("   Press Ctrl+C to stop")
    print()

    def _handle_sigterm(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _handle_sigterm)
    except ValueError:
        pass  # Not in main thread (e.g. unit tests)

    if not args.no_open:
        webbrowser.open(url)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 Stopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
