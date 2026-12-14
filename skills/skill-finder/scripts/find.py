#!/usr/bin/env python3
"""Cross-agent local skill finder CLI.

Reuses `skilldash.skill_search` from Skill Dashboard with zero extra deps.
Default scope is `active` (currently-loaded/user/builtin skills) for safety;
pass `--scope all` to include marketplace/cache directories.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _bootstrap_repo() -> Path:
    candidates: list[Path] = []
    env_home = os.environ.get("SKILL_DASHBOARD_HOME", "").strip()
    if env_home:
        candidates.append(Path(env_home).expanduser())
    here = Path(__file__).resolve()
    # skills/skill-finder/scripts/find.py -> repo root is parents[3]
    if len(here.parents) >= 4:
        candidates.append(here.parents[3])
    candidates.append(Path.home() / "Projects" / "skill-dashboard")
    candidates.append(Path.home() / "projects" / "skill-dashboard")
    for root in candidates:
        if (root / "skilldash" / "skill_search.py").is_file():
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            return root
    raise SystemExit(
        "skilldash package not found. Set SKILL_DASHBOARD_HOME to your skill-dashboard repo path."
    )


def _compact_hit(hit: dict, desc_limit: int = 180) -> dict:
    desc = hit.get("description") or ""
    if len(desc) > desc_limit:
        desc = desc[: desc_limit - 1].rstrip() + "…"
    out = {
        "name": hit["name"],
        "agent": hit["agent"],
        "active": bool(hit.get("active")),
        "score": hit.get("score", 0),
        "description": desc,
        "skill_md": hit["skill_md"],
        "dir": hit["rel"],
    }
    if hit.get("copy_agents"):
        out["also_in"] = hit["copy_agents"]
    return out


def _print_table(payload: dict) -> None:
    hits = payload["results"]
    print(
        f'Query: "{payload["q"]}" | scope={payload["scope"]} | '
        f'{payload["returned"]}/{payload["total_matches"]} matches'
    )
    if not hits:
        print("No matching skills found. Try broader keywords or `--scope all`.")
        return
    for i, h in enumerate(hits, 1):
        also = f" (+{', '.join(h['also_in'])})" if h.get("also_in") else ""
        tag = "" if h["active"] else " [inventory]"
        print(f"\n{i}. {h['name']}  [{h['agent']}{also}]{tag}  score={h['score']}")
        if h["description"]:
            print(f"   {h['description']}")
        print(f"   {h['skill_md']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Search local skills across all installed AI agents by name & description."
    )
    parser.add_argument("query", nargs="+", help="Task description or keywords to search for")
    parser.add_argument(
        "--scope",
        choices=("active", "all"),
        default="active",
        help="active = user/builtin/enabled skills (default, safer); all = include marketplace/cache",
    )
    parser.add_argument("--limit", type=int, default=20, help="Max results to return (default: 20)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit compact JSON for agents")
    parser.add_argument(
        "--desc-limit", type=int, default=180, help="Max description chars per hit (default: 180)"
    )
    args = parser.parse_args(argv)

    _bootstrap_repo()
    from skilldash.skill_search import search_skills

    query = " ".join(args.query).strip()
    raw = search_skills(query, scope=args.scope, limit=max(1, min(args.limit, 100)))
    payload = {
        "q": raw["q"],
        "scope": raw["scope"],
        "total_matches": raw["total_matches"],
        "returned": raw["returned"],
        "results": [_compact_hit(h, args.desc_limit) for h in raw["results"]],
    }
    if args.as_json:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    else:
        _print_table(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
