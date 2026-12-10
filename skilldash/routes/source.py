"""source 域路由 handler:目标库列表/切换、来源 skill 列表/搜索、自定义来源、
GitHub 安装(_steal_skill)、本机插件状态。

从 serve.py 拆出的 mixin。handler 逻辑原样搬出,self 引用不变。运行态缓存
(_targets_cache)封装为 serve 基类的 self._targets_cache_hit/_store;业务函数
(install_skill 等)在 skilldash.source_ops;均无循环依赖。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from skilldash.cache_store import atomic_write_json, get_path_lock
from skilldash.content_hash import check_content_changes
from skilldash.discovery import (
    _agent_from_path,
    _classify_skill_dir_detail,
    _discover_command_dirs,
    _discover_skill_dirs,
    _is_skill_entry,
    _scan_commands,
    _skill_entry_kind,
)
from skilldash.host_inspectors import (
    host_profile_summaries_by_agent,
    load_claude_plugin_state,
    load_mcp_inventory,
)
from skilldash.paths import CACHE_DIR, STATE_DIR
from skilldash.skill_parser import parse_frontmatter
from skilldash.source_ops import (
    agent_name_for_target, install_skill, install_skill_npx,
    detect_source_local, _build_owner_aggregations,
)
from skilldash.understanding import compact_understanding, understand_skill


_INVENTORY_LAYERS = frozenset({
    "plugin-marketplace",
    "plugin-cache",
    "package-cache",
    "backup-snapshot",
})
_INVENTORY_CATEGORIES = frozenset({"marketplace", "cache", "backup"})


def _extract_md_description(md_path: Path, fallback_first_line: bool = False) -> str:
    """Extract description from frontmatter using shared skill_parser."""
    try:
        text = md_path.read_text("utf-8", errors="ignore")[:4000]
        fm, body = parse_frontmatter(text)
        desc = str(fm.get("description") or "").strip()
        if desc:
            return desc
        if fallback_first_line and body:
            for line in body.splitlines():
                line = line.strip().lstrip("#").strip()
                if line and not line.startswith("---"):
                    return line[:160]
    except Exception:
        pass
    return ""


def _cs_log(msg: str) -> None:
    """code-search 诊断日志:append 到 .data/codesearch.log,吞掉所有 IO 错误。

    code_search 打 GitHub API + 缓存 + 限流,出错时召回/确认的关键信号(片段/限流/
    hash 前8位/confirm_error)不落盘就没法定位根因。纯诊断,不影响业务。日志在
    .data/(已 gitignore)。复现后读这个文件区分:remote 空+err 非空=拉取失败(C);
    local/remote 都非空且不同=内容差异(A/B)。
    """
    try:
        log_path = CACHE_DIR.parent / "codesearch.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


READINESS_META = {
    "uninitialized": {"label": "未初始化", "desc": "Agent 目录不存在或完全空"},
    "configured-empty": {"label": "已配置/空", "desc": "有 skills/ 或 mcp.json,但 0 skill"},
    "builtin-only": {"label": "仅内置", "desc": "只有宿主自带 skill"},
    "light": {"label": "轻度使用", "desc": "少量 skill(1-9)"},
    "heavy": {"label": "重度使用", "desc": "10+ skill,或连接器/插件/已启用 MCP 较多"},
}


def _derive_agent_form(agent: str, dirs: list[dict], profile_summary) -> str:
    """Agent 形态:cli / app / ide。

    主信号看路径(目录里带的路径前缀比 agent 名更稳):
    - ~/Library/Application Support/* → app(桌面 App 内置的 skill 数据根)
    - .workbuddy/.codebuddy(buddy family) → app(有 .app bundle,桌面 App)
    - 其他 .xxx dotdir(含 .claude/.codex/.cursor 等)→ cli

    没有目录信息时退回 profile_summary.family;都没有则 cli(默认形态,
    绝大多数 dotdir agent 都是 CLI)。
    """
    summary = profile_summary or {}
    for d in dirs:
        rel = (d.get("rel") or "").lower()
        if "/library/application support/" in rel:
            return "app"
        if "/.workbuddy/" in rel or "/.codebuddy/" in rel:
            return "app"
    family = (summary.get("family") or "").lower()
    if family in ("app", "desktop", "electron"):
        return "app"
    if family in ("ide",):
        return "ide"
    return "cli"


def _extension_breakdown(dirs: list[dict]) -> dict:
    """按 extension_type 聚合每个 Agent 的构成(skill/builtin/plugin/...)。

    只统计 type=='skills' 的目录(commands 目录无 extension_type)。
    返回 dict,key 是已知的 extension_type 取值,value 是 skill 计数和。
    """
    breakdown = {}
    for d in dirs:
        if d.get("type") != "skills":
            continue
        ext = d.get("extension_type") or "unknown"
        breakdown[ext] = breakdown.get(ext, 0) + d.get("count", 0)
    return breakdown


def _derive_group_readiness(dirs, total_skills, profile_summary):
    """Agent 级就绪度:uninitialized / configured-empty / builtin-only / light / heavy。

    用 active_skills(只算 skill/builtin/plugin/connector,排除市场货架 catalog 和缓存)
    反映真实使用程度——total_skills 含库存会把有大 marketplace 的 Agent 全判成 heavy。
    uninitialized 用 total_skills==0(连货架都没有才算真空);configured-empty 是有货架
    但 0 活跃 skill。heavy 条件:10+ 活跃 skill,或连接器/插件运行包多,或已启用 MCP 多。
    详见 docs/skill-model.md 第 7 节。
    """
    summary = profile_summary or {}
    src_count = summary.get("source_root_count", 0)
    mcp_count = summary.get("mcp_server_count", 0)
    mcp_enabled = summary.get("mcp_enabled_count", 0)
    has_user_root = any(d.get("layer") in ("active-root", "user-installed", "app-embedded") for d in dirs)
    has_builtin = any(d.get("extension_type") == "builtin" for d in dirs)
    runtime_extensions = sum(
        d.get("count", 0) for d in dirs
        if d.get("extension_type") in ("connector", "plugin")
    )
    active_skills = sum(
        d.get("count", 0) for d in dirs
        if d.get("extension_type") in ("skill", "builtin", "plugin", "connector")
    )
    if total_skills == 0 and src_count == 0 and mcp_count == 0:
        return "uninitialized"
    if active_skills == 0:
        return "configured-empty"
    if not has_user_root and has_builtin and runtime_extensions == 0:
        return "builtin-only"
    if active_skills >= 10 or runtime_extensions >= 6 or mcp_enabled >= 5:
        return "heavy"
    return "light"


class SourceRoutes:

    def _installed_plugins_api(self):
        self._json_response(self._installed_plugins())

    def _installed_plugins(self):
        """Return Claude plugins installed on this machine."""
        state = load_claude_plugin_state()
        plugins = []
        for plugin_id, records in state.get("installed", {}).items():
            for rec in records:
                plugins.append({
                    "id": plugin_id,
                    "marketplace": plugin_id.split("@")[-1] if "@" in plugin_id else "",
                    "install_path": rec.get("install_path", ""),
                    "version": rec.get("version", ""),
                    "scope": rec.get("scope", ""),
                    "enabled": plugin_id in state.get("enabled", set()),
                })
        return {
            "plugins": plugins,
            "enabled": list(state.get("enabled", set())),
            "marketplaces": list(state.get("marketplaces", {}).keys()),
        }

    def _mcp_inventory_api(self):
        """Cross-agent MCP server inventory (non-sensitive)."""
        self._json_response(load_mcp_inventory())

    def _list_source_skills(self):
        """Return skills or commands in a given source directory (for穿透 browsing)."""
        query = parse_qs(urlparse(self.path).query)
        source_path = query.get("path", [""])[0]
        if not source_path:
            self._json_response({"error": "missing path param"}, status=400)
            return
        # Normalize path placeholders
        home = str(Path.home())
        source_path = source_path.replace("${HOME}", home).replace("$HOME", home)
        if source_path.startswith("~"):
            source_path = str(Path.home() / source_path[2:])
        source_dir = Path(source_path).resolve()
        # 允许 home 下,或 discovery 发现的 macOS app bundle builtin skill(/Applications/*.app/...)
        is_app_builtin = source_dir.is_relative_to(Path("/Applications")) and ".app/" in str(source_dir)
        if not (source_dir.is_relative_to(Path.home()) or is_app_builtin):
            self._json_response({"error": "path must be under home directory or a discovered app bundle"}, status=403)
            return
        if not source_dir.is_dir():
            self._json_response({"error": f"not a dir: {source_path}"}, status=400)
            return

        is_commands = source_dir.name == "commands"
        with_understanding = query.get("understanding", ["0"])[0].lower() in ("1", "true", "yes")
        result = []
        t_parse = time.time()
        if is_commands:
            for f in sorted(source_dir.iterdir()):
                if not f.is_file() or f.suffix != ".md":
                    continue
                description = _extract_md_description(f, fallback_first_line=True)
                result.append({
                    "name": f.stem,
                    "description": description,
                    "kind": "command",
                    "understanding": None,
                })
        else:
            for d in sorted(source_dir.iterdir()):
                if not _is_skill_entry(d, include_broken=True):
                    continue
                skill_md = d / "SKILL.md"
                name = d.name
                kind = _skill_entry_kind(d)
                description = _extract_md_description(skill_md) if skill_md.exists() else ""
                understanding = None
                if with_understanding and skill_md.exists():
                    try:
                        understanding = compact_understanding(understand_skill(d, CACHE_DIR))
                    except Exception:
                        understanding = None
                result.append({
                    "name": name,
                    "description": description,
                    "kind": kind,
                    "understanding": understanding,
                })
        self._json_response({
            "source": str(source_dir).replace(str(Path.home()), "~"),
            "type": "commands" if is_commands else "skills",
            "skills": result,
            "count": len(result),
        })

    def _search_skills(self):
        """Lightweight cross-directory skill name search.

        Only matches skill directory names; does not read SKILL.md content.
        Query: /api/search-skills?q=xxx&limit=50
        """
        query = parse_qs(urlparse(self.path).query)
        q = (query.get("q", [""])[0] or "").strip().lower()
        try:
            limit = min(200, int(query.get("limit", ["50"])[0]))
        except ValueError:
            limit = 50
        if len(q) < 2:
            self._json_response({"error": "query must be at least 2 characters"}, status=400)
            return

        home = Path.home()
        skill_dirs = _discover_skill_dirs()
        current_target = self._current_target() or ""
        current_agent = _agent_from_path(str(current_target)) if current_target else ""

        results = []
        total_matches = 0
        for skills_dir in skill_dirs:
            try:
                for entry in sorted(skills_dir.iterdir()):
                    if not _is_skill_entry(entry, include_broken=True):
                        continue
                    if q not in entry.name.lower():
                        continue
                    total_matches += 1
                    if len(results) >= limit:
                        continue
                    rel = str(skills_dir).replace(str(home), "~")
                    results.append({
                        "name": entry.name,
                        "dir": str(skills_dir),
                        "rel": rel,
                        "agent": _agent_from_path(str(skills_dir)),
                        "category": _classify_skill_dir_detail(skills_dir).get("category", "unknown"),
                        "scope": "project" if "/projects/" in rel else "global",
                        "kind": _skill_entry_kind(entry),
                    })
            except (PermissionError, OSError):
                continue
            if len(results) >= limit:
                break

        grouped = {}
        for r in results:
            grouped.setdefault(r["agent"], []).append(r)

        groups = [
            {"agent": agent, "skills": skills}
            for agent, skills in sorted(
                grouped.items(),
                key=lambda item: (0 if item[0] == current_agent else 1, -len(item[1]))
            )
        ]

        self._json_response({
            "q": q,
            "total_matches": total_matches,
            "returned": len(results),
            "groups": groups,
        })

    def _get_custom_sources(self):
        """Return user-defined custom source paths."""
        self._json_response(self._load_custom_sources())

    def _add_custom_source(self):
        """Add a custom source path. Checks for duplicates against auto-discovered dirs."""
        data = self._read_json() or {}
        new_path = data.get("path", "").strip()
        if not new_path:
            self._json_response({"error": "missing path"}, status=400)
            return
        # Expand ~
        if new_path.startswith("~"):
            new_path = str(Path.home() / new_path[2:])
        p = Path(new_path).resolve()
        if not p.exists():
            self._json_response({"error": f"path does not exist: {new_path}"}, status=400)
            return
        # Must have skills/ subdir or be a skills dir itself
        skills_dir = p / "skills" if p.name != "skills" else p
        if not skills_dir.is_dir():
            self._json_response({"error": f"no skills/ subdir found in {new_path}"}, status=400)
            return
        # Check duplicate against auto-discovered directories (inode-level)
        try:
            new_stat = p.stat()
            new_inode = (new_stat.st_dev, new_stat.st_ino)
            discovered = _discover_skill_dirs()
            for d in discovered:
                try:
                    if d.resolve().stat().st_dev == new_inode[0] and d.resolve().stat().st_ino == new_inode[1]:
                        self._json_response({"ok": True, "path": new_path, "skipped": True,
                                             "message": f"已在自动发现中: {d}"})
                        self._log_history(
                            "add_source",
                            paths=[new_path],
                            count=0,
                            source="custom_sources",
                            status="blocked",
                            detail={"path": new_path, "reason": f"already discovered: {d}"},
                        )
                        return
                except OSError:
                    continue
        except OSError:
            pass
        paths = self._load_custom_sources()
        added = new_path not in paths
        if added:
            paths.append(new_path)
            self._save_custom_sources(paths)
            self._invalidate_runtime_caches()
        self._json_response({"ok": True, "path": new_path, "paths": paths})
        self._log_history(
            "add_source",
            paths=[new_path],
            count=1,
            source="custom_sources",
            status="ok",
            detail={"path": new_path, "added": added},
        )

    def _remove_custom_source(self):
        """Remove a custom source path."""
        query = parse_qs(urlparse(self.path).query)
        rm_path = query.get("path", [""])[0]
        if not rm_path:
            self._json_response({"error": "missing path"}, status=400)
            return
        paths = self._load_custom_sources()
        removed = rm_path in paths
        if removed:
            paths.remove(rm_path)
            self._save_custom_sources(paths)
            self._invalidate_runtime_caches()
        self._json_response({"ok": True, "paths": paths})
        self._log_history(
            "remove_source",
            paths=[rm_path],
            count=1 if removed else 0,
            source="custom_sources",
            status="ok" if removed else "blocked",
            detail={"path": rm_path, "removed": removed},
        )

    def _load_custom_sources(self):
        """Load user-defined custom source paths."""
        try:
            cf = STATE_DIR / "custom-sources.json"
            if cf.exists():
                return json.loads(cf.read_text())
        except Exception:
            pass
        return []

    def _save_custom_sources(self, paths):
        """Save user-defined custom source paths atomically."""
        cf = STATE_DIR / "custom-sources.json"
        with get_path_lock(cf):
            atomic_write_json(cf, paths, indent=2)

    def _list_targets(self):
        """List all discovered skill directories grouped by agent.

        Uses singleflight + thread-safe pre-serialized bytes cache (TTL 180s).
        Default response is compact (targets[] + groups[].dir_indices); pass
        ?full=1 or ?compact=0 for legacy expanded groups[].dirs.
        Optional ?view=active filters out marketplace/cache/backup inventory.
        """
        query = parse_qs(urlparse(self.path).query)
        force_refresh = (
            query.get("refresh", ["0"])[0].lower() in ("1", "true", "yes")
            or query.get("force", ["0"])[0].lower() in ("1", "true", "yes")
        )
        full_param = query.get("full", ["0"])[0].lower() in ("1", "true", "yes")
        compact_param = query.get("compact", [""])[0].lower()
        if full_param or compact_param in ("0", "false", "no"):
            compact = False
        else:
            compact = True
        view = query.get("view", ["all"])[0].lower()
        if view not in ("all", "active"):
            view = "all"

        current = self._current_target()

        def _compute_base():
            home = Path.home()
            skill_dirs = _discover_skill_dirs(force=force_refresh)
            command_dirs = _discover_command_dirs()

            targets = []
            for skills_dir in skill_dirs:
                rel = str(skills_dir).replace(str(home), "~")
                agent = _agent_from_path(str(skills_dir))
                governance = _classify_skill_dir_detail(skills_dir)
                # buddy 组织目录/聚合根(marketplace 容器、skills/connectors 聚合)→ 隐藏,不进 targets
                if governance.get("_buddy_hidden"):
                    continue
                layer = governance.get("layer", "")
                if layer == "shared-link":
                    count = 0
                    broken_links = []
                    try:
                        for d in skills_dir.iterdir():
                            if d.is_symlink() and not d.exists():
                                broken_links.append(d.name)
                    except (PermissionError, OSError):
                        pass
                    governance["broken_symlinks"] = sorted(broken_links)
                    governance["broken_link_count"] = len(broken_links)
                    targets.append({
                        "path": str(skills_dir),
                        "rel": rel,
                        "name": agent,
                        "count": count,
                        "type": "skills",
                        "is_current": False,
                        **governance,
                    })
                    continue
                try:
                    count = 0
                    with os.scandir(skills_dir) as it:
                        for entry in it:
                            try:
                                if (entry.is_dir(follow_symlinks=False) or entry.is_symlink()) and os.path.exists(
                                    os.path.join(entry.path, "SKILL.md")
                                ):
                                    count += 1
                            except OSError:
                                continue
                except (PermissionError, OSError):
                    continue
                if count == 0:
                    continue
                targets.append({
                    "path": str(skills_dir),
                    "rel": rel,
                    "name": agent,
                    "count": count,
                    "type": "skills",
                    "is_current": False,
                    **governance,
                })

            for commands_dir in command_dirs:
                try:
                    count = sum(1 for f in commands_dir.iterdir() if f.is_file() and f.suffix == ".md")
                except (PermissionError, OSError):
                    continue
                if count == 0:
                    continue
                rel = str(commands_dir).replace(str(home), "~")
                agent = _agent_from_path(str(commands_dir))
                targets.append({
                    "path": str(commands_dir),
                    "rel": rel,
                    "name": agent,
                    "count": count,
                    "type": "commands",
                    "is_current": False,
                    "category": "commands",
                    "policy": "review",
                    "layer": "commands",
                    "layer_label": "命令",
                    "policy_label": "复核",
                })

            profile_summaries = host_profile_summaries_by_agent(home)
            return {
                "targets": targets,
                "profile_summaries": profile_summaries,
            }

        entry = self._targets_cache_get_or_compute(
            force_refresh=force_refresh,
            compute_fn=_compute_base,
        )

        def _render_variant():
            base = entry["base"]
            raw_targets = base["targets"]
            profile_summaries = base.get("profile_summaries") or {}
            total_all = len(raw_targets)

            # Apply current-target flag and optional view=active filter without mutating base
            rendered_targets = []
            for t in raw_targets:
                is_cur = t["path"] == current
                if view == "active" and not is_cur:
                    if (t.get("layer") in _INVENTORY_LAYERS
                            or t.get("category") in _INVENTORY_CATEGORIES):
                        continue
                item = dict(t)
                item["is_current"] = is_cur
                rendered_targets.append(item)

            rendered_targets.sort(key=lambda t: (0 if t["is_current"] else 1, -t["count"]))

            grouped = {}
            group_dirs = {}
            for idx, t in enumerate(rendered_targets):
                agent = t["name"]
                if agent not in grouped:
                    grouped[agent] = {
                        "agent": agent,
                        "dir_indices": [],
                        "total_skills": 0,
                        "profile_summary": profile_summaries.get(agent),
                    }
                    group_dirs[agent] = []
                grouped[agent]["dir_indices"].append(idx)
                group_dirs[agent].append(t)
                grouped[agent]["total_skills"] += t["count"]

            for _agent, _g in grouped.items():
                _dirs = group_dirs[_agent]
                _summary = _g.get("profile_summary")
                _r = _derive_group_readiness(_dirs, _g["total_skills"], _summary)
                _g["readiness"] = _r
                _g["readiness_label"] = READINESS_META[_r]["label"]
                _g["profile_family"] = _summary.get("family") if _summary else None
                _g["agent_form"] = _derive_agent_form(_agent, _dirs, _summary)
                _g["extension_breakdown"] = _extension_breakdown(_dirs)
                if not compact:
                    _g["dirs"] = _dirs

            current_agent = next((t["name"] for t in rendered_targets if t["is_current"]), "")
            groups = sorted(
                grouped.values(),
                key=lambda g: (0 if g["agent"] == current_agent else 1, -g["total_skills"]),
            )
            payload = {
                "compact": compact,
                "targets": rendered_targets,
                "groups": groups,
            }
            if view == "active":
                payload["view"] = "active"
                payload["total_all_targets"] = total_all
            return payload

        raw, gz, etag = self._targets_cache_get_rendered(
            entry,
            (current, compact, view),
            _render_variant,
        )
        self._json_bytes_response(raw, gzip_bytes=gz, etag=etag)

    def _source_aggregations(self):
        """GET — 按 owner/repo 聚合有来源的 skill(只读,0 GitHub API)。

        给「按作者/仓库聚合」视图用。只收 category∈{user,project}(同 scan.py),
        每个 skill 调 detect_source_local 三信号;source=='unknown' 跳过。
        3 分钟单飞缓存 + 预序列化 bytes,attach 补来源后失效。
        """
        query = parse_qs(urlparse(self.path).query)
        force_refresh = (
            query.get("refresh", ["0"])[0].lower() in ("1", "true", "yes")
            or query.get("force", ["0"])[0].lower() in ("1", "true", "yes")
        )

        def _compute():
            home = Path.home()
            skill_entries = []
            unknown_skills = []  # source=unknown 的 skill,单独收集喂「未知来源」桶
            for skills_dir in _discover_skill_dirs():
                governance = _classify_skill_dir_detail(skills_dir)
                if governance.get("_buddy_hidden"):
                    continue
                if governance.get("layer") == "shared-link":
                    continue
                if governance.get("layer") == "vendor-bundled":
                    continue
                if governance.get("category", "") not in ("user", "project"):
                    continue
                agent = _agent_from_path(str(skills_dir))
                try:
                    children = list(skills_dir.iterdir())
                except (PermissionError, OSError):
                    continue
                for d in children:
                    if not _is_skill_entry(d, include_broken=True):
                        continue
                    if d.is_symlink():
                        continue
                    skill_md = d / "SKILL.md"
                    if not skill_md.exists():
                        continue
                    name = d.name
                    kind = _skill_entry_kind(d)
                    description = _extract_md_description(skill_md)
                    info = detect_source_local(d)
                    parent_dir = str(skills_dir)
                    entry = {
                        "name": name,
                        "dir": str(d),
                        "parent_dir": parent_dir,
                        "rel": str(d).replace(str(home), "~"),
                        "agent": agent,
                        "kind": kind,
                        "description": description,
                        "source": info.get("source", "unknown"),
                        "repo": info.get("repo", ""),
                        "ref": info.get("ref", ""),
                        "subdir": info.get("subdir", ""),
                    }
                    if info.get("source") == "unknown":
                        if governance.get("layer") == "active-root":
                            unknown_skills.append({
                                "name": name,
                                "dir": str(d),
                                "parent_dir": parent_dir,
                                "rel": str(d).replace(str(home), "~"),
                                "agent": agent,
                                "source": "unknown",
                                "description": description,
                            })
                    else:
                        skill_entries.append(entry)

            result = _build_owner_aggregations(skill_entries)
            result["unknown_skills"] = sorted(unknown_skills, key=lambda x: x["name"])
            result["unknown_count"] = len(unknown_skills)
            result["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            return result

        entry = self._source_aggregations_cache_get_or_compute(
            force_refresh=force_refresh,
            compute_fn=_compute,
        )
        self._json_bytes_response(entry["raw"], gzip_bytes=entry["gz"], etag=entry["etag"])

    def _set_target(self):
        """Switch target — fast scan directly, no bash subprocess."""
        data = self._read_json() or {}
        target_path = data.get("target", "")
        if not target_path:
            self._json_response({"error": "missing target"}, status=400)
            return
        if target_path.startswith("~"):
            target_path = str(Path.home() / target_path[2:])
        # Contain target under home or a discovered app bundle (same口径 as _list_source_skills)
        _tp = Path(target_path)
        _is_app = _tp.is_relative_to(Path("/Applications")) and ".app/" in str(_tp)
        if not (_tp.is_relative_to(Path.home()) or _is_app):
            self._json_response({"error": "target must be under home or an app bundle"}, status=403)
            return
        if not _tp.is_dir():
            self._json_response({"error": f"not a directory: {target_path}"}, status=400)
            return

        # Atomically write to dedicated state file so _current_target picks it up
        home = Path.home()
        rel = str(target_path).replace(str(home), "~")
        ct_file = STATE_DIR / "current-target.json"
        with get_path_lock(ct_file):
            atomic_write_json(
                ct_file,
                {"path": rel, "label": Path(target_path).parent.name},
                indent=2,
            )

        self._log_history(
            "switch_target",
            paths=[rel],
            count=0,
            source="target_switcher",
            status="ok",
            detail={"label": Path(target_path).parent.name},
        )

        # Now do fast scan
        self._fast_scan()

    def _steal_skill(self):
        """Install a skill from GitHub URL — pure Python, no dashboard."""
        data = self._read_json() or {}
        source = data.get("source", "").strip()
        skill_name = data.get("name", "").strip()
        names_raw = data.get("names", [])
        names = None
        if isinstance(names_raw, list):
            names = [str(n).strip() for n in names_raw if str(n).strip()]
            if not names:
                names = None
        if not source:
            self._json_response({"error": "missing source URL"}, status=400)
            return

        target = self._current_target()
        result = install_skill(source, target, preferred_name=skill_name or None, names=names)
        self._json_response(result)
        # Multi-probe responses are not yet installs; skip history.
        if result.get("multi"):
            return
        status = "ok" if result.get("ok") or result.get("success") else "failed"
        installed_names = []
        if result.get("results"):
            installed_names = [r.get("name", "") for r in result["results"] if r.get("ok")]
        count = len(installed_names) if installed_names else (1 if status == "ok" else 0)
        self._log_history(
            "install",
            paths=[result.get("path", "") or source],
            count=count,
            source="steal",
            status=status,
            detail={
                "source": source,
                "name": ", ".join(installed_names) if installed_names else (skill_name or result.get("name", "")),
                "error": result.get("error", ""),
                "batch": bool(result.get("results")),
            },
        )

    def _steal_npx(self):
        """Install skill(s) via Vercel `skills` CLI (npx -y skills add).

        POST body: {package: str, names?: [str]}
          - names 不传 → 探测,返回 {multi: True, candidates, package}
          - names 传 → 装到当前 target 映射的 agent 目录,失败回退 -g

        agent 映射:当前 target 路径 → skills CLI -a 值(claude-code/codex/
        cursor/...);映射不了回退 -g global(~/.agents/skills/)。
        """
        data = self._read_json() or {}
        package = data.get("package", "").strip()
        names_raw = data.get("names", [])
        names = None
        if isinstance(names_raw, list):
            names = [str(n).strip() for n in names_raw if str(n).strip()]
            if not names:
                names = None
        if not package:
            self._json_response({"ok": False, "error": "missing package"}, status=400)
            return

        # agent 映射:当前 target → -a 值;映射不了返回 None → -g global
        target = self._current_target()
        agent = agent_name_for_target(target) if target else None

        result = install_skill_npx(package, agent=agent, skill_names=names)
        self._json_response(result)

        # 探测响应(multi)不算安装,不写 history
        if result.get("multi"):
            return

        status = "ok" if result.get("ok") else "failed"
        installed_names = []
        if result.get("results"):
            installed_names = [r.get("name", "") for r in result["results"] if r.get("ok")]
        count = len(installed_names) if installed_names else 0
        self._log_history(
            "install",
            paths=[package],
            count=count,
            source="npx",
            status=status,
            detail={
                "package": package,
                "agent": agent or "global",
                "name": ", ".join(installed_names) if installed_names else "",
                "error": result.get("error", ""),
                "batch": bool(result.get("results")),
            },
        )

    def _code_search(self):
        """按内容召回候选仓库 + (可选) hash 确认。

        POST body:
          - snippets?: [str]  SKILL.md 独有内容话术(优先 description/标题/罕见句)
          - query?:    str    单个查询(等价于 snippets:[query])
          - skill_dir?: str   本地 skill 目录,confirm=True 时必填
          - confirm?:  bool   对每个候选 confirm_candidate 算 hash 比对

        snippets / query 任一非空即触发 search_candidates。无 GITHUB_TOKEN 时
        后端降级返回 error 结构(不发起 401 请求)。

        安全:skill_dir 必须 is_relative_to(home),与 _serve_preview 同口径;
        写操作(删/复制 target)不走这里,只读本地 SKILL.md 算 hash。
        """
        data = self._read_json() or {}

        snippets = data.get("snippets") or []
        if isinstance(snippets, str):
            snippets = [snippets]
        snippets = [str(s) for s in snippets if str(s).strip()]

        query = str(data.get("query") or "").strip()
        if query and query not in snippets:
            snippets.append(query)

        confirm = bool(data.get("confirm"))
        skill_dir = str(data.get("skill_dir") or "").strip()

        # confirm 要求 skill_dir 且必须在 home 下(安全校验,照抄 _serve_preview)
        confirm_dir_resolved = None
        if confirm:
            if not skill_dir:
                self._json_response(
                    {"error": "confirm requires skill_dir"}, status=400)
                return
            # 支持 ~/ 前缀
            if skill_dir.startswith("~/"):
                skill_dir = str(Path.home() / skill_dir[2:])
            resolved = Path(skill_dir).resolve()
            if not resolved.is_relative_to(Path.home()):
                self._json_response(
                    {"error": "skill_dir must be under home directory"}, status=403)
                return
            confirm_dir_resolved = resolved

        if not snippets:
            self._json_response(
                {"error": "snippets or query required"}, status=400)
            return

        # 延迟 import 避免循环(source_ops import 链已稳,但显式延迟更安全)
        from skilldash.code_search import search_candidates, confirm_candidate

        result = search_candidates(snippets)
        _cs_log(
            f"search dir={skill_dir} snippets_n={len(snippets)} "
            f"snippets={[s[:30] for s in snippets]} "
            f"rate_limited={result.get('rate_limited')} "
            f"searched_n={len(result.get('searched_snippets') or [])} "
            f"skipped_n={len(result.get('skipped') or [])} "
            f"cands={[c.get('repo') for c in (result.get('candidates') or [])]}"
        )
        # 无 token / 限流等降级结构,直接透传
        if "error" in result or "candidates" not in result:
            self._json_response(result)
            return

        candidates = result.get("candidates") or []
        if confirm and confirm_dir_resolved and candidates:
            confirmed = []
            for cand in candidates:
                r = confirm_candidate(cand, confirm_dir_resolved)
                _cs_log(
                    f"confirm repo={cand.get('repo')} path={cand.get('path')} "
                    f"match={r.get('match')} "
                    f"local={(r.get('hash_local') or '')[:8]} "
                    f"remote={(r.get('hash_remote') or '')[:8]} "
                    f"err={r.get('error')}"
                )
                confirmed.append({
                    "repo": cand.get("repo"),
                    "path": cand.get("path"),
                    "html_url": cand.get("html_url"),
                    "matched_snippets": cand.get("matched_snippets"),
                    "hit_count": cand.get("hit_count"),
                    "match": r.get("match"),
                    "hash_local": r.get("hash_local"),
                    "hash_remote": r.get("hash_remote"),
                    "confirm_error": r.get("error"),
                })
            self._json_response({
                "candidates": confirmed,
                "searched_snippets": result.get("searched_snippets"),
                "skipped": result.get("skipped"),
                "rate_limited": result.get("rate_limited"),
                "confirmed": True,
            })
            return

        self._json_response(result)

    def _search_source(self):
        """按 skill 名字搜 GitHub 仓库(来源恢复主路线,2026-06-28):优先 user:<login>
        搜用户自己仓库(通用名也命中,如 stay-awake→stay-awake-skill),全局 fallback。
        替换内容话术搜(/api/code-search)作主入口——按名字比按内容话术命中率高且省 API。
        内容话术搜保留作异步补充(docs/source-recovery.md),不删。

        POST body: {name: skill 名}
        返回 {candidates: [{repo, description, stars, url, is_own}], login}
        """
        body = self._read_json() or {}
        name = self._validate_skill_name(body.get("name") or "")
        if not name:
            self._json_response({"error": "invalid skill name"}, status=400)
            return
        from skilldash.code_search import search_repos_by_name
        self._json_response(search_repos_by_name(name))

    def _probe_source(self):
        """借用 install_skill 解析层(list_repo_skills):给仓库 URL → clone → 列 skills
        + hash 比对本地。来源恢复确认用(不安装),复用解析层不重复造(2026-06-28)。

        POST body: {url: 仓库 URL, skill_dir?: 本地 skill 目录(给则 hash 比对)}
        返回 {ok, repo, ref, commit, skills:[{name, subdir, hash, match}], local_hash}
        """
        body = self._read_json() or {}
        url = (body.get("url") or "").strip()
        if not url:
            self._json_response({"error": "url required"}, status=400)
            return
        skill_dir = (body.get("skill_dir") or "").strip()
        local = None
        if skill_dir:
            if skill_dir.startswith("~/"):
                skill_dir = str(Path.home() / skill_dir[2:])
            resolved = Path(skill_dir).resolve()
            if resolved.is_relative_to(Path.home()):
                local = resolved
        from skilldash.source_ops import list_repo_skills
        self._json_response(list_repo_skills(url, local))

    def _patch_scan_cache_attach(self, skill_path, repo, installed_commit="",
                                 ref="main", subdir="", url=""):
        """attach 成功后同步刷新 scan-result.json 缓存,使刷新页面后状态正确。

        根因:source_status(待补来源)/upstream_sources 是 _run_scan 落盘的缓存
        (CACHE_DIR/scan-result.json)。attach 只写了 .skill-source.env,没动缓存 →
        刷新页面 loadCachedScanResult 读旧缓存,skill 又回到「待补来源」
        (前端 recoverDirs = source_status.filter(s=>s.source==='unknown')),
        上游 tab 也看不到。上一轮 _recoverMarkSolved 只改内存 health,刷新即丢。
        本方法 patch 缓存,让磁盘真相跟上:
          1. source_status 里该 skill 的 source 改 'steal-meta' + repo 填上
             (→ source!=='unknown',不再进 recoverDirs)
          2. upstream_sources 同步为 current(内容已确认一致并写入 commit)或
             baseline_unknown(只登记了来源,尚未建立安装基线)
        scan-result.json 不存在(从未扫描)则跳过,不报错——下次扫描会自然产出正确状态。
        """
        try:
            cf = CACHE_DIR / "scan-result.json"
            if not cf.exists():
                return
            with get_path_lock(cf):
                data = json.loads(cf.read_text("utf-8"))
                name = skill_path.name
                parent = str(skill_path.parent)
                changed = False
                # 1. source_status: dir 存的是父目录(scan.py str(tdir)),name 单独
                for s in data.get("source_status", []):
                    if s.get("name") == name and s.get("dir") == parent:
                        if s.get("source") != "steal-meta" or not s.get("repo"):
                            s["source"] = "steal-meta"
                            s["repo"] = repo
                            changed = True
                # 2. upstream_sources: 更新同一真实 skill 的所有副本；没有则追加。
                ups = data.get("upstream_sources", [])
                status = "current" if installed_commit else "baseline_unknown"
                error = "" if installed_commit else "已记录来源，但未保存本地安装基线"
                matched = False
                for u in ups:
                    canonical = ""
                    if u.get("canonical_dir"):
                        try:
                            canonical = str(Path(u["canonical_dir"]).expanduser().resolve())
                        except Exception:
                            canonical = ""
                    if u.get("name") == name and (u.get("dir") == parent or canonical == str(skill_path)):
                        u.update({
                            "repo": repo,
                            "status": status,
                            "installed_commit": installed_commit,
                            "latest_commit": installed_commit,
                            "error": error,
                            "source": "steal-meta",
                            "ref": ref,
                            "subdir": subdir,
                            "url": url,
                        })
                        matched = True
                        changed = True
                if not matched:
                    ups.append({
                        "name": name,
                        "repo": repo,
                        "status": status,
                        "installed_commit": installed_commit,
                        "latest_commit": installed_commit,
                        "error": error,
                        "dir": parent,
                        "source": "steal-meta",
                        "ref": ref,
                        "subdir": subdir,
                        "url": url,
                        "is_symlink": False,
                        "link_target": "",
                        "canonical_dir": str(skill_path),
                    })
                    data["upstream_sources"] = ups
                    changed = True
                if changed:
                    atomic_write_json(cf, data)
        except Exception:
            pass

    def _patch_scan_cache_remove(self, items):
        """删除 skill 后从 scan-result.json 剔除该 skill,否则「健康检测」页
        残留已删 skill 的 source_status/upstream_sources(要等下次扫描才清)。

        与 _patch_scan_cache_attach 对称:attach 加来源时 patch 进缓存,删除时剔除。
        items: [(name, parent_dir), ...] — parent 是 skill 父目录(scan.py 里
        source_status.dir / upstream_sources.dir 存的就是父目录 str(tdir))。
        scan-result.json 不存在(从未扫描)则跳过。
        """
        if not items:
            return
        try:
            cf = CACHE_DIR / "scan-result.json"
            if not cf.exists():
                return
            with get_path_lock(cf):
                data = json.loads(cf.read_text("utf-8"))
                pairs = set()
                for nm, parent in items:
                    try:
                        pairs.add((nm, str(Path(parent).expanduser().resolve())))
                    except Exception:
                        continue
                if not pairs:
                    return
                changed = False
                for key in ("source_status", "upstream_sources"):
                    arr = data.get(key, [])
                    if not arr:
                        continue
                    new_arr = [s for s in arr if (s.get("name"), s.get("dir")) not in pairs]
                    if len(new_arr) != len(arr):
                        data[key] = new_arr
                        changed = True
                si = data.get("structure_issues", [])
                if si:
                    new_si = []
                    for s in si:
                        sdir = s.get("dir", "")
                        try:
                            spar = str(Path(sdir).parent.resolve()) if sdir else ""
                        except Exception:
                            spar = ""
                        if (s.get("name"), spar) in pairs:
                            changed = True
                            continue
                        new_si.append(s)
                    if len(new_si) != len(si):
                        data["structure_issues"] = new_si
                for dkey in ("duplicates_same_name", "duplicates_identical"):
                    darr = data.get(dkey, [])
                    if not darr:
                        continue
                    new_darr = []
                    for grp in darr:
                        gname = grp.get("name")
                        new_locs = []
                        for l in grp.get("locations", []):
                            ldir = l.get("dir", "")
                            try:
                                lpar = str(Path(ldir).expanduser().resolve()) if ldir else ""
                            except Exception:
                                lpar = ""
                            if (gname, lpar) not in pairs:
                                new_locs.append(l)
                        if len(new_locs) >= 2:
                            grp["locations"] = new_locs
                            new_darr.append(grp)
                    if len(new_darr) != len(darr):
                        data[dkey] = new_darr
                        changed = True
                if changed:
                    atomic_write_json(cf, data)
        except Exception:
            pass

    def _attach_source(self):
        """给已存在的 unknown skill 补来源 meta(写 .skill-source.env)。

        POST body:
          - skill_dir: str  本地 skill 目录(必填,支持 ~/ 前缀)
          - repo:      str  owner/repo(必填)
          - subdir:    str  skill 在仓库内的子目录(可选,默认 '')
          - ref:       str  仓库 ref(可选,默认 'main')
          - url:       str  来源 URL(可选,默认拼 github.com/{repo})

        安全校验:skill_dir 必须 is_relative_to(home)(照抄 _code_search)。
        默认只写一个 .skill-source.env,不动 skill 本体。若调用方已经通过
        /api/probe-source 确认本地 SKILL.md 与仓库内容一致，可同时传入
        installed_commit 建立比较基线；否则明确落为 baseline_unknown，不能
        误判成 outdated。写完清掉该 skill 的 upstream 短路缓存。
        """
        data = self._read_json() or {}

        skill_dir = str(data.get("skill_dir") or "").strip()
        repo = str(data.get("repo") or "").strip()
        if not skill_dir or not repo:
            self._json_response({"error": "skill_dir and repo required"}, status=400)
            return

        # repo 格式校验(owner/repo),防注入
        if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", repo):
            self._json_response({"error": "invalid repo format (owner/repo)"}, status=400)
            return

        # skill_dir 安全校验(照抄 _code_search / _serve_preview)
        if skill_dir.startswith("~/"):
            skill_dir = str(Path.home() / skill_dir[2:])
        resolved = Path(skill_dir).resolve()
        if not resolved.is_relative_to(Path.home()):
            self._json_response({"error": "skill_dir must be under home directory"}, status=403)
            return
        if not resolved.is_dir():
            self._json_response({"error": "skill_dir not found"}, status=404)
            return

        subdir = str(data.get("subdir") or "").strip()
        ref = str(data.get("ref") or "main").strip()
        url = str(data.get("url") or f"https://github.com/{repo}").strip()
        installed_commit = str(data.get("installed_commit") or "").strip().lower()
        if installed_commit and not re.match(r"^[0-9a-f]{40,64}$", installed_commit):
            self._json_response({"error": "invalid installed_commit"}, status=400)
            return

        from skilldash.source_ops import write_source_metadata, invalidate_upstream_hash_cache
        try:
            write_source_metadata(resolved, repo, ref, subdir, url, installed_commit)
            # 清该 skill 的 upstream 短路缓存,下次检测读到新 meta(source=steal-meta)
            invalidate_upstream_hash_cache(resolved)
            # 同步刷新扫描缓存,否则刷新页面读旧缓存 skill 又回「待补来源」、上游看不到
            self._patch_scan_cache_attach(
                resolved, repo, installed_commit=installed_commit,
                ref=ref, subdir=subdir, url=url,
            )
            # 失效按作者聚合缓存:补来源后切 by-author 视图立即看到该 skill
            self._invalidate_source_aggregations_cache()
            self._log_history(
                "attach_source", paths=[str(resolved)], count=1,
                source="attach_source", status="ok",
                detail={"name": resolved.name, "repo": repo,
                        "baseline_established": bool(installed_commit)},
            )
            self._json_response({"ok": True, "source": "steal-meta",
                                 "repo": repo, "subdir": subdir, "ref": ref,
                                 "url": url, "status": "current" if installed_commit else "baseline_unknown",
                                 "installed_commit": installed_commit})
        except Exception as e:
            self._json_response({"error": str(e)}, status=500)
