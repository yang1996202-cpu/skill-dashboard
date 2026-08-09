import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import skilldash.routes.source as source_routes
import skilldash.source_ops as source_ops
from skilldash.routes.source import SourceRoutes


class TestUpstreamBaseline(unittest.TestCase):
    def test_legacy_cached_outdated_without_commit_is_normalized(self):
        result = source_ops._normalize_upstream_result({
            "source": "steal-meta",
            "repo": "owner/repo",
            "status": "outdated",
            "installed_commit": "",
            "latest_commit": "c" * 40,
        })
        self.assertEqual("baseline_unknown", result["status"])
        self.assertIn("安装基线", result["error"])

    def test_source_metadata_without_commit_is_baseline_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            skill_dir = Path(td) / "demo"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            source_ops.write_source_metadata(
                skill_dir, "owner/repo", "main", "skills/demo",
                "https://github.com/owner/repo/tree/main/skills/demo", "",
            )

            with mock.patch.object(source_ops, "_github_latest_commit") as latest:
                result = source_ops._check_upstream_status_raw(skill_dir)

            self.assertEqual("baseline_unknown", result["status"])
            self.assertEqual("", result["installed_commit"])
            self.assertIn("安装基线", result["error"])
            latest.assert_not_called()

    def test_vercel_null_ref_falls_back_to_main(self):
        with tempfile.TemporaryDirectory() as td:
            skill_dir = Path(td) / "demo"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            lock = {
                "source": "owner/repo", "ref": None,
                "skillPath": "skills/demo/SKILL.md",
                "skillFolderHash": "tree-sha",
            }
            with mock.patch.object(source_ops, "read_vercel_skill_lock", return_value=lock), \
                    mock.patch.object(
                        source_ops, "_github_tree_sha_for_path_with_error",
                        return_value=("tree-sha", ""),
                    ) as tree:
                result = source_ops._check_upstream_status_raw(skill_dir)

            self.assertEqual("current", result["status"])
            self.assertEqual("main", result["ref"])
            tree.assert_called_once_with("owner/repo", "skills/demo", "main")

    def test_missing_vercel_path_is_distinguished_from_missing_source(self):
        with tempfile.TemporaryDirectory() as td:
            skill_dir = Path(td) / "demo"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            lock = {
                "source": "owner/repo", "ref": None,
                "skillPath": "skills/demo/SKILL.md",
                "skillFolderHash": "old-tree",
            }
            with mock.patch.object(source_ops, "read_vercel_skill_lock", return_value=lock), \
                    mock.patch.object(
                        source_ops, "_github_tree_sha_for_path_with_error",
                        return_value=("", "上游路径不存在（可能已删除或改名）：skills/demo"),
                    ):
                result = source_ops._check_upstream_status_raw(skill_dir)

            self.assertEqual("unknown", result["status"])
            self.assertEqual("owner/repo", result["repo"])
            self.assertEqual("upstream-path-missing", result["error_kind"])

    def test_probe_returns_ref_and_repository_head_commit(self):
        commit = "a" * 40

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["git", "--version"]:
                return subprocess.CompletedProcess(cmd, 0, "git version 2", "")
            if cmd[:2] == ["git", "clone"]:
                clone_dir = Path(cmd[-1])
                clone_dir.mkdir(parents=True)
                (clone_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if "rev-parse" in cmd:
                return subprocess.CompletedProcess(cmd, 0, commit + "\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        with mock.patch.object(source_ops.subprocess, "run", side_effect=fake_run):
            result = source_ops.list_repo_skills("https://github.com/owner/repo")

        self.assertTrue(result["ok"])
        self.assertEqual("main", result["ref"])
        self.assertEqual(commit, result["commit"])

    def test_install_records_repository_head_not_subdir_last_touch(self):
        commit = "d" * 40
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clone_dir = root / "repo"
            selected_dir = clone_dir / "skills" / "demo"
            selected_dir.mkdir(parents=True)
            (selected_dir / "SKILL.md").write_text("# demo\n", encoding="utf-8")
            target = root / "installed"
            target.mkdir()
            completed = subprocess.CompletedProcess(
                ["git", "-C", str(clone_dir), "rev-parse", "HEAD"],
                0, commit + "\n", "",
            )

            with mock.patch.object(source_ops.subprocess, "run", return_value=completed) as run, \
                    mock.patch.object(source_ops, "record_content_hash"), \
                    mock.patch.object(source_ops, "write_source_metadata") as write_meta, \
                    mock.patch.object(source_ops, "invalidate_upstream_hash_cache"):
                result = source_ops._install_one(
                    selected_dir, clone_dir, target, "owner", "repo", "main",
                    "https://github.com/owner/repo", preferred_name="demo",
                )

            self.assertTrue(result["ok"])
            run.assert_called_once_with(
                ["git", "-C", str(clone_dir), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(commit, write_meta.call_args.args[-1])

    def test_attach_cache_uses_current_only_when_commit_is_known(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            skill_dir = root / "skills" / "demo"
            skill_dir.mkdir(parents=True)
            cache_dir = root / "cache"
            cache_dir.mkdir()
            cache_file = cache_dir / "scan-result.json"
            cache_file.write_text(json.dumps({
                "source_status": [{"name": "demo", "dir": str(skill_dir.parent), "source": "unknown", "repo": ""}],
                "upstream_sources": [{
                    "name": "demo", "dir": str(skill_dir.parent),
                    "canonical_dir": str(skill_dir), "status": "outdated",
                    "installed_commit": "", "latest_commit": "old",
                }],
            }), encoding="utf-8")

            with mock.patch.object(source_routes, "CACHE_DIR", cache_dir):
                SourceRoutes()._patch_scan_cache_attach(skill_dir, "owner/repo")
            unknown = json.loads(cache_file.read_text("utf-8"))["upstream_sources"][0]
            self.assertEqual("baseline_unknown", unknown["status"])

            commit = "b" * 40
            with mock.patch.object(source_routes, "CACHE_DIR", cache_dir):
                SourceRoutes()._patch_scan_cache_attach(
                    skill_dir, "owner/repo", installed_commit=commit,
                    subdir="skills/demo",
                )
            current = json.loads(cache_file.read_text("utf-8"))["upstream_sources"][0]
            self.assertEqual("current", current["status"])
            self.assertEqual(commit, current["installed_commit"])
            self.assertEqual(commit, current["latest_commit"])
            self.assertEqual("skills/demo", current["subdir"])


if __name__ == "__main__":
    unittest.main()
