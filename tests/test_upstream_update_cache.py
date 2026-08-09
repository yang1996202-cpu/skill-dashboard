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
                "upstream_sources": [{
                    "name": "aihot",
                    "dir": str(skill_dir.parent),
                    "status": "outdated",
                    "installed_commit": "old",
                    "latest_commit": "new",
                }]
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
            cached = json.loads(cache_file.read_text("utf-8"))["upstream_sources"][0]
            self.assertEqual("current", cached["status"])
            self.assertEqual("new", cached["installed_commit"])
            self.assertEqual("new", cached["latest_commit"])

    def test_update_responds_after_cache_sync(self):
        events = []

        class Handler(SkillRoutes):
            path = "/api/skill/aihot/update?target=/tmp/skills/aihot"

            def _current_target(self):
                return "/tmp/skills"

            def _log_history(self, *args, **kwargs):
                events.append("history")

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


if __name__ == "__main__":
    unittest.main()
