"""Isolated unit tests for skilldash.skill_search and skill-finder CLI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from skilldash.skill_search import group_by_agent, recent_skills, score_entry, search_skills, tokenize


def _write_skill(root: Path, name: str, desc: str, fm_name: str = "") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    header_name = fm_name or name
    (d / "SKILL.md").write_text(
        f"---\nname: {header_name}\ndescription: {desc}\n---\n\n# {header_name}\nBody.\n",
        encoding="utf-8",
    )
    return d


class TestSkillSearch(unittest.TestCase):
    def test_tokenize_english_and_cjk(self):
        toks = tokenize("视频字幕 pre-commit check")
        self.assertIn("视频", toks)
        self.assertIn("字幕", toks)
        self.assertIn("pre-commit", toks)
        self.assertIn("pre", toks)
        self.assertIn("commit", toks)
        self.assertIn("check", toks)

    def test_search_matches_description_and_ranks_name_higher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".claude" / "skills"
            _write_skill(root, "ffmpeg-helper", "Cut and merge mp4 clips and add subtitles")
            _write_skill(root, "subtitle-pro", "General video helper")
            _write_skill(root, "unrelated", "SQLite backup utility")

            res = search_skills("subtitle", scope="all", skill_dirs=[root])
            names = [h["name"] for h in res["results"]]
            self.assertEqual(names, ["subtitle-pro", "ffmpeg-helper"])
            self.assertGreater(res["results"][0]["score"], res["results"][1]["score"])

    def test_search_matches_chinese_description(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / ".codex" / "skills"
            _write_skill(root, "wx-dl", "下载微信视频号视频与直播回放")
            res = search_skills("下载视频号", scope="all", skill_dirs=[root])
            self.assertEqual(res["returned"], 1)
            self.assertEqual(res["results"][0]["name"], "wx-dl")
            self.assertIn("视频号", res["results"][0]["description"])

    def test_deduplicates_symlinks_preferring_active(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            active_root = base / ".claude" / "skills"
            cache_root = base / ".claude" / "plugins" / "cache" / "demo" / "skills"
            real_skill = _write_skill(active_root, "shared-tool", "Cross-agent deployment helper")
            cache_root.mkdir(parents=True, exist_ok=True)
            os.symlink(real_skill, cache_root / "shared-tool")

            def fake_detail(p):
                is_act = str(p) == str(active_root)
                return {
                    "agent": "Claude Code",
                    "category": "user" if is_act else "cache",
                    "active": is_act,
                }

            with patch("skilldash.skill_search._dir_detail", side_effect=fake_detail):
                res = search_skills("deployment", scope="all", skill_dirs=[cache_root, active_root])
            self.assertEqual(res["total_matches"], 1)
            hit = res["results"][0]
            self.assertEqual(hit["dir"], str(active_root))
            self.assertTrue(hit["active"])
            self.assertEqual(len(hit["copies"]), 1)

    def test_group_by_agent_pins_current_first(self):
        rows = [
            {"name": "a", "agent": "Codex", "score": 90},
            {"name": "b", "agent": "Claude Code", "score": 40},
        ]
        groups = group_by_agent(rows, current_agent="Claude Code")
        self.assertEqual(groups[0]["agent"], "Claude Code")

    def test_score_entry_exact_vs_partial(self):
        s_exact = score_entry("git-sync", "sync repos", "git-sync", tokenize("git-sync"))
        s_desc = score_entry("helper", "runs git-sync daily", "git-sync", tokenize("git-sync"))
        self.assertGreater(s_exact, s_desc)

    def test_recent_skills_sorts_newest_and_marks_in_current(self):
        import time
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dir_a = base / ".claude" / "skills"
            dir_b = base / ".codex" / "skills"
            s_old = _write_skill(dir_a, "old-skill", "Older skill")
            s_new = _write_skill(dir_b, "new-skill", "Brand new skill")
            now = time.time()
            os.utime(s_old / "SKILL.md", (now - 10 * 86400, now - 10 * 86400))
            os.utime(s_new / "SKILL.md", (now - 3600, now - 3600))

            def fake_detail(p):
                ag = "Claude Code" if str(p) == str(dir_a) else "Codex"
                return {"agent": ag, "category": "user", "active": True}

            with patch("skilldash.skill_search._dir_detail", side_effect=fake_detail):
                res = recent_skills(days=30, scope="active", skill_dirs=[dir_a, dir_b], current_dir=str(dir_a))
            self.assertEqual([s["name"] for s in res["skills"]], ["new-skill", "old-skill"])
            self.assertFalse(res["skills"][0]["in_current"])
            self.assertTrue(res["skills"][1]["in_current"])
            self.assertEqual(res["counts"]["d1"], 1)
            self.assertEqual(res["counts"]["d7"], 1)
            self.assertEqual(res["counts"]["d30"], 2)

            with patch("skilldash.skill_search._dir_detail", side_effect=fake_detail):
                res_7d = recent_skills(days=7, scope="active", skill_dirs=[dir_a, dir_b], current_dir=str(dir_a))
            self.assertEqual([s["name"] for s in res_7d["skills"]], ["new-skill"])

            with patch("skilldash.skill_search._dir_detail", side_effect=fake_detail):
                res_8_30 = recent_skills(days=30, min_days=7, scope="active", skill_dirs=[dir_a, dir_b], current_dir=str(dir_a))
            self.assertEqual([s["name"] for s in res_8_30["skills"]], ["old-skill"])
            self.assertEqual(res_8_30["counts"]["d8_30"], 1)
            self.assertEqual(res_8_30["skills"][0]["in_current_kind"], "entity")

    def test_cli_help_runs_cleanly(self):
        cli = Path(__file__).resolve().parent.parent / "skills" / "skill-finder" / "scripts" / "find.py"
        proc = subprocess.run(
            [sys.executable, str(cli), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn("--scope", proc.stdout)
        self.assertIn("--json", proc.stdout)


if __name__ == "__main__":
    unittest.main()
