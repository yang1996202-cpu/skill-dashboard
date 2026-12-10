"""Isolated unit tests for serve.py lifecycle, caching, gzip/ETag, slim targets,
fast-scan decoupling, cleanup-plan caching, and unified history/frontmatter.

All tests use temporary directories and ephemeral loopback ports (127.0.0.1:0)
with zero touch on real ~/.claude or ~/.agents.
"""

from __future__ import annotations

import email.message
import errno
import gzip
import io
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import serve
import skilldash.paths as paths_mod
import skilldash.routes.cleanup as cleanup_routes
import skilldash.routes.scan as scan_routes
import skilldash.routes.skill as skill_routes
import skilldash.routes.source as source_routes
import skilldash.routes.system as system_routes


def _make_skill(parent: Path, name: str, desc: str = "demo skill", body: str = "# Demo\nBody text.") -> Path:
    d = parent / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n",
        encoding="utf-8",
    )
    return d


class _FakeServer:
    server_port = 13457


class ServerHarnessMixin:
    """Invoke DashboardHandler directly in-memory (no sockets, sandbox-safe, <50ms)."""

    def start_server(self):
        self.port = _FakeServer.server_port

    def stop_server(self):
        pass

    def request(self, method: str, path: str, headers: dict | None = None, body: bytes | None = None):
        handler = serve.DashboardHandler.__new__(serve.DashboardHandler)
        handler.server = _FakeServer()
        handler.client_address = ("127.0.0.1", 50000)
        handler.request_version = "HTTP/1.1"
        handler.protocol_version = "HTTP/1.1"
        handler.command = method
        handler.path = path
        handler.close_connection = True

        msg = email.message.Message()
        for k, v in (headers or {}).items():
            msg[k] = str(v)
        raw_body = body or b""
        if body is not None and "Content-Length" not in msg:
            msg["Content-Length"] = str(len(raw_body))
        handler.headers = msg
        handler.rfile = io.BytesIO(raw_body)
        handler.wfile = io.BytesIO()

        status_holder = {"code": 200}
        resp_headers: dict[str, str] = {}

        def _send_response(code, message=None):
            status_holder["code"] = code

        def _send_header(key, value):
            resp_headers[key] = value

        def _end_headers():
            pass

        def _send_error(code, message=None, explain=None):
            status_holder["code"] = code

        handler.send_response = _send_response
        handler.send_header = _send_header
        handler.end_headers = _end_headers
        handler.send_error = _send_error
        handler.log_message = lambda *args, **kwargs: None

        getattr(handler, f"do_{method}")()
        return status_holder["code"], resp_headers, handler.wfile.getvalue()


class TestServerLifecycleAndHeaders(ServerHarnessMixin, unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state_dir = self.root / "state"
        self.cache_dir = self.root / "cache"
        self.static_dir = self.root / "static"
        self.state_dir.mkdir()
        self.cache_dir.mkdir()
        self.static_dir.mkdir()
        self.html_file = self.root / "index.html"
        self.html_file.write_text(
            '<!doctype html><html><head><link href="/static/app.css"></head>'
            '<body><script src="/static/app.js"></script></body></html>',
            encoding="utf-8",
        )
        # Make static assets > 512 bytes so gzip triggers
        (self.static_dir / "app.js").write_text("console.log('hi');\n" * 60, encoding="utf-8")
        (self.static_dir / "app.css").write_text("body { color: #111; }\n" * 60, encoding="utf-8")

        self.patchers = [
            mock.patch.object(serve, "STATE_DIR", self.state_dir),
            mock.patch.object(serve, "CACHE_DIR", self.cache_dir),
            mock.patch.object(serve, "STATIC_DIR", self.static_dir),
            mock.patch.object(serve, "HTML_FILE", self.html_file),
            mock.patch.object(paths_mod, "STATE_DIR", self.state_dir),
            mock.patch.object(paths_mod, "CACHE_DIR", self.cache_dir),
            mock.patch.object(system_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(cleanup_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(source_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(source_routes, "CACHE_DIR", self.cache_dir),
            mock.patch.object(scan_routes, "CACHE_DIR", self.cache_dir),
            mock.patch.object(skill_routes, "CACHE_DIR", self.cache_dir),
        ]
        for p in self.patchers:
            p.start()
        serve._STATIC_FILE_CACHE.invalidate()
        self.start_server()

    def tearDown(self):
        self.stop_server()
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_server_class_flags(self):
        self.assertTrue(serve.DashboardServer.daemon_threads)
        self.assertTrue(serve.DashboardServer.allow_reuse_address)

    def test_cli_args_defaults_and_overrides(self):
        args = serve._parse_args([])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertFalse(args.no_open)
        args2 = serve._parse_args(["--port", "14567", "--host", "127.0.0.1", "--no-open"])
        self.assertEqual(args2.port, 14567)
        self.assertTrue(args2.no_open)

    def test_port_conflict_reports_lsof_command(self):
        err = OSError(errno.EADDRINUSE, "Address already in use")
        stderr_buf = io.StringIO()
        with mock.patch.object(serve, "DashboardServer", side_effect=err), \
             mock.patch.object(serve, "sys", wraps=serve.sys) as mock_sys:
            mock_sys.stderr = stderr_buf
            mock_sys.exit = mock.Mock(side_effect=SystemExit(1))
            with self.assertRaises(SystemExit) as ctx:
                serve.main(["--port", "19999", "--no-open"])
            self.assertEqual(ctx.exception.code, 1)
        out = stderr_buf.getvalue()
        self.assertIn("lsof -nP -iTCP:19999 -sTCP:LISTEN", out)
        self.assertNotIn("pgrep", out)
        self.assertNotIn("pkill", out)

    def test_index_and_static_cache_control_gzip_and_304(self):
        # GET / -> no-cache + ETag + 304
        status, headers, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-cache")
        etag = headers.get("ETag")
        self.assertTrue(etag)
        self.assertIn("?v=", raw.decode("utf-8"))

        status304, _, raw304 = self.request("GET", "/", headers={"If-None-Match": etag})
        self.assertEqual(status304, 304)
        self.assertEqual(raw304, b"")

        # GET /static/app.js?v=123 -> immutable + gzip + ETag/304
        status, headers, raw_gz = self.request(
            "GET", "/static/app.js?v=123", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "public, max-age=31536000, immutable")
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertIn("console.log", gzip.decompress(raw_gz).decode("utf-8"))

        status304, _, _ = self.request(
            "GET", "/static/app.js?v=123", headers={"If-None-Match": headers["ETag"]}
        )
        self.assertEqual(status304, 304)

        # GET /static/app.js without ?v= -> no-cache
        status, headers, _ = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-cache")

    def test_compact_json_gzip_and_etag_on_api(self):
        status, headers, raw = self.request("GET", "/api/openapi")
        self.assertEqual(status, 200)
        # Compact JSON has no indentation newlines
        self.assertNotIn(b"\n  ", raw)
        etag = headers.get("ETag")
        self.assertTrue(etag)

        # gzip compressed
        status_gz, headers_gz, raw_gz = self.request(
            "GET", "/api/openapi", headers={"Accept-Encoding": "gzip"}
        )
        self.assertEqual(status_gz, 200)
        self.assertEqual(headers_gz.get("Content-Encoding"), "gzip")
        self.assertLess(len(raw_gz), len(raw))
        self.assertEqual(json.loads(gzip.decompress(raw_gz)), json.loads(raw))

        # 304 Not Modified
        status304, _, body304 = self.request("GET", "/api/openapi", headers={"If-None-Match": etag})
        self.assertEqual(status304, 304)
        self.assertEqual(body304, b"")

    def test_content_length_cap_returns_413(self):
        too_big = str(serve.MAX_JSON_BODY_BYTES + 1)
        status, _, raw = self.request(
            "POST",
            "/api/target",
            headers={"Content-Type": "application/json", "Content-Length": too_big},
            body=b"",
        )
        self.assertEqual(status, 413)
        self.assertIn("too large", json.loads(raw)["error"].lower())


class TestRoutesCachingAndDecoupling(ServerHarnessMixin, unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.fake_home = self.root / "home"
        self.state_dir = self.root / "state"
        self.cache_dir = self.root / "cache"
        self.fake_home.mkdir()
        self.state_dir.mkdir()
        self.cache_dir.mkdir()

        self.claude_skills = self.fake_home / ".claude" / "skills"
        self.market_skills = self.fake_home / ".claude" / "plugins" / "marketplaces" / "demo" / "skills"
        _make_skill(self.claude_skills, "alpha-skill", "Alpha description")
        _make_skill(self.claude_skills, "beta-skill", "Beta description")
        _make_skill(self.market_skills, "market-skill", "Market description")

        self.patchers = [
            mock.patch.object(Path, "home", return_value=self.fake_home),
            mock.patch.object(serve, "STATE_DIR", self.state_dir),
            mock.patch.object(serve, "CACHE_DIR", self.cache_dir),
            mock.patch.object(paths_mod, "STATE_DIR", self.state_dir),
            mock.patch.object(paths_mod, "CACHE_DIR", self.cache_dir),
            mock.patch.object(system_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(cleanup_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(source_routes, "STATE_DIR", self.state_dir),
            mock.patch.object(source_routes, "CACHE_DIR", self.cache_dir),
            mock.patch.object(scan_routes, "CACHE_DIR", self.cache_dir),
            mock.patch.object(skill_routes, "CACHE_DIR", self.cache_dir),
        ]
        for p in self.patchers:
            p.start()

        # Reset module-level caches before each test
        serve._targets_cache = None
        serve._targets_cache_ts = 0.0
        serve._source_aggregations_cache = None
        serve._source_aggregations_cache_ts = 0.0
        cleanup_routes.invalidate_cleanup_plan_cache()
        paths_mod._HISTORY_CACHE.invalidate()
        with scan_routes._UNDERSTANDING_MEM_LOCK:
            scan_routes._UNDERSTANDING_MEM_CACHE.clear()

        self.start_server()

    def tearDown(self):
        self.stop_server()
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def test_targets_compact_default_full_and_active_view_plus_singleflight(self):
        call_count = 0
        call_lock = threading.Lock()

        def fake_discover(force=False):
            nonlocal call_count
            with call_lock:
                call_count += 1
            time.sleep(0.05)
            return [self.claude_skills, self.market_skills]

        with mock.patch.object(source_routes, "_discover_skill_dirs", side_effect=fake_discover), \
             mock.patch.object(source_routes, "_discover_command_dirs", return_value=[]), \
             mock.patch.object(source_routes, "host_profile_summaries_by_agent", return_value={}):
            # Fire 5 concurrent cold requests to verify singleflight
            results = []
            errors = []

            def _hit():
                try:
                    results.append(self.request("GET", "/api/targets"))
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_hit) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), 5)
            self.assertEqual(call_count, 1, "SingleFlight must prevent duplicate cold discovery scans")

            status, _, raw = results[0]
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertTrue(data["compact"])
            self.assertEqual(len(data["targets"]), 2)
            # Compact mode omits duplicated groups[].dirs and emits dir_indices
            for g in data["groups"]:
                self.assertNotIn("dirs", g)
                self.assertIn("dir_indices", g)
                for idx in g["dir_indices"]:
                    self.assertIsInstance(idx, int)
                    self.assertEqual(data["targets"][idx]["name"], g["agent"])

            # ?full=1 includes legacy groups[].dirs without re-running discovery
            status_full, _, raw_full = self.request("GET", "/api/targets?full=1")
            self.assertEqual(status_full, 200)
            full_data = json.loads(raw_full)
            self.assertFalse(full_data["compact"])
            self.assertTrue(all("dirs" in g for g in full_data["groups"]))
            self.assertEqual(call_count, 1)

            # ?view=active excludes marketplace inventory
            status_act, _, raw_act = self.request("GET", "/api/targets?view=active")
            self.assertEqual(status_act, 200)
            act_data = json.loads(raw_act)
            self.assertEqual(act_data["view"], "active")
            self.assertEqual(act_data["total_all_targets"], 2)
            self.assertEqual(len(act_data["targets"]), 1)
            self.assertEqual(act_data["targets"][0]["path"], str(self.claude_skills))

    def test_targets_swr_disk_snapshot_serves_instantly_and_refreshes_in_background(self):
        snap_path = self.cache_dir / serve._TARGETS_SNAPSHOT_NAME
        self.assertFalse(snap_path.exists())

        bg_done = threading.Event()
        calls = 0

        def discover_initial(force=False):
            nonlocal calls
            calls += 1
            return [self.claude_skills, self.market_skills]

        with mock.patch.object(source_routes, "_discover_skill_dirs", side_effect=discover_initial), \
             mock.patch.object(source_routes, "_discover_command_dirs", return_value=[]), \
             mock.patch.object(source_routes, "host_profile_summaries_by_agent", return_value={}):
            status, _, raw = self.request("GET", "/api/targets")
            self.assertEqual(status, 200)
            self.assertEqual(len(json.loads(raw)["targets"]), 2)
            self.assertTrue(snap_path.is_file(), "Cold /api/targets should persist targets-snapshot.json")

        # Simulate cold server restart (empty memory cache, persisted disk snapshot present)
        serve._targets_cache = None
        serve._targets_cache_ts = 0.0

        def discover_slow_bg(force=False):
            nonlocal calls
            time.sleep(0.12)
            calls += 1
            bg_done.set()
            return [self.claude_skills]

        with mock.patch.object(source_routes, "_discover_skill_dirs", side_effect=discover_slow_bg), \
             mock.patch.object(source_routes, "_discover_command_dirs", return_value=[]), \
             mock.patch.object(source_routes, "host_profile_summaries_by_agent", return_value={}):
            t0 = time.perf_counter()
            status2, _, raw2 = self.request("GET", "/api/targets")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(status2, 200)
            self.assertLess(elapsed_ms, 80.0, "Cold SWR hit should return immediately from disk snapshot")
            self.assertEqual(len(json.loads(raw2)["targets"]), 2)
            self.assertTrue(bg_done.wait(timeout=3.0), "Background SWR refresh should run after serving snapshot")
            time.sleep(0.05)

            # After background refresh completes, memory & disk reflect the refreshed 1 target
            status3, _, raw3 = self.request("GET", "/api/targets")
            self.assertEqual(status3, 200)
            self.assertEqual(len(json.loads(raw3)["targets"]), 1)

            # ?force=1 bypasses snapshot and recomputes synchronously
            prev_calls = calls
            status4, _, _ = self.request("GET", "/api/targets?force=1")
            self.assertEqual(status4, 200)
            self.assertEqual(calls, prev_calls + 1)

        # Home-key mismatch ignores foreign snapshot
        foreign = json.loads(snap_path.read_text(encoding="utf-8"))
        foreign["home"] = "/nonexistent/other/home"
        snap_path.write_text(json.dumps(foreign), encoding="utf-8")
        self.assertIsNone(serve.DashboardHandler._load_targets_disk_snapshot())

        # Invalidation deletes disk snapshot
        serve.DashboardHandler._save_targets_disk_snapshot({"targets": [], "profile_summaries": {}})
        self.assertTrue(snap_path.is_file())
        handler = serve.DashboardHandler.__new__(serve.DashboardHandler)
        handler._invalidate_runtime_caches()
        self.assertFalse(snap_path.exists())

    def test_fast_scan_decouples_understanding_and_warms_in_background(self):
        warm_event = threading.Event()
        real_understand = scan_routes.understand_skill
        calls = []

        def tracked_understand(skill_dir, cache_root):
            calls.append(Path(skill_dir).name)
            res = real_understand(skill_dir, cache_root)
            if len(calls) >= 2:
                warm_event.set()
            return res

        with mock.patch.object(scan_routes, "understand_skill", side_effect=tracked_understand):
            # Cold fast-scan returns immediately without blocking on understand_skill
            status, _, raw = self.request("GET", "/api/fast-scan")
            self.assertEqual(status, 200)
            data = json.loads(raw)
            self.assertEqual(len(data["installed"]), 2)
            self.assertTrue(all(s["understanding"] is None for s in data["installed"]))

            # Background warmer completes shortly after
            self.assertTrue(warm_event.wait(timeout=3.0), "Background warmer should populate understanding cache")
            # Wait a brief moment for _WARM_IN_FLIGHT reset & mem cache store
            time.sleep(0.05)

            # Subsequent fast-scan gets cached understanding without recomputing
            prev_calls = len(calls)
            status2, _, raw2 = self.request("GET", "/api/fast-scan")
            self.assertEqual(status2, 200)
            data2 = json.loads(raw2)
            self.assertTrue(all(s["understanding"] is not None for s in data2["installed"]))
            self.assertEqual(len(calls), prev_calls)

    def test_cleanup_plan_cache_singleflight_and_invalidation(self):
        call_count = 0
        call_lock = threading.Lock()

        def fake_plan(current_target, scope, restrict_dirs=None):
            nonlocal call_count
            with call_lock:
                call_count += 1
            time.sleep(0.04)
            return {"scope": scope, "groups": [], "summary": {"total": call_count}}

        with mock.patch.object(cleanup_routes, "build_cleanup_plan", side_effect=fake_plan):
            results = []
            threads = [
                threading.Thread(target=lambda: results.append(self.request("GET", "/api/cleanup-plan?scope=daily")))
                for _ in range(4)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

            self.assertEqual(len(results), 4)
            self.assertEqual(call_count, 1, "SingleFlight should coalesce concurrent cleanup-plan calls")

            # Warm hit does not recompute
            status, _, raw = self.request("GET", "/api/cleanup-plan?scope=daily")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["summary"]["total"], 1)
            self.assertEqual(call_count, 1)

            # Invalidation forces recompute
            cleanup_routes.invalidate_cleanup_plan_cache()
            status2, _, raw2 = self.request("GET", "/api/cleanup-plan?scope=daily")
            self.assertEqual(status2, 200)
            self.assertEqual(json.loads(raw2)["summary"]["total"], 2)
            self.assertEqual(call_count, 2)

    def test_unified_history_cache_parses_once_across_endpoints(self):
        hist_file = self.state_dir / "history.jsonl"
        paths_mod.append_history_entry(
            {"ts": "2026-12-10T10:00:00", "op": "move_to_trash", "status": "ok", "count": 2, "detail": {"reason": "same-name"}},
            hist_file,
        )
        paths_mod.append_history_entry(
            {"ts": "2026-12-10T10:01:00", "op": "scan_run", "status": "ok", "count": 1, "detail": {}},
            hist_file,
        )

        parse_calls = 0
        real_loader = paths_mod._load_history_file

        def counting_loader(p):
            nonlocal parse_calls
            parse_calls += 1
            return real_loader(p)

        with mock.patch.object(paths_mod, "_load_history_file", side_effect=counting_loader):
            s1, _, r1 = self.request("GET", "/api/trash/stats")
            s2, _, r2 = self.request("GET", "/api/operation-stats")
            s3, _, r3 = self.request("GET", "/api/governance-stats")
            s4, _, r4 = self.request("GET", "/api/history")
            self.assertEqual((s1, s2, s3, s4), (200, 200, 200, 200))
            self.assertEqual(parse_calls, 1, "history.jsonl must be parsed once across all 4 endpoints")
            self.assertEqual(json.loads(r1)["deleted_total"], 2)
            self.assertEqual(json.loads(r2)["totals"]["scan_run"], 1)
            self.assertEqual(json.loads(r3)["cleanup_total"], 2)
            self.assertEqual(len(json.loads(r4)), 2)

            # Appending a new entry invalidates the cache
            paths_mod.append_history_entry(
                {"ts": "2026-12-10T10:02:00", "op": "install", "status": "ok", "count": 1, "detail": {}},
                hist_file,
            )
            _, _, r5 = self.request("GET", "/api/governance-stats")
            self.assertEqual(parse_calls, 2)
            self.assertEqual(json.loads(r5)["install_total"], 1)

    def test_preview_uses_unified_frontmatter_parser(self):
        skill_dir = self.claude_skills / "multi-desc"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: multi-desc\ndescription: >\n  Line one\n  line two\n---\n\n# Body\nHello world.\n",
            encoding="utf-8",
        )
        status, _, raw = self.request(
            "GET",
            f"/api/preview?dir={self.claude_skills}&name=multi-desc",
        )
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertEqual(data["description"], "Line one line two")
        self.assertIn("Hello world.", data["preview"])


if __name__ == "__main__":
    unittest.main()
