"""Cross-directory skill search by name + description (zero-dependency).

Single source of truth for `/api/search-skills` and the `skill-finder` CLI
(`python3 -m skilldash.find`). Offline keyword scoring only — no LLM tokens,
no embeddings. Callers (UI or an agent) do any semantic re-ranking themselves.

Copies of the same skill that resolve to one real SKILL.md (symlink farms,
cross-agent mirrors) are collapsed into one hit with `copies` listing the
other locations, preferring an active (currently-loaded) location.
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from skilldash.skill_parser import parse_frontmatter

_ENTRY_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}
_DETAIL_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()
_READ_LIMIT = 6000
_CJK_RE = re.compile(r"[\u3400-\u9fff]+")
_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_STOP = frozenset({"a", "an", "the", "to", "of", "and", "or", "for", "in", "on", "with",
                   "skill", "skills", "我", "的", "了", "一个", "帮我", "怎么", "如何"})


def tokenize(query: str) -> list[str]:
    """Latin words + CJK runs and their bigrams, lowercased, deduplicated."""
    q = (query or "").lower()
    tokens: list[str] = []
    for w in _LATIN_RE.findall(q):
        w = w.strip("._+-")
        if len(w) >= 2 and w not in _STOP:
            tokens.append(w)
            # split compound names like "pre-commit" / "web_search" into parts too
            for part in re.split(r"[._+-]", w):
                if len(part) >= 3 and part != w and part not in _STOP:
                    tokens.append(part)
    for run in _CJK_RE.findall(q):
        if run in _STOP:
            continue
        if len(run) <= 2:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    seen, out = set(), []
    for t in tokens:
        if t not in seen and t not in _STOP:
            seen.add(t)
            out.append(t)
    return out


def score_entry(name: str, description: str, query: str, tokens: list[str]) -> float:
    """Keyword relevance score; 0 means no match."""
    n = (name or "").lower()
    d = (description or "").lower()
    q = (query or "").strip().lower()
    score = 0.0
    if q:
        if n == q:
            score += 120
        elif q in n:
            score += 60
        if len(q) >= 3 and q in d:
            score += 25
    if not tokens:
        return score
    hit = 0
    for t in tokens:
        t_hit = False
        if t in n:
            score += 30 if (n == t or n.startswith(t)) else 20
            t_hit = True
        if t in d:
            score += 8 + min(d.count(t) - 1, 3) * 2
            t_hit = True
        hit += t_hit
    if hit == 0:
        return score
    coverage = hit / len(tokens)
    # reward hits that cover most query terms, punish single stray matches
    return score * (0.35 + 0.65 * coverage)


def _read_entry(skill_dir: Path) -> dict | None:
    md = skill_dir / "SKILL.md"
    try:
        st = md.stat()
    except OSError:
        return None
    sig = (st.st_mtime_ns, st.st_size)
    key = str(skill_dir)
    with _CACHE_LOCK:
        hit = _ENTRY_CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1]
    try:
        with open(md, encoding="utf-8", errors="ignore") as f:
            text = f.read(_READ_LIMIT)
        fm, _body = parse_frontmatter(text)
        real = os.path.realpath(md)
    except OSError:
        return None
    entry = {
        "fm_name": str(fm.get("name") or "").strip(),
        "description": " ".join(str(fm.get("description") or "").split()),
        "real": real,
        "mtime": float(st.st_mtime),
    }
    with _CACHE_LOCK:
        _ENTRY_CACHE[key] = (sig, entry)
    return entry


def _dir_detail(skills_dir: Path) -> dict:
    from skilldash.discovery import _agent_from_path, _classify_skill_dir_detail, _target_is_active
    key = str(skills_dir)
    with _CACHE_LOCK:
        if key in _DETAIL_CACHE:
            return _DETAIL_CACHE[key]
    try:
        detail = _classify_skill_dir_detail(skills_dir)
    except Exception:
        detail = {}
    info = {
        "agent": _agent_from_path(key),
        "category": detail.get("category", "unknown"),
        "active": bool(_target_is_active(detail)),
        "is_symlink_farm": bool(detail.get("is_symlink_farm")),
    }
    with _CACHE_LOCK:
        _DETAIL_CACHE[key] = info
    return info


def search_skills(query: str, *, scope: str = "all", limit: int = 50,
                  skill_dirs=None, current_dir: str = "") -> dict:
    """Search all discovered skill roots.

    scope: "active" (only currently-loaded sources) or "all" (incl. marketplace/cache).
    skill_dirs: override discovered roots (tests); each is a dir containing skill subdirs.
    """
    q = (query or "").strip()
    tokens = tokenize(q)
    if skill_dirs is None:
        from skilldash.discovery import _discover_skill_dirs
        skill_dirs = _discover_skill_dirs()
    home = str(Path.home())
    by_real: dict[str, dict] = {}
    for root in skill_dirs:
        root = Path(root)
        info = _dir_detail(root)
        if scope == "active" and not (info["active"] or info["category"] == "project"):
            continue
        try:
            children = list(os.scandir(root))
        except OSError:
            continue
        for child in children:
            if child.name.startswith("."):
                continue
            entry = _read_entry(Path(child.path))
            if entry is None:
                continue
            name = child.name
            s = score_entry(name, entry["description"], q, tokens)
            if entry["fm_name"] and entry["fm_name"].lower() != name.lower():
                s = max(s, score_entry(entry["fm_name"], entry["description"], q, tokens))
            if s <= 0:
                continue
            if info["active"]:
                s += 4
            if current_dir and str(root) == current_dir:
                s += 6
            loc = {
                "dir": str(root),
                "rel": str(root).replace(home, "~", 1),
                "agent": info["agent"],
                "active": info["active"],
                "category": info["category"],
            }
            prev = by_real.get(entry["real"])
            if prev is None:
                by_real[entry["real"]] = {
                    "name": name,
                    "description": entry["description"],
                    "skill_md": os.path.join(child.path, "SKILL.md"),
                    "score": round(s, 1),
                    **loc,
                    "copies": [],
                }
                continue
            better = (loc["active"] and not prev["active"]) or (
                loc["active"] == prev["active"] and s > prev["score"])
            if better:
                old = {k: prev[k] for k in ("dir", "rel", "agent", "active", "category")}
                prev.update(loc)
                prev["name"] = name
                prev["skill_md"] = os.path.join(child.path, "SKILL.md")
                prev["copies"].append(old)
            else:
                prev["copies"].append(loc)
            prev["score"] = round(max(prev["score"], s), 1)
    hits = sorted(by_real.values(), key=lambda h: (-h["score"], h["name"].lower()))
    total = len(hits)
    hits = hits[:max(1, int(limit))]
    for h in hits:
        h["copy_agents"] = sorted({c["agent"] for c in h["copies"] if c["agent"] != h["agent"]})
    return {"q": q, "tokens": tokens, "scope": scope, "total_matches": total,
            "returned": len(hits), "results": hits}


def group_by_agent(results: list[dict], current_agent: str = "") -> list[dict]:
    grouped: dict[str, list[dict]] = {}
    for r in results:
        grouped.setdefault(r["agent"], []).append(r)
    return [
        {"agent": agent, "skills": items}
        for agent, items in sorted(
            grouped.items(),
            key=lambda kv: (0 if kv[0] == current_agent else 1, -max(i["score"] for i in kv[1])),
        )
    ]


def recent_skills(*, days: int = 7, min_days: int = 0, scope: str = "active", limit: int = 150,
                  skill_dirs=None, current_dir: str = "") -> dict:
    """List recently created/modified skills aggregated by skill name, newest first.

    Aggregates all copies/symlinks of the same skill name into one row with:
    - `locations`: every app/dir where it is installed and its `kind` (`entity` | `symlink`)
    - `target_apps`: core active user-root app directories for 1-click cherry-pick matrix
    - `in_current` + `in_current_kind` for the locked/current target directory

    Window semantics (rolling from `now`):
    - days > 0, min_days == 0: mtime >= now - days * 86400 (e.g. 24h, 7d)
    - days > 0, min_days > 0:  now - days * 86400 <= mtime < now - min_days * 86400 (e.g. 8–30d)
    - days == 0:               all time
    """
    if skill_dirs is None:
        from skilldash.discovery import _discover_skill_dirs
        skill_dirs = _discover_skill_dirs()
    home = str(Path.home())
    cur_norm = str(Path(current_dir).expanduser().resolve()) if current_dir else ""
    now = time.time()

    by_name: dict[str, dict] = {}
    app_roots: dict[str, dict] = {}  # agent -> primary user-root dir info

    current_names: dict[str, str] = {}
    if cur_norm and os.path.isdir(cur_norm):
        try:
            for c in os.scandir(cur_norm):
                if c.name.startswith("."):
                    continue
                if (Path(c.path) / "SKILL.md").exists():
                    current_names[c.name.lower()] = "symlink" if c.is_symlink() else "entity"
        except OSError:
            pass

    for root in skill_dirs:
        root = Path(root)
        info = _dir_detail(root)
        if scope == "active" and not (info["active"] or info["category"] == "project"):
            continue
        try:
            root_resolved = str(root.resolve())
        except OSError:
            root_resolved = str(root)
        is_cur_root = bool(cur_norm and root_resolved == cur_norm)
        try:
            children = list(os.scandir(root))
        except OSError:
            continue

        valid_count = 0
        rel_root = str(root).replace(home, "~", 1)
        for child in children:
            if child.name.startswith("."):
                continue
            entry = _read_entry(Path(child.path))
            if entry is None:
                continue
            valid_count += 1
            child_kind = "symlink" if child.is_symlink() else "entity"
            loc = {
                "dir": str(root),
                "rel": rel_root,
                "agent": info["agent"],
                "active": info["active"],
                "category": info["category"],
                "kind": child_kind,
                "skill_dir": child.path,
            }
            nkey = child.name.lower()
            prev = by_name.get(nkey)
            if prev is None:
                by_name[nkey] = {
                    "name": child.name,
                    "description": entry["description"],
                    "skill_dir": child.path,
                    "skill_md": os.path.join(child.path, "SKILL.md"),
                    "mtime": entry["mtime"],
                    "in_current": is_cur_root,
                    "in_current_kind": child_kind if is_cur_root else "",
                    "dir": str(root),
                    "rel": rel_root,
                    "agent": info["agent"],
                    "active": info["active"],
                    "category": info["category"],
                    "kind": child_kind,
                    "locations": [loc],
                }
                continue

            # Deduplicate identical dir entry; otherwise append location
            if not any(x["dir"] == loc["dir"] for x in prev["locations"]):
                prev["locations"].append(loc)
            if is_cur_root:
                prev["in_current"] = True
                prev["in_current_kind"] = child_kind
            if not prev["description"] and entry["description"]:
                prev["description"] = entry["description"]
            # Prefer entity over symlink as canonical source dir; then active over inactive
            prev_rank = (1 if prev["kind"] == "entity" else 0, 1 if prev["active"] else 0)
            cur_rank = (1 if child_kind == "entity" else 0, 1 if info["active"] else 0)
            if cur_rank > prev_rank:
                prev["dir"] = str(root)
                prev["rel"] = rel_root
                prev["agent"] = info["agent"]
                prev["active"] = info["active"]
                prev["category"] = info["category"]
                prev["kind"] = child_kind
                prev["skill_dir"] = child.path
                prev["skill_md"] = os.path.join(child.path, "SKILL.md")
            if entry["mtime"] > prev["mtime"]:
                prev["mtime"] = entry["mtime"]

        # Record user-root dirs as candidate target_apps (skip tiny/farm/builtin/plugin caches)
        is_user_root = info["category"] == "user" and not info.get("is_symlink_farm")
        if is_user_root and valid_count > 0:
            ag = info["agent"]
            prev_app = app_roots.get(ag)
            if prev_app is None or valid_count > prev_app["count"] or is_cur_root:
                app_roots[ag] = {
                    "agent": ag,
                    "dir": str(root),
                    "rel": rel_root,
                    "count": valid_count,
                    "is_current": is_cur_root,
                }

    all_items = sorted(by_name.values(), key=lambda h: (-h["mtime"], h["name"].lower()))
    for h in all_items:
        nkey = h["name"].lower()
        if not h["in_current"] and nkey in current_names:
            h["in_current"] = True
            h["in_current_kind"] = current_names[nkey]
        h["entity_count"] = sum(1 for x in h["locations"] if x["kind"] == "entity")
        h["symlink_count"] = sum(1 for x in h["locations"] if x["kind"] == "symlink")
        h["copy_agents"] = sorted({x["agent"] for x in h["locations"] if x["agent"] != h["agent"]})

    d1_cut, d7_cut, d30_cut = now - 86400, now - 7 * 86400, now - 30 * 86400
    d1_cnt = sum(1 for h in all_items if h["mtime"] >= d1_cut)
    d7_cnt = sum(1 for h in all_items if h["mtime"] >= d7_cut)
    d30_cnt = sum(1 for h in all_items if h["mtime"] >= d30_cut)
    counts = {
        "d1": d1_cnt,
        "d7": d7_cnt,
        "d8_30": max(0, d30_cnt - d7_cnt),
        "d30": d30_cnt,
        "all": len(all_items),
    }

    if days and days > 0:
        low_cut = now - days * 86400
        if min_days and 0 < min_days < days:
            high_cut = now - min_days * 86400
            filtered = [h for h in all_items if low_cut <= h["mtime"] < high_cut]
        else:
            filtered = [h for h in all_items if h["mtime"] >= low_cut]
    else:
        filtered = all_items

    agent_counts: dict[str, int] = {}
    for h in filtered:
        for ag in {x["agent"] for x in h["locations"]}:
            agent_counts[ag] = agent_counts.get(ag, 0) + 1
    agents = [
        {"agent": ag, "count": cnt}
        for ag, cnt in sorted(agent_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))
    ]

    target_apps = sorted(
        app_roots.values(),
        key=lambda a: (0 if a["is_current"] else 1, -a["count"], a["agent"].lower()),
    )[:10]

    total = len(filtered)
    sliced = filtered[:max(1, int(limit))]

    return {
        "scope": scope,
        "days": days,
        "min_days": min_days,
        "now": now,
        "total": total,
        "returned": len(sliced),
        "counts": counts,
        "agents": agents,
        "target_apps": target_apps,
        "skills": sliced,
    }
