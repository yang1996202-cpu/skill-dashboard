import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import skilldash.source_ops as source_ops


class TestUpstreamBatch(unittest.TestCase):
    def test_same_repo_is_cloned_once_for_different_targets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first = root / "user" / "alpha"
            second = root / "project" / "beta"
            for skill_dir, subdir in ((first, "skills/alpha"), (second, "skills/beta")):
                skill_dir.mkdir(parents=True)
                (skill_dir / "SKILL.md").write_text(f"# {skill_dir.name}\n", "utf-8")
                source_ops.write_source_metadata(
                    skill_dir, "owner/collection", "main", subdir,
                    "https://github.com/owner/collection", "old",
                )

            def fake_clone(_owner, _repo, _ref, clone_dir, attempts=2):
                for name in ("alpha", "beta"):
                    remote = clone_dir / "skills" / name
                    remote.mkdir(parents=True)
                    (remote / "SKILL.md").write_text(f"# remote {name}\n", "utf-8")
                return ""

            def fake_install(selected, _clone, _target, *_args, preferred_name=None):
                return {
                    "ok": True, "name": preferred_name, "output": str(selected),
                    "snapshot": None, "commit": "new", "error": "",
                }

            git_ok = subprocess.CompletedProcess(["git", "--version"], 0, "git", "")
            with mock.patch.object(source_ops.subprocess, "run", return_value=git_ok), \
                    mock.patch.object(source_ops, "_clone_repo_for_batch", side_effect=fake_clone) as clone, \
                    mock.patch.object(source_ops, "_install_one", side_effect=fake_install) as install:
                result = source_ops.update_skills_batch([
                    {"name": "alpha", "target": str(first)},
                    {"name": "beta", "target": str(second)},
                ])

            self.assertTrue(result["ok"])
            self.assertEqual(1, result["repository_count"])
            self.assertEqual(2, result["ok_count"])
            clone.assert_called_once()
            self.assertEqual(2, install.call_count)

    def test_clone_network_error_is_translated_and_retried(self):
        with tempfile.TemporaryDirectory() as td:
            failed = subprocess.CompletedProcess(
                ["git", "clone"], 128, "",
                "fatal: unable to access: Could not resolve host: github.com",
            )
            with mock.patch.object(source_ops.subprocess, "run", return_value=failed) as run, \
                    mock.patch.object(source_ops.time, "sleep"):
                error = source_ops._clone_repo_for_batch(
                    "owner", "repo", "main", Path(td) / "repo",
                )

            self.assertEqual(2, run.call_count)
            self.assertIn("DNS/网络异常", error)
            self.assertIn("已自动重试 1 次", error)


class TestGithubFailureReasons(unittest.TestCase):
    def test_private_repo_404_mentions_token_access(self):
        url = "https://api.github.com/repos/owner/private/commits/main"
        error = urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        old_token = source_ops.GITHUB_TOKEN
        try:
            source_ops.GITHUB_TOKEN = "configured"
            source_ops._github_cache.clear()
            source_ops._github_request_errors.clear()
            with mock.patch.object(source_ops.urllib.request, "urlopen", side_effect=error):
                sha, reason = source_ops._github_latest_commit_with_error(
                    "owner/private", "main",
                )
        finally:
            source_ops.GITHUB_TOKEN = old_token
            error.close()

        self.assertEqual("", sha)
        self.assertIn("Token 无权访问", reason)


if __name__ == "__main__":
    unittest.main()
