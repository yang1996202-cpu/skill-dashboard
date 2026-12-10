"""Unit tests for cache_store, discovery performance/SWR, host_inspectors, and source_ops.

All tests run in isolated temporary directories and NEVER touch real ~ or .data/.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from skilldash import cache_store, discovery, host_inspectors, source_ops


def _make_skill(parent: Path, name: str, body: str = "# Skill\n") -> Path:
    d = parent / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: test {name}\n---\n{body}", encoding="utf-8")
    return d


class TestCacheStore(unittest.TestCase):
    def test_atomic_write_json_replaces_and_leaves_no_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sub" / "state.json"
            cache_store.atomic_write_json(target, {"a": 1, "b": "中文"})
            self.assertEqual(json.loads(target.read_text("utf-8")), {"a": 1, "b": "中文"})
            # Overwrite
            cache_store.atomic_write_json(target, {"a": 2})
            self.assertEqual(json.loads(target.read_text("utf-8")), {"a": 2})
            # No leftover .tmp files
            leftovers = [p.name for p in target.parent.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_atomic_append_line_concurrent(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "history.jsonl"
            threads = []
            for i in range(10):
                def _w(idx=i):
                    for j in range(10):
                        cache_store.atomic_append_line(log, json.dumps({"t": idx, "n": j}))
                threads.append(threading.Thread(target=_w))
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            lines = log.read_text("utf-8").splitlines()
            self.assertEqual(len(lines), 100)
            for line in lines:
                obj = json.loads(line)
                self.assertIn("t", obj)

    def test_singleflight_deduplicates_concurrent_calls(self):
        sf = cache_store.SingleFlight()
        calls = 0
        calls_lock = threading.Lock()
        barrier = threading.Barrier(6)

        def _expensive():
            nonlocal calls
            with calls_lock:
                calls += 1
            time.sleep(0.05)
            return "shared-result"

        results = []

        def _worker():
            barrier.wait()
            results.append(sf.do("k1", _expensive))

        threads = [threading.Thread(target=_worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(calls, 1)
        self.assertEqual(results, ["shared-result"] * 6)

    def test_singleflight_propagates_error_and_recovers(self):
        sf = cache_store.SingleFlight()

        def _boom():
            raise RuntimeError("boom")

        with self.assertRaises(RuntimeError):
            sf.do("k2", _boom)
        self.assertFalse(sf.is_in_flight("k2"))
        self.assertEqual(sf.do("k2", lambda: 42), 42)

    def test_mtime_file_cache_invalidates_on_change(self):
        cache = cache_store.MtimeFileCache()
        loads = 0

        def _loader(p: Path):
            nonlocal loads
            loads += 1
            return json.loads(p.read_text("utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "data.json"
            self.assertIsNone(cache.get(fp, _loader, default=None))
            fp.write_text('{"v": 1}', encoding="utf-8")
            self.assertEqual(cache.get(fp, _loader), {"v": 1})
            self.assertEqual(cache.get(fp, _loader), {"v": 1})
            self.assertEqual(loads, 1)

            # Modify file (different size guarantees sig change even within coarse mtime)
            fp.write_text('{"v": 2, "extra": true}', encoding="utf-8")
            self.assertEqual(cache.get(fp, _loader), {"v": 2, "extra": True})
            self.assertEqual(loads, 2)

            cache.invalidate(fp)
            self.assertEqual(cache.get(fp, _loader), {"v": 2, "extra": True})
            self.assertEqual(loads, 3)


class TestDiscoveryPerfAndSWR(unittest.TestCase):
    def setUp(self):
        discovery.invalidate_discovery_cache(clear_disk=False)

    def tearDown(self):
        discovery.invalidate_discovery_cache(clear_disk=False)

    def test_skips_heavy_non_agent_dotdirs_and_runtime_subtrees(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            fake_cache = Path(tmp) / "cache"
            fake_state = Path(tmp) / "state"
            fake_home.mkdir()

            # Should be skipped via _SHALLOW_SKIP
            _make_skill(fake_home / ".bun" / "install" / "cache" / "pkg" / "skills", "bun-noise")
            _make_skill(fake_home / ".npm" / "skills", "npm-noise")
            _make_skill(fake_home / ".cargo" / "skills", "cargo-noise")

            # Should be pruned via _AGENT_RUNTIME_SUBTREE_SKIP / _PER_AGENT_TOP_SKIP
            _make_skill(fake_home / ".workbuddy" / "workspace" / "skills", "wb-ws-noise")
            _make_skill(fake_home / ".workbuddy" / "binaries" / "skills", "wb-bin-noise")
            _make_skill(fake_home / ".claude" / "projects" / "skills", "claude-proj-noise")

            # Real skill roots that MUST be discovered
            _make_skill(fake_home / ".claude" / "skills", "real-claude-skill")
            _make_skill(fake_home / ".workbuddy" / "skills", "real-wb-skill")
            _make_skill(fake_home / ".openclaw" / "workspace" / "skills", "real-oc-ws-skill")
            _make_skill(fake_home / ".hermes" / "skills" / "creative", "real-hermes-cat")

            with mock.patch.object(Path, "home", return_value=fake_home), \
                 mock.patch.object(discovery, "CACHE_DIR", fake_cache), \
                 mock.patch.object(discovery, "STATE_DIR", fake_state), \
                 mock.patch.object(discovery, "known_host_app_skill_roots", return_value=[]):
                found = {str(p) for p in discovery._discover_skill_dirs(force=True)}

            self.assertIn(str((fake_home / ".claude" / "skills").resolve()), found)
            self.assertIn(str((fake_home / ".workbuddy" / "skills").resolve()), found)
            self.assertIn(str((fake_home / ".openclaw" / "workspace" / "skills").resolve()), found)
            self.assertIn(str((fake_home / ".hermes" / "skills" / "creative").resolve()), found)

            for p in found:
                self.assertNotIn(".bun", p)
                self.assertNotIn(".npm", p)
                self.assertNotIn(".cargo", p)
                self.assertNotIn("/.workbuddy/workspace", p)
                self.assertNotIn("/.workbuddy/binaries", p)
                self.assertNotIn("/.claude/projects", p)

    def test_swr_disk_index_and_background_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            fake_cache = Path(tmp) / "cache"
            fake_state = Path(tmp) / "state"
            fake_home.mkdir()
            _make_skill(fake_home / ".claude" / "skills", "s1")

            with mock.patch.object(Path, "home", return_value=fake_home), \
                 mock.patch.object(discovery, "CACHE_DIR", fake_cache), \
                 mock.patch.object(discovery, "STATE_DIR", fake_state), \
                 mock.patch.object(discovery, "known_host_app_skill_roots", return_value=[]):
                # 1. Blocking scan writes discovery-index.json
                first = discovery._discover_skill_dirs(blocking=True)
                idx_file = fake_cache / "discovery-index.json"
                self.assertTrue(idx_file.is_file())
                self.assertEqual(len(first), 1)

                # 2. Clear in-memory cache; add a second agent root on disk
                discovery.invalidate_discovery_cache(clear_disk=False)
                _make_skill(fake_home / ".cursor" / "skills", "s2")

                # Fresh disk index returns immediately without rescanning
                from_disk = discovery._discover_skill_dirs()
                self.assertEqual(len(from_disk), 1)

                # 3. Make disk index stale -> SWR returns stale immediately AND refreshes in bg
                discovery.invalidate_discovery_cache(clear_disk=False)
                data = json.loads(idx_file.read_text("utf-8"))
                data["ts"] = time.time() - 3600
                idx_file.write_text(json.dumps(data), encoding="utf-8")

                stale = discovery._discover_skill_dirs()
                self.assertEqual(len(stale), 1)

                # Wait briefly for background daemon thread to finish
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    cur = discovery._discover_skill_dirs()
                    if len(cur) == 2:
                        break
                    time.sleep(0.02)
                self.assertEqual(len(discovery._discover_skill_dirs()), 2)

                # 4. force_refresh=True sees new skill synchronously
                _make_skill(fake_home / ".codex" / "skills", "s3")
                refreshed = discovery._discover_skill_dirs(force_refresh=True)
                self.assertEqual(len(refreshed), 3)

    def test_monkeypatched_home_does_not_leak_real_disk_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "isolated_home"
            fake_home.mkdir()
            _make_skill(fake_home / ".claude" / "skills", "only-isolated")

            # Do NOT patch CACHE_DIR — ensure real .data/cache/discovery-index.json is untouched
            with mock.patch.object(Path, "home", return_value=fake_home), \
                 mock.patch.object(discovery, "known_host_app_skill_roots", return_value=[]):
                dirs = discovery._discover_skill_dirs()
                self.assertEqual(len(dirs), 1)
                self.assertIn("isolated_home", str(dirs[0]))

    def test_symlink_farm_detection_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            real_root = fake_home / ".agents" / "skills"
            s1 = _make_skill(real_root, "alpha")
            s2 = _make_skill(real_root, "beta")
            farm_root = fake_home / ".bob" / "skills"
            farm_root.mkdir(parents=True)
            (farm_root / "alpha").symlink_to(s1)
            (farm_root / "beta").symlink_to(s2)

            with mock.patch.object(Path, "home", return_value=fake_home):
                farm_detail = discovery._classify_skill_dir_detail(farm_root)
                real_detail = discovery._classify_skill_dir_detail(real_root)
            self.assertTrue(farm_detail.get("is_symlink_farm"))
            self.assertFalse(real_detail.get("is_symlink_farm"))

    def test_command_dirs_cached_with_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            cmd_dir = fake_home / ".claude" / "commands"
            cmd_dir.mkdir(parents=True)
            (cmd_dir / "deploy.md").write_text("# deploy\n", encoding="utf-8")

            with mock.patch.object(Path, "home", return_value=fake_home):
                c1 = discovery._discover_command_dirs(force=True)
                self.assertEqual(len(c1), 1)
                # Add another command dir; cached call still returns 1 until force=True
                cmd_dir2 = fake_home / ".cursor" / "commands"
                cmd_dir2.mkdir(parents=True)
                (cmd_dir2 / "review.md").write_text("# review\n", encoding="utf-8")
                self.assertEqual(len(discovery._discover_command_dirs()), 1)
                self.assertEqual(len(discovery._discover_command_dirs(force=True)), 2)


class TestHostInspectorsCaching(unittest.TestCase):
    def test_npm_global_root_cached_in_memory_and_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_cache = Path(tmp) / "cache"
            fake_proc = mock.MagicMock(returncode=0, stdout="/fake/npm/root\n")
            with mock.patch.object(host_inspectors, "CACHE_DIR", fake_cache), \
                 mock.patch.object(host_inspectors, "_NPM_ROOT_CACHE", None), \
                 mock.patch.object(subprocess, "run", return_value=fake_proc) as run_mock:
                self.assertEqual(host_inspectors._get_npm_global_root(), "/fake/npm/root")
                self.assertEqual(host_inspectors._get_npm_global_root(), "/fake/npm/root")
                self.assertEqual(run_mock.call_count, 1)

                # Clear in-memory cache; should hit disk cache without spawning npm again
                host_inspectors._NPM_ROOT_CACHE = None
                self.assertEqual(host_inspectors._get_npm_global_root(), "/fake/npm/root")
                self.assertEqual(run_mock.call_count, 1)


class TestSourceOpsPerf(unittest.TestCase):
    def test_detect_source_local_reads_git_config_without_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "my-skill"
            (skill_dir / ".git").mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("# test\n", encoding="utf-8")
            (skill_dir / ".git" / "config").write_text(
                '[core]\n\trepositoryformatversion = 0\n'
                '[remote "origin"]\n\turl = https://github.com/octocat/hello-skills.git\n',
                encoding="utf-8",
            )
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("must not spawn git")):
                res = source_ops.detect_source_local(skill_dir)
            self.assertEqual(res["source"], "git-remote")
            self.assertEqual(res["repo"], "octocat/hello-skills")

    def test_detect_source_local_supports_gitdir_file_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            git_real = Path(tmp) / "real_git_dir"
            git_real.mkdir()
            (git_real / "config").write_text(
                '[remote "origin"]\n\turl = git@github.com:org/worktree-repo.git\n',
                encoding="utf-8",
            )
            skill_dir = Path(tmp) / "wt-skill"
            skill_dir.mkdir()
            (skill_dir / ".git").write_text(f"gitdir: {git_real}\n", encoding="utf-8")

            with mock.patch.object(subprocess, "run", side_effect=AssertionError("must not spawn git")):
                res = source_ops.detect_source_local(skill_dir)
            self.assertEqual(res["source"], "git-remote")
            self.assertEqual(res["repo"], "org/worktree-repo")

    def test_read_vercel_skill_lock_cached_by_mtime_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            lock_file = fake_home / ".agents" / ".skill-lock.json"
            lock_file.parent.mkdir(parents=True)
            lock_file.write_text(json.dumps({
                "skills": {
                    "alpha": {"sourceType": "github", "source": "a/b", "ref": "main"},
                    "beta": {"sourceType": "github", "source": "c/d", "ref": "main"},
                }
            }), encoding="utf-8")

            source_ops._VERCEL_LOCK_CACHE.invalidate()
            orig_loader = source_ops._load_vercel_lock_skills
            with mock.patch.object(Path, "home", return_value=fake_home), \
                 mock.patch.object(source_ops, "_load_vercel_lock_skills", wraps=orig_loader) as spy:
                r1 = source_ops.read_vercel_skill_lock(fake_home / ".claude" / "skills" / "alpha")
                r2 = source_ops.read_vercel_skill_lock(fake_home / ".claude" / "skills" / "beta")
                self.assertEqual(r1["source"], "a/b")
                self.assertEqual(r2["source"], "c/d")
                self.assertEqual(spy.call_count, 1)

                # Update lock file -> cache reloads
                lock_file.write_text(json.dumps({
                    "skills": {
                        "alpha": {"sourceType": "github", "source": "x/y", "ref": "dev"},
                    }
                }), encoding="utf-8")
                r3 = source_ops.read_vercel_skill_lock(fake_home / ".claude" / "skills" / "alpha")
                self.assertEqual(r3["source"], "x/y")
                self.assertEqual(spy.call_count, 2)


if __name__ == "__main__":
    unittest.main()
