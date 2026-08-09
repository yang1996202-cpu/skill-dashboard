import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import skilldash.routes.skill as skill_routes
import skilldash.source_ops as source_ops
from skilldash.routes.skill import SkillRoutes


class TestUpstreamUpdateCache(unittest.TestCase):
    def test_patch_cache_accepts_complete_skill_path(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            skill_dir = root / "skills" / "aihot"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("# current\n", encoding="utf-8")
            cache_dir = root / "cache"
            cache_dir.mkdir()
            cache_file = cache_dir / "scan-result.json"
            cache_file.write_text(json.dumps({
                "upstream_sources": [
                    {
                        "name": "aihot",
                        "dir": str(skill_dir.parent),
                        "status": "outdated",
                        "installed_commit": "old",
                        "latest_commit": "new",
                        "is_symlink": False,
                    },
                    {
                        "name": "aihot",
                        "dir": str(root / "linked-skills"),
                        "canonical_dir": str(skill_dir),
                        "status": "outdated",
                        "installed_commit": "old",
                        "latest_commit": "new",
                        "is_symlink": True,
                        "link_target": str(skill_dir),
                    },
                ]
            }), encoding="utf-8")

            fresh = {
                "status": "current",
                "installed_commit": "new",
                "latest_commit": "new",
                "ahead_by": 0,
                "source": "steal-meta",
                "repo": "owner/repo",
                "canonical_dir": str(skill_dir),
            }
            with mock.patch.object(skill_routes, "CACHE_DIR", cache_dir), \
                    mock.patch.object(skill_routes, "check_upstream_status", return_value=fresh) as check:
                synced = SkillRoutes()._patch_scan_cache_update("aihot", str(skill_dir))

            self.assertTrue(synced)
            check.assert_called_once_with(skill_dir.resolve())
            cached = json.loads(cache_file.read_text("utf-8"))["upstream_sources"]
            self.assertEqual(["current", "current"], [row["status"] for row in cached])
            self.assertEqual(["new", "new"], [row["installed_commit"] for row in cached])
            self.assertEqual(["new", "new"], [row["latest_commit"] for row in cached])
            self.assertTrue(cached[1]["is_symlink"])
            self.assertEqual(str(skill_dir), cached[1]["link_target"])

    def test_update_responds_after_cache_sync(self):
        events = []
        history = {}

        class Handler(SkillRoutes):
            path = "/api/skill/aihot/update?target=/tmp/skills/aihot"

            def _current_target(self):
                return "/tmp/skills"

            def _log_history(self, *args, **kwargs):
                events.append("history")
                history.update(kwargs)

            def _patch_scan_cache_update(self, name, target):
                events.append("cache")
                return True

            def _json_response(self, result, status=200):
                events.append("response")
                self.response = result

        handler = Handler()
        with mock.patch.object(skill_routes, "update_skill", return_value={"ok": True}):
            handler._update_upstream("aihot")

        self.assertLess(events.index("cache"), events.index("response"))
        self.assertTrue(handler.response["cache_synced"])
        self.assertEqual([str(Path("/tmp/skills/aihot").resolve())], history["paths"])

    def test_batch_update_syncs_each_success_before_response(self):
        events = []
        history = {}
        target = str(Path.home() / ".claude" / "skills" / "demo")

        class Handler(SkillRoutes):
            def _read_json(self):
                return {"items": [{"name": "demo", "target": target}]}

            def _validate_skill_name(self, name):
                return name

            def _patch_scan_cache_update(self, name, path):
                events.append(("cache", name, path))
                return True

            def _log_history(self, *args, **kwargs):
                events.append(("history",))
                history.update(kwargs)

            def _json_response(self, result, status=200):
                events.append(("response",))
                self.response = result

        batch_result = {
            "ok": True, "total": 1, "ok_count": 1, "failed_count": 0,
            "repository_count": 1,
            "results": [{"name": "demo", "target": target, "ok": True}],
        }
        handler = Handler()
        with mock.patch.object(skill_routes, "update_skills_batch", return_value=batch_result):
            handler._update_upstream_batch()

        self.assertEqual(("cache", "demo", target), events[0])
        self.assertEqual(("response",), events[-1])
        self.assertEqual(1, history["count"])
        self.assertTrue(handler.response["results"][0]["cache_synced"])

    def test_invalidate_only_one_upstream_cache_entry(self):
        first = source_ops._hash_key("/tmp/skills/first")
        second = source_ops._hash_key("/tmp/skills/second")
        old_cache = source_ops._upstream_hash_cache
        source_ops._upstream_hash_cache = {
            first: (1, {"status": "outdated"}),
            second: (2, {"status": "current"}),
        }
        try:
            with mock.patch.object(source_ops, "_save_upstream_hash_cache") as save:
                removed = source_ops.invalidate_upstream_hash_cache("/tmp/skills/first")
            self.assertTrue(removed)
            self.assertNotIn(first, source_ops._upstream_hash_cache)
            self.assertIn(second, source_ops._upstream_hash_cache)
            save.assert_called_once_with()
        finally:
            source_ops._upstream_hash_cache = old_cache

    def test_detection_failure_is_not_reused_for_24_hours(self):
        with tempfile.TemporaryDirectory() as td:
            skill_dir = Path(td) / "demo"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text("# demo\n", "utf-8")
            key = source_ops._hash_key(skill_dir)
            old_cache = source_ops._upstream_hash_cache
            source_ops._upstream_hash_cache = {
                key: (9999999999, {
                    "status": "unknown", "repo": "owner/repo",
                    "installed_commit": "old", "error": "旧失败",
                }),
            }
            fresh = {
                "status": "current", "repo": "owner/repo",
                "installed_commit": "new", "latest_commit": "new",
            }
            try:
                with mock.patch.object(
                    source_ops, "_load_content_hashes",
                    return_value={key: {"hash": source_ops.hashlib.sha256(b"# demo\n").hexdigest()}},
                ), mock.patch.object(
                    source_ops, "_check_upstream_status_raw", return_value=fresh,
                ) as raw, mock.patch.object(source_ops, "_save_upstream_hash_cache"):
                    result = source_ops.check_upstream_status(skill_dir)
            finally:
                source_ops._upstream_hash_cache = old_cache

            self.assertEqual("current", result["status"])
            raw.assert_called_once_with(skill_dir)


if __name__ == "__main__":
    unittest.main()
