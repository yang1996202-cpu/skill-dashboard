"""Skill directory discovery and governance classification."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .cache_store import SingleFlight, atomic_write_json
from .classification import _classify_skill, _read_skill_description
from .host_inspectors import known_host_app_skill_roots, plugin_context_for_dir
from .paths import CACHE_DIR, STATE_DIR


DEFAULT_CONFIG_PATH = Path.home() / ".config" / "skill-dashboard" / "config.json"


# ── Skill entry 判定(从 serve.py 移入:纯路径判定,跨域 handler 复用)──
def _skill_marker_exists(skill_dir):
    """True for a real SKILL.md or a broken SKILL.md symlink."""
    marker = Path(skill_dir) / "SKILL.md"
    return marker.exists() or marker.is_symlink()


def _is_skill_entry(skill_dir, include_broken=False):
    """Return whether a path is a skill entry the UI should manage.

    Broken symlinks do not have readable SKILL.md, but they are still cleanup
    residues in a skills directory and should be removable through the UI.
    """
    p = Path(skill_dir)
    if p.is_symlink():
        return include_broken or (p / "SKILL.md").exists()
    if not p.is_dir():
        return False
    return (p / "SKILL.md").exists() or (include_broken and (p / "SKILL.md").is_symlink())


def _skill_entry_kind(skill_dir):
    p = Path(skill_dir)
    marker = p / "SKILL.md"
    if p.is_symlink():
        return "symlink" if p.exists() else "broken_symlink"
    if marker.is_symlink() and not marker.exists():
        return "broken_skill_link"
    return "entity"


# Discovery is I/O heavy; cache results for a short TTL to avoid rescanning the
# whole home directory on every API call. Callers like /api/targets already cache
# at the HTTP layer, but lower-level functions (cleanup plan, execution plan,
# overlap scan) need a shared in-memory cache to avoid duplicate work.
_DISCOVER_SKILL_DIRS_CACHE = None
_DISCOVER_SKILL_DIRS_CACHE_TS = 0
_DISCOVER_SKILL_DIRS_CACHE_HOME = None
_DISCOVER_SKILL_DIRS_TTL = 60  # seconds
_DISCOVER_CACHE_LOCK = threading.Lock()
_DISCOVER_FLIGHT = SingleFlight()
_BG_REFRESH_LOCK = threading.Lock()
_BG_REFRESH_ACTIVE: set[str] = set()
_DISCOVER_INDEX_VERSION = 1
_DISCOVER_INDEX_FILENAME = "discovery-index.json"
_PROCESS_HOME = str(Path.home().resolve())
_DEFAULT_CACHE_DIR = CACHE_DIR

_DISCOVER_COMMAND_DIRS_CACHE = None
_DISCOVER_COMMAND_DIRS_CACHE_TS = 0
_DISCOVER_COMMAND_DIRS_CACHE_HOME = None
_DISCOVER_COMMAND_DIRS_TTL = 60  # seconds
_COMMAND_CACHE_LOCK = threading.Lock()
_COMMAND_FLIGHT = SingleFlight()

_GLOBAL_CATS_FLIGHT = SingleFlight()

# Heavy non-agent top-level dot-dirs under ~ that NEVER contain agent skills.
_SHALLOW_SKIP = {
    ".Trash", ".cache", ".git",
    ".bun", ".npm", ".npm-global", ".npm-cache", ".nvm", ".cargo", ".rustup",
    ".local", ".pyenv", ".conda", ".gradle", ".m2", ".docker", ".orbstack",
    ".vscode-server", ".oh-my-zsh", ".android", ".cocoapods", ".pub-cache",
    ".pnpm-store", ".pnpm", ".yarn", ".venv", "venv", "node_modules",
    "__pycache__", ".go", ".gem", ".rbenv", ".nodenv", ".fnm", ".volta",
    ".sdkman", ".jenv", ".asdf", ".mise", ".nix-profile", ".minikube",
    ".kube", ".terraform.d", ".aws", ".gcloud", ".ssh", ".gnupg", ".cups",
    ".zsh_sessions", ".bash_sessions", ".matplotlib", ".ipython", ".jupyter",
    ".keras", ".torch", ".huggingface", ".ollama", ".lmstudio", ".playwright",
    ".puppeteer", ".cypress", ".electron", ".electron-gyp", ".node-gyp",
    ".deno", ".swiftpm", ".dart-tool", ".flutter", ".pub", ".nuget", ".dotnet",
    ".sonar", ".sbt", ".ivy2", ".lein", ".cabal", ".stack", ".opam", ".mix",
    ".hex", ".cpan", ".perlbrew", ".spicetify", ".steam", ".wine",
    ".vagrant.d", ".virtualbox",
}

# Directories skipped at any depth during recursive walks.
_SKIP_DEEP = {
    ".git", ".Trash", "node_modules", "__pycache__", "venv", ".venv",
    "env", "dist", "build", "logs", ".cache", ".npm", "Library",
    ".snapshots", ".tmp", ".temp",
    "target", ".next", ".nuxt", ".turbo", ".parcel-cache",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox",
    "coverage", ".gradle", ".m2", "Pods", ".dart_tool",
}

# Heavy runtime/session/log/blob/cache subtrees directly inside agent dot-dirs.
_AGENT_RUNTIME_SUBTREE_SKIP = {
    "binaries", "blobs", "cache", "logs", "log", "tmp",
    "sessions", "session-env", "shell-snapshots", "shell_snapshots",
    "file-history", "traces", "telemetry", "transcripts",
    "usage-data", "usage-data-zh", "paste-cache", "debug",
    "diagnostics", "audit-log", "local_storage", "storage",
    "clipboard-images", "knowledge-upload-tmp", "tasks", "todos",
    "memory", "memery", "memories", "plans", "wbipc", "ipc",
    "sqlite", "browser", "media", "generated_images", "node_repl",
    "visualizations", "thread-writer-locks", "rollout-migrations",
    "process_manager", "dictation-history", "computer-use",
    "ambient-suggestions", "ai-tracking", "devices", "locks",
    "nodes", "cron", "credentials", "identity", "tui", "canvas",
    "session-delivery-queue", "editor-sdk-sandbox-ws",
    "editor-sdk-static-cache", "file-tree-manifests",
    "changes-detail", "changes-index", "space-history",
    "product-snapshots", "automation-backups", "cloudstudio-deploy-history",
    "unified-asset", "user-display", "plugin-account-state",
    "plugin-marketplace-state-new", "extension-registry",
    "claw-state", "cli-env", "agent-cli-prompt-vars",
    "skill-cloud-sync", "tencent-docx", "security",
    "ide", "handoffs", "statusline", "teams", "state",
    ".migration-history", ".runtime", ".workbuddy-sqlite-migrations",
}

# Agent-specific heavy top-level subtrees that never hold skills
# (note: .openclaw/workspace is intentionally NOT skipped because .openclaw/workspace/skills is real).
_PER_AGENT_TOP_SKIP = {
    ".workbuddy": {"workspace", "projects", "app", "external-packages"},
    ".codebuddy": {"workspace", "projects", "app"},
    ".claude": {"projects", "downloads", "skill-gallery"},
    ".cursor": {"projects"},
}


EXTENSION_TYPE_META = {
    "skill": {"label": "裸技能", "short": "skill"},
    "builtin": {"label": "宿主内置", "short": "builtin"},
    "plugin": {"label": "插件包内", "short": "plugin"},
    "connector": {"label": "连接器内", "short": "connector"},
    "catalog": {"label": "市场货架", "short": "catalog"},
    "cache": {"label": "缓存/备份", "short": "cache"},
    "agent": {"label": "子智能体", "short": "agent"},
    "unknown": {"label": "未知载体", "short": "unknown"},
}


def _read_skill_dashboard_config():
    """Load user config from default path or legacy home-level JSON."""
    # 1. Default XDG-style config
    if DEFAULT_CONFIG_PATH.exists():
        try:
            return json.loads(DEFAULT_CONFIG_PATH.read_text("utf-8"))
        except Exception:
            pass
    # 2. Legacy home-level config
    legacy = Path.home() / ".skill-dashboard.json"
    if legacy.exists():
        try:
            return json.loads(legacy.read_text("utf-8"))
        except Exception:
            pass
    return {}


def _env_roots(var_name):
    """Parse colon-separated path list from environment variable."""
    value = os.environ.get(var_name, "")
    return [p.strip() for p in value.split(os.pathsep) if p.strip()]



def _agent_from_path(dir_path):
    """Infer agent name from directory path."""
    p = str(dir_path)
    parts_tuple = Path(p).parts
    # macOS app-embedded agents: ~/Library/Application Support/<app>/...
    # 取 app 名首段美化(kimi-desktop→Kimi, CherryStudio→CherryStudio),
    # 否则会 fallback 到路径末段 skills/Skills。
    if "/Library/Application Support/" in p:
        rel = p.split("/Library/Application Support/", 1)[1]
        app = rel.split("/", 1)[0]
        first = app.split("-")[0]
        if first:
            return first[:1].upper() + first[1:]
    if "WorkBuddy.app" in p or "/.workbuddy/" in p or p.endswith("/.workbuddy/skills"):
        return "WorkBuddy"
    if "CodeBuddy" in p or "/.codebuddy/" in p or p.endswith("/.codebuddy/skills"):
        return "CodeBuddy"
    # Path-segment-exact dotdir → agent name mapping. 子串匹配会让
    # `.openclaw-autoclaw` 也叫 OpenClaw,故必须用 parts 精确比对。
    agents = [
        (".claude", "Claude Code"), (".workbuddy", "WorkBuddy"), (".hermes", "Hermes"),
        (".agents", "通用 Agents"), (".codex", "Codex"), (".cursor", "Cursor"),
        (".alice", "Alice"), (".openclaw", "OpenClaw"), (".cc-switch", "CC-Switch"),
        (".qclaw", "QClaw"), (".cola", "Cola"), (".codebuddy", "CodeBuddy"),
    ]
    for dotdir, name in agents:
        if dotdir in parts_tuple:
            # .openclaw-autoclaw 是另一个产品,单独映射(它也含 .openclaw 子串但作为独立段)
            if dotdir == ".openclaw":
                # 检查是否其实是 .openclaw-autoclaw 段
                for seg in parts_tuple:
                    if seg == ".openclaw-autoclaw":
                        return "OpenClaw Auto"
                    if seg == ".openclaw":
                        return "OpenClaw"
                continue
            return name
    # .openclaw-autoclaw 是 OpenClaw Auto(独立产品),单独映射,避免被当成
    # 通用 dotdir fallback 显示成 "openclaw-autoclaw"。
    if ".openclaw-autoclaw" in parts_tuple:
        return "OpenClaw Auto"
    # OpenClaw npm bundled:路径含 node_modules/openclaw/skills(可能在 npm-global、
    # 项目 node_modules 或包内),统一归 OpenClaw agent。
    if "node_modules" in parts_tuple and "openclaw" in parts_tuple:
        return "OpenClaw"
    parts = Path(p).parts
    # For .config/<agent>/skills, the real agent name is the child of .config
    for i, part in enumerate(parts):
        if part.startswith(".") and not part.startswith(".."):
            if part == ".config" and i + 1 < len(parts):
                return parts[i + 1]
            return part.lstrip(".")
    # ~/非隐藏/skills 末段 fallback:取上级目录名(hyperframes/skills → hyperframes),
    # 不把"skills"当 agent 名。dot 目录下的 skills 已在上面 dot 分支返回。
    name = Path(p).name
    if name == "skills" and len(parts) >= 2 and not parts[-2].startswith("."):
        return parts[-2]
    return name

def _is_in_git_repo(dir_path):
    """Check if directory is inside a Git repository (not at agent root)."""
    path = Path(dir_path).resolve()
    home = Path.home().resolve()
    
    # Don't treat agent root dirs as project-level even if they're in git
    try:
        rel_parts = path.relative_to(home).parts
        # ~/.agent/skills is agent root, not project
        if len(rel_parts) == 2 and rel_parts[0].startswith(".") and rel_parts[1] == "skills":
            return False
    except Exception:
        pass
    
    # Walk up to find .git directory
    current = path
    while current != current.parent:
        if (current / ".git").exists():
            # Found git repo — verify it's not just home dir itself
            if current != home:
                return True
            break
        current = current.parent
    return False


def _fast_relative_to_home(path: Path, home: Path) -> tuple[bool, tuple[str, ...]]:
    """Return (is_under_home, rel_parts) avoiding Path.resolve() on the common path."""
    try:
        return True, path.relative_to(home).parts
    except ValueError:
        pass
    try:
        return True, path.resolve().relative_to(home.resolve()).parts
    except Exception:
        return False, ()


def _is_user_level_skill(dir_path):
    """Check if directory is a user-level (global) skill directory.

    User-level means: located at ~/.<agent>/skills/ or a sub-category under it.
    ~/.<agent>/skills/ 是 agent 用户技能根；hermes 等把 SKILL.md 放在
    ~/.<agent>/skills/<分类>/ 下层,这些子分类目录同样是用户级(不是项目级)。

    Examples:
    - ~/.claude/skills/        → user-level ✅ (根,2 段)
    - ~/.kiro/skills/          → user-level ✅ (根,2 段)
    - ~/.hermes/skills/creative → user-level ✅ (agent 用户根下的子分类,≥2 段)
    - ~/AI-Skills/             → NOT user-level ❌ (rel_parts[0] 非 dot 开头)
    - ~/projects/app/.claude/skills/ → NOT user-level ❌ (不在 home 直下)
    """
    try:
        home = Path.home()
        path = Path(dir_path).expanduser()
        under_home, rel_parts = _fast_relative_to_home(path, home)
        if not under_home:
            return False

        # User-level pattern: ~/.<agent>/skills/ 或其子分类目录
        # rel_parts[0] 必须是 dot-prefixed(agent 名,排除 ".." 上跳)
        # rel_parts[1] 必须是 "skills"(agent 根 skills 目录)
        # 后续段可选(<分类>/<子分类>),均非 dot 开头(防误吞 plugin/cache 子目录)
        if (len(rel_parts) >= 2
                and rel_parts[0].startswith(".") and not rel_parts[0].startswith("..")
                and rel_parts[1] == "skills"
                and all(not p.startswith(".") for p in rel_parts[2:])):
            return True

    except Exception:
        pass

    return False


def _is_project_agent_skill(dir_path):
    """Check if directory is a project-level agent skill directory.
    
    Project-level agent skill means: .agent/skills/ within a project (not at home)
    
    Examples:
    - ~/projects/my-app/.claude/skills/    → project agent skill ✅
    - ~/projects/foo/.kiro/skills/         → project agent skill ✅
    - ~/projects/bar/src/.cursor/skills/   → project agent skill ✅
    - ~/.claude/skills/                    → NOT project (user-level) ❌
    - ~/AI-Skills/                         → NOT project agent skill ❌
    - ~/.antigravity/extensions/.../skills → NOT project (home agent extension) ❌
    """
    try:
        path = Path(dir_path).expanduser()
        home = Path.home()
        under_home, rel_parts = _fast_relative_to_home(path, home)
        if under_home:
            # If path is ~/.xxx/... (starts with dot-directory), not a project
            if len(rel_parts) > 0 and rel_parts[0].startswith("."):
                return False

        parts = path.parts
        if len(parts) >= 2:
            # Last part should be "skills", second-to-last should be dot-prefixed
            if parts[-1] == "skills" and parts[-2].startswith(".") and not parts[-2].startswith(".."):
                # Must not be directly under home (~/.agent/skills)
                if not (under_home and len(rel_parts) == 2):
                    return True
    
    except Exception:
        pass
    
    return False


def _derive_extension_type(plugin_context, layer, category, path):
    """判定 skill 目录属于哪类扩展项装载(目录级)。

    extension_type 说这个 skill 被什么载体装载。主信号用 layer(已在
    _classify_skill_dir_detail 归一),runtime_state / package_role 作补充。
    优先级:agent > catalog > connector > cache > plugin > builtin > skill。
    详见 docs/skill-model.md。
    """
    state = (plugin_context or {}).get("runtime_state", "")
    role = (plugin_context or {}).get("package_role", "")
    p = str(path).replace("\\", "/").lower()
    # agent/subagent 目录(路径特征最强)
    if "/agents/" in p or "/subagent" in p:
        return "agent"
    # 市场货架:未安装的 catalogue,优先于 connector(buddy-connector-marketplace 归此类)
    if layer == "plugin-marketplace" or "marketplace" in role or state == "catalog":
        return "catalog"
    # connector:buddy 业务封装(MCP+认证+skill guide),运行包非货架
    if state == "connector" or "connector" in role:
        return "connector"
    # 缓存/快照/备份/下载包/测试样例
    if layer in ("plugin-cache", "package-cache", "backup-snapshot",
                 "downloaded-package", "fixture-example"):
        return "cache"
    if state in ("cache", "stale", "orphaned"):
        return "cache"
    # plugin 包内(已安装/已启用)
    if state in ("enabled", "loaded", "installed") or layer == "plugin-package":
        return "plugin"
    # 宿主内置 / vendor 精选
    if state == "builtin" or layer == "vendor-bundled":
        return "builtin"
    # 裸 skill:用户/项目直接管理
    if layer in ("active-root", "user-installed", "shared-link", "agent-installed",
                 "project-local", "imported-copy", "app-embedded"):
        return "skill"
    if category == "cache":
        return "cache"
    return "unknown"


def _classify_skill_dir_detail(dir_path):
    """Return directory governance metadata used by the UI.

    Discovery is intentionally high-recall: if a directory contains */SKILL.md it
    should be visible somewhere.  Governance is stricter: only active/user roots
    should look directly manageable, while package caches and marketplace copies
    are audit evidence by default.
    """
    path = Path(dir_path).expanduser()
    p = str(path).replace("\\", "/").lower()
    padded_p = "/" + p.strip("/") + "/"
    home = Path.home()
    under_home, home_rel_parts = _fast_relative_to_home(path, home)
    rel_parts = home_rel_parts if under_home else path.parts
    is_user_level = (
        under_home
        and len(home_rel_parts) >= 2
        and home_rel_parts[0].startswith(".") and not home_rel_parts[0].startswith("..")
        and home_rel_parts[1] == "skills"
        and all(not pt.startswith(".") for pt in home_rel_parts[2:])
    )
    path_parts = path.parts
    is_project_agent = (
        not (under_home and len(home_rel_parts) > 0 and home_rel_parts[0].startswith("."))
        and len(path_parts) >= 2
        and path_parts[-1] == "skills"
        and path_parts[-2].startswith(".") and not path_parts[-2].startswith("..")
        and not (under_home and len(home_rel_parts) == 2)
    )
    # Coarse path category — feeds the UI capability-bucket fallback and the
    # two layer branches below. Inlined from the former _classify_skill_dir so
    # the project has a single classification entry point.
    # NOTE: this initial value may be overridden by mark() calls further down.
    if any(sig in p for sig in (
        ".snapshots", "backup", "plugins-backup", "plugins/cache",
        "/cache/", "vendor_imports", ".tmp", ".temp",
        "bundled-marketplaces", "/install/cache/",
    )):
        category = "cache"
    elif is_user_level:
        category = "user"
    elif is_project_agent:
        category = "project"
    else:
        _cat_rel = home_rel_parts if under_home else ()
        category = "project"
        if _cat_rel and _cat_rel[0].startswith("."):
            for _i, _pt in enumerate(_cat_rel):
                if (_pt.startswith(".") and not _pt.startswith("..")
                        and _i + 1 < len(_cat_rel) and _cat_rel[_i + 1] == "skills"
                        and _i > 0):
                    category = "cross-copy"
                    break
        if category == "project":
            for sig in ("marketplace", "agent-plugins", "/plugins/", "\\plugins\\",
                        "extensions/", "\\extensions\\"):
                if sig in p:
                    if sig in ("/plugins/", "\\plugins\\"):
                        idx = p.find(sig)
                        after = p[idx + len(sig):]
                        if after and ("/skills" in after or "\\skills" in after):
                            category = "marketplace"
                            break
                    else:
                        category = "marketplace"
                        break
    layer = "user-installed"
    policy = "manage"
    confidence = "medium"
    evidence = []
    plugin_context = plugin_context_for_dir(path)

    def mark(new_layer, new_policy, reason, new_category=None, new_confidence="high"):
        nonlocal layer, policy, category, confidence
        layer = new_layer
        policy = new_policy
        confidence = new_confidence
        if new_category:
            category = new_category
        evidence.append(reason)

    top = rel_parts[0].lower() if rel_parts else ""

    # ── OpenClaw 三源精确分类(必须在通用 active-root/marketplace 分支之前) ──
    # 三源物理语义不同,不能用通用规则覆盖:
    #   1. bundled:  ~/.npm-global/.../node_modules/openclaw/skills (vendor 内置,observe)
    #   2. shared:   ~/.openclaw/skills (软链层,指向 ~/.agents/skills;observe 不可删)
    #   3. workspace:~/.openclaw/workspace/skills (ClawHub 市场装的真实目录,manage)
    is_openclaw_shared = (
        len(rel_parts) == 2
        and rel_parts[0] == ".openclaw"
        and rel_parts[1] == "skills"
    )
    is_openclaw_workspace = (
        len(rel_parts) >= 3
        and rel_parts[0] == ".openclaw"
        and rel_parts[1] == "workspace"
        and rel_parts[2] == "skills"
    )
    # npm bundled:任何路径段序列含 node_modules/openclaw/skills (覆盖 npm-global / 项目内 / 包内)
    is_openclaw_bundled = (
        "node_modules" in rel_parts
        and "openclaw" in rel_parts
        and rel_parts[-1] == "skills"
    )
    if is_openclaw_shared:
        mark("shared-link", "observe",
             "OpenClaw shared link layer (symlinks to ~/.agents/skills)", "user")
        # shared-link 不可删 —— 删了破坏 ~/.agents/skills 共享池
    elif is_openclaw_workspace:
        mark("agent-installed", "manage",
             "OpenClaw workspace market-installed skills", "user")
    elif is_openclaw_bundled:
        mark("vendor-bundled", "observe",
             "OpenClaw npm bundled skills (vendor shipped)", "marketplace")

    # Agent user-level skills root: ~/.<agent>/skills 或其子分类目录
    # (~/.hermes/skills/<分类> 这种 agent 用户根下的子分类也属于 user-level,
    #  与 _is_user_level_skill 同口径;嵌套子分类不再是 project-local)。
    if (len(rel_parts) >= 2
            and rel_parts[0].startswith(".") and not rel_parts[0].startswith("..")
            and rel_parts[1] == "skills"
            and all(not p.startswith(".") for p in rel_parts[2:])):
        # OpenClaw shared-link / workspace / bundled 已在上面 mark 过,这里跳过
        # (避免被 active-root 覆盖;它们的 rel_parts[1] 不是 skills,本就不命中,此判断冗余但无害)
        if layer not in ("shared-link", "agent-installed", "vendor-bundled"):
            mark("active-root", "manage", "agent user-level skills directory", "user")

    # User-level non-agent collections fall through to "project" in the inlined category logic.
    # No special handling needed here

    # Project-local skills: anything not in ~/.xxx/skills/
    if category == "project":
        mark("project-local", "review", "project-level skills (not in home directory)", "project")

    # Cross-agent/imported copies are useful cleanup candidates, not automatic deletes.
    if category == "cross-copy":
        mark("imported-copy", "review", "nested agent skills copy", "cross-copy")

    # Backups and snapshots are reviewable evidence, not current runtime roots.
    if any(sig in p for sig in (".snapshots", "backup", "plugins-backup", "skill-backups", "/migration/", "/archive/")):
        mark("backup-snapshot", "review", "backup or snapshot directory", "cache")

    # Package-manager and plugin caches: visible in deep audit, hidden from daily work.
    if "/install/cache/" in padded_p or "/.bun/install/cache/" in padded_p:
        mark("package-cache", "hidden", "package manager install cache", "cache")
    elif any(sig in p for sig in ("plugins/cache", "/cache/", "vendor_imports", ".tmp", ".temp", "bundled-marketplaces")):
        mark("plugin-cache", "hidden", "plugin/cache/vendor artifact", "cache")

    # Marketplace catalogues are source material. They may contain hundreds of
    # skills, but they are not the user's active skill library.
    if any(sig in p for sig in ("marketplace", "agent-plugins", "skills-marketplace")):
        mark("plugin-marketplace", "observe", "marketplace catalogue or plugin store", "marketplace")
    elif "/plugins/" in p and "/skills" in p:
        mark("plugin-marketplace", "observe", "plugin-provided skills", "marketplace")

    # Vendor/system bundles may be mounted into a host, but should not be treated
    # as user-owned cleanup targets.
    if any(sig in p for sig in (
        "/.system",
        "hermes-agent",
        "optional-skills",
        "openai-bundled",
        "openai-curated",
        "openai-primary-runtime",
        "/builtin/",
        "/resources/skills/",
        "/connectors/skills/",
        "/extensions/",
    )):
        mark("vendor-bundled", "observe", "host/vendor bundled skills", category)

    if "/workspace/skills/" in padded_p or padded_p.endswith("/workspace/skills/"):
        # OpenClaw workspace 是市场装的真实目录,已被 agent-installed/manage 分类,
        # 不覆盖(否则被通用 project-local/review 覆盖)。
        if layer != "agent-installed":
            mark("project-local", "review", "workspace-local skills", "project")

    # Test fixtures and examples are never daily management targets.
    if any(sig in padded_p for sig in ("/fixtures/", "/fixture/", "/examples/", "/test/", "/tests/")):
        mark("fixture-example", "hidden", "test fixture or example skills", "cache")

    # Downloaded/extracted skill packages (e.g. ~/Downloads/<template>/.claude/skills)
    # are reviewable cleanup candidates, not active project skills.
    if "/downloads/" in padded_p:
        mark("downloaded-package", "review", "downloaded/extracted skill package", "cache")

    # Known import buckets are reviewable cleanup candidates, not cache.
    if any(sig in p for sig in ("openclaw-imports", "/imports/")):
        mark("imported-copy", "review", "imported skills bucket", "cross-copy")

    if plugin_context:
        role = plugin_context.get("package_role")
        if role == "claude-plugin-cache":
            mark("plugin-package", "observe", "Claude plugin installed/cache package", "marketplace")
        elif role == "claude-plugin-marketplace":
            mark("plugin-marketplace", "observe", "Claude plugin marketplace catalogue", "marketplace")
        elif role == "codex-plugin-package":
            if plugin_context.get("runtime_state") == "cache":
                mark("plugin-cache", "observe", "Codex plugin package cache", "cache")
            else:
                mark("plugin-package", "observe", "Codex enabled plugin or connector package", "marketplace")
        elif role in ("workbuddy-user-root", "buddy-user-root"):
            mark("active-root", "manage", f"{plugin_context.get('host', 'Buddy')} user skills directory", "user")
        elif role in ("workbuddy-builtin", "workbuddy-builtin-plugin", "buddy-builtin", "buddy-builtin-plugin"):
            mark("vendor-bundled", "observe", f"{plugin_context.get('host', 'Buddy')} app builtin skills", "marketplace")
        elif role in ("workbuddy-connector", "buddy-connector"):
            mark("plugin-package", "observe", f"{plugin_context.get('host', 'Buddy')} connector skill package", "marketplace")
        elif role in ("workbuddy-marketplace", "workbuddy-connector-marketplace", "buddy-marketplace", "buddy-connector-marketplace", "buddy-skill-marketplace", "buddy-plugin-marketplace"):
            mark("plugin-marketplace", "observe", f"{plugin_context.get('host', 'Buddy')} marketplace catalogue", "marketplace")
        elif role in ("copilot-agent-plugin", "copilot-agent-plugin-root"):
            mark("plugin-marketplace", "observe", "GitHub Copilot agent-plugin marketplace catalogue", "marketplace")
        elif role in ("workbuddy-cache", "workbuddy-artifact", "buddy-cache", "buddy-artifact"):
            mark("plugin-cache", "observe", f"{plugin_context.get('host', 'Buddy')} cache/artifact", "cache")
        elif role == "codex-system-skill":
            mark("vendor-bundled", "observe", "Codex 注入的系统技能", "marketplace")
        elif role == "codex-vendor-curated":
            mark("vendor-bundled", "observe", "vendor 导入精选技能", "marketplace")
        elif role == "codex-plugin-staging":
            mark("plugin-cache", "hidden", "Codex 插件市场暂存", "cache")
        elif role == "codex-bundled-marketplace":
            mark("plugin-marketplace", "observe", "Codex 打包市场货架", "marketplace")
        elif role == "codex-legacy-runtime":
            mark("plugin-cache", "hidden", "Codex 旧版运行时遗留", "cache")
        elif role == "codex-plugin-backup":
            mark("plugin-cache", "hidden", "Codex 插件备份", "cache")
        runtime_label = plugin_context.get("runtime_label")
        if runtime_label:
            evidence.append(runtime_label)

    # marketplace 下的 .bak 是旧 clone 备份残留:最后覆盖,展示为可清理备份(用户要可见,不 hidden)
    if "/marketplaces/" in padded_p and ".bak/" in padded_p:
        mark("backup-snapshot", "review", "marketplace 备份货架(旧 clone 残留)", "marketplace")

    # macOS app-embedded agents (Kimi/CherryStudio/...): skills shipped inside a
    # desktop app's Application Support data dir. App-bundled but user-managed
    # (the app treats this as its user-data skills root, not a vendor cache).
    # 放在末尾覆盖 project-local fallback —— Application Support 路径会被
    # 上面的 category=project 分支误判成 project-local。
    if under_home and len(home_rel_parts) >= 2 and home_rel_parts[0] == "Library" and home_rel_parts[1] == "Application Support":
        mark("app-embedded", "manage", "desktop app embedded skills root", "user")

    # Suspicious paths: temp/download/trash/node_modules — high-risk cleanup candidates
    suspicious_signals = [".trash", "/downloads/", "/tmp/", "node_modules", "/.cache/"]
    is_suspicious = any(sig in p for sig in suspicious_signals)

    policy_labels = {
        "manage": "可管理",
        "review": "待复核",
        "observe": "只观察",
        "hidden": "默认隐藏",
    }
    layer_labels = {
        "active-root": "当前/Agent 根目录",
        "user-installed": "用户技能库",
        "shared-link": "共享链接层",
        "agent-installed": "Agent 安装目录",
        "project-local": "项目内技能",
        "imported-copy": "导入/跨 Agent 副本",
        "app-embedded": "桌面 App 内置技能",
        "backup-snapshot": "备份/快照",
        "downloaded-package": "下载/解包目录",
        "package-cache": "包管理缓存",
        "plugin-cache": "插件缓存",
        "plugin-package": "已安装插件包",
        "plugin-marketplace": "插件市场/目录",
        "vendor-bundled": "宿主内置包",
        "fixture-example": "测试样例",
    }
    ext_type = _derive_extension_type(plugin_context, layer, category, path)
    # shared-link 永远不可删(软链只是链接层,真身在 ~/.agents/skills 共享池)
    force_not_deletable = layer == "shared-link"
    detail = {
        "category": category,
        "extension_type": ext_type,
        "extension_type_label": EXTENSION_TYPE_META.get(ext_type, EXTENSION_TYPE_META["unknown"])["label"],
        "layer": layer,
        "layer_label": layer_labels.get(layer, layer),
        "policy": policy,
        "policy_label": policy_labels.get(policy, policy),
        "confidence": confidence,
        "evidence": evidence[:4],
        "is_deletable": (policy == "manage" and not is_suspicious) and not force_not_deletable,
        "is_daily": policy in ("manage", "review"),
        "is_suspicious": is_suspicious,
    }
    if plugin_context:
        detail.update(plugin_context)
    # 软链接农场:目录里非隐藏条目全是 symlink(指向别的 agent 根的镜像),无独立能力。
    # ~/.bob/skills 等 21 条全软链 → 农场;~/.claude/skills 69 真实目录 → 不农场。
    # 严格口径(全软链且≥2),不误伤含真实目录的根。前端标镜像徽章+灰显,不剔除出计数。
    try:
        _fp = Path(dir_path)
        _entries = [e for e in os.listdir(_fp) if not e.startswith(".")]
        if len(_entries) >= 2 and all(os.path.islink(os.path.join(str(_fp), e)) for e in _entries):
            detail["is_symlink_farm"] = True
    except OSError:
        pass
    return detail

def _target_is_active(detail):
    """Whether a skill dir is a currently-available source (not inventory/cache/catalog).

    Mirrors the frontend sourceCapabilityBucket active buckets (static/app-core.js):
    runtime_state in user-root/builtin/enabled/loaded/connector, plus the user-category
    and vendor-bundled fallbacks used when no plugin_context is attached. Keeps global
    stats from being flooded by marketplace shelves, plugin caches, installed-disabled.
    """
    state = detail.get("runtime_state", "")
    if state in ("user-root", "builtin", "enabled", "loaded", "connector"):
        return True
    if detail.get("category") == "user":
        return True
    if detail.get("layer") == "vendor-bundled":
        return True
    return False

def _sample_skill_names(skills_dir, limit=6):
    """Return a small stable sample of skill names in a skills directory."""
    names = []
    try:
        for d in sorted(Path(skills_dir).iterdir(), key=lambda x: x.name.lower()):
            if (d.is_dir() or d.is_symlink()) and (d / "SKILL.md").exists():
                names.append(d.name)
                if len(names) >= limit:
                    break
    except Exception:
        pass
    return names

def _discovery_index_path() -> Path:
    return CACHE_DIR / _DISCOVER_INDEX_FILENAME


def _can_use_disk_index(home_key: str) -> bool:
    """Allow disk index for the real home OR when CACHE_DIR was explicitly patched."""
    return home_key == _PROCESS_HOME or CACHE_DIR != _DEFAULT_CACHE_DIR


def _load_discovery_index(home_key: str) -> tuple[tuple[Path, ...], float] | None:
    if not _can_use_disk_index(home_key):
        return None
    idx_path = _discovery_index_path()
    try:
        if not idx_path.is_file():
            return None
        data = json.loads(idx_path.read_text("utf-8"))
        if not isinstance(data, dict):
            return None
        if data.get("version") != _DISCOVER_INDEX_VERSION:
            return None
        if data.get("home") != home_key:
            return None
        raw_dirs = data.get("dirs")
        ts = float(data.get("ts", 0))
        if not isinstance(raw_dirs, list):
            return None
        paths = tuple(Path(p) for p in raw_dirs if isinstance(p, str) and p)
        return paths, ts
    except Exception:
        return None


def _save_discovery_index(home_key: str, paths: list[Path] | tuple[Path, ...], ts: float) -> None:
    if not _can_use_disk_index(home_key):
        return
    try:
        payload = {
            "version": _DISCOVER_INDEX_VERSION,
            "home": home_key,
            "ts": ts,
            "dirs": [str(p) for p in paths],
        }
        atomic_write_json(_discovery_index_path(), payload, fsync=False)
    except Exception:
        pass


def invalidate_discovery_cache(clear_disk: bool = False) -> None:
    """Clear in-memory (and optionally on-disk) discovery caches."""
    global _DISCOVER_SKILL_DIRS_CACHE, _DISCOVER_SKILL_DIRS_CACHE_TS, _DISCOVER_SKILL_DIRS_CACHE_HOME
    global _DISCOVER_COMMAND_DIRS_CACHE, _DISCOVER_COMMAND_DIRS_CACHE_TS, _DISCOVER_COMMAND_DIRS_CACHE_HOME
    with _DISCOVER_CACHE_LOCK:
        _DISCOVER_SKILL_DIRS_CACHE = None
        _DISCOVER_SKILL_DIRS_CACHE_TS = 0
        _DISCOVER_SKILL_DIRS_CACHE_HOME = None
    with _COMMAND_CACHE_LOCK:
        _DISCOVER_COMMAND_DIRS_CACHE = None
        _DISCOVER_COMMAND_DIRS_CACHE_TS = 0
        _DISCOVER_COMMAND_DIRS_CACHE_HOME = None
    if clear_disk:
        try:
            _discovery_index_path().unlink(missing_ok=True)
        except OSError:
            pass


def _has_skill_md(d, cache=None):
    """Check if directory contains at least one */SKILL.md entry.

    Uses os.scandir to avoid pathlib overhead and an optional cache dict
    keyed by resolved path string to avoid rescanning the same directory.
    """
    key = None
    if cache is not None:
        try:
            key = str(Path(d).resolve())
        except Exception:
            key = None
        if key in cache:
            return cache[key]
    try:
        with os.scandir(d) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                        if os.path.exists(os.path.join(entry.path, "SKILL.md")):
                            if key is not None:
                                cache[key] = True
                            return True
                except OSError:
                    continue
        if key is not None:
            cache[key] = False
        return False
    except Exception:
        return False


def _scan_skill_dirs_uncached(home: Path, home_key: str) -> tuple[Path, ...]:
    """Perform a full single-pass os.scandir() discovery of skill directories."""
    global _DISCOVER_SKILL_DIRS_CACHE, _DISCOVER_SKILL_DIRS_CACHE_TS, _DISCOVER_SKILL_DIRS_CACHE_HOME
    now = time.time()
    try:
        home_resolved = home.resolve()
    except OSError:
        home_resolved = home

    candidates = []
    seen_paths = set()
    validated_paths = set()
    _resolved_inodes = set()
    _has_skill_md_cache = {}

    def add_dir(d, _validated=False):
        try:
            d = Path(d).resolve()
        except OSError:
            return
        ds = str(d)
        if ds in seen_paths or not d.is_dir():
            return
        # OpenClaw container roots(~/.openclaw/workspace 和 ~/.openclaw/extensions)
        # 本身不是 skills 库——它们的 */skills 子目录才是。
        try:
            rel_to_home = d.relative_to(home_resolved)
            if (len(rel_to_home.parts) == 2
                    and rel_to_home.parts[0] == ".openclaw"
                    and rel_to_home.parts[1] in ("workspace", "extensions")):
                return
        except ValueError:
            pass
        # 包缓存/Python 包目录不是 agent skill 库
        if any(sig in ds for sig in ("/install/cache/", "/site-packages/",
                                     "/.local/share/uv/tools/",
                                     "\\install\\cache\\", "\\site-packages\\")):
            return
        # Dedup by inode — catches macOS case-insensitive aliases (projects/ vs Projects/)
        try:
            st = d.stat()
            inode_key = (st.st_dev, st.st_ino)
            if inode_key in _resolved_inodes:
                return
            _resolved_inodes.add(inode_key)
        except OSError:
            return
        seen_paths.add(ds)
        candidates.append(d)
        if _validated:
            validated_paths.add(ds)

    def _walk_agent_single_pass(cur_path: str, cur_name: str, parent_name: str,
                                top_agent: str, max_depth: int = 7, depth: int = 0) -> bool:
        """Single-pass os.scandir() walker. Returns True if cur_path itself has SKILL.md."""
        if depth >= max_depth:
            try:
                return os.path.exists(os.path.join(cur_path, "SKILL.md"))
            except OSError:
                return False

        has_own = False
        child_dirs = []  # (name, path, is_symlink)
        per_agent_skip = _PER_AGENT_TOP_SKIP.get(top_agent, ()) if depth == 0 else ()
        try:
            with os.scandir(cur_path) as it:
                for entry in it:
                    ename = entry.name
                    if ename == "SKILL.md":
                        has_own = True
                        continue
                    if ename in _SKIP_DEEP:
                        continue
                    if depth == 0 and (ename in _AGENT_RUNTIME_SUBTREE_SKIP or ename in per_agent_skip):
                        continue
                    try:
                        is_link = entry.is_symlink()
                        if is_link:
                            child_dirs.append((ename, entry.path, True))
                        elif entry.is_dir(follow_symlinks=False):
                            child_dirs.append((ename, entry.path, False))
                    except OSError:
                        continue
        except (PermissionError, OSError):
            return False

        # If this directory itself has SKILL.md, check direct children for container detection
        # without recursing into leaf skill resource dirs (scripts/, references/, assets/).
        if has_own:
            has_sub = False
            for _cname, cpath, _clink in child_dirs:
                try:
                    if os.path.exists(os.path.join(cpath, "SKILL.md")):
                        has_sub = True
                        break
                except OSError:
                    continue
            if has_sub and depth >= 1 and parent_name != "skills":
                add_dir(cur_path, _validated=True)
            return True

        has_sub = False
        for cname, cpath, is_link in child_dirs:
            if is_link:
                try:
                    if os.path.exists(os.path.join(cpath, "SKILL.md")):
                        has_sub = True
                except OSError:
                    continue
            else:
                if _walk_agent_single_pass(cpath, cname, cur_name, top_agent, max_depth, depth + 1):
                    has_sub = True

        if has_sub and depth >= 1:
            add_dir(cur_path, _validated=True)
        return False

    # Single scan of home directory for steps 1, 2, 3, and 5b
    home_dot_dirs = []
    home_non_dot_dirs = []
    try:
        with os.scandir(home) as it:
            for entry in it:
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                name = entry.name
                if name.startswith("."):
                    if name in _SHALLOW_SKIP or name.startswith(".."):
                        continue
                    home_dot_dirs.append((name, entry.path))
                else:
                    home_non_dot_dirs.append((name, entry.path))
    except (PermissionError, OSError):
        pass

    # 1. ~/.xxx/ — dot-prefixed agent directories
    for name, entry_path in home_dot_dirs:
        skills_path = os.path.join(entry_path, "skills")
        if os.path.isdir(skills_path):
            add_dir(skills_path)
            try:
                with os.scandir(skills_path) as sit:
                    for sub in sit:
                        try:
                            if not sub.is_dir():
                                continue
                        except OSError:
                            continue
                        sub_path = sub.path
                        has_own = os.path.exists(os.path.join(sub_path, "SKILL.md"))
                        if has_own and _has_skill_md(sub_path, _has_skill_md_cache):
                            continue
                        add_dir(sub_path)
            except (PermissionError, OSError):
                pass
        _walk_agent_single_pass(entry_path, name, "", name, max_depth=7, depth=0)

    # 2. ~/first-level/ — non-hidden directories
    _NON_COLLECTION_HOME_DIRS = {
        "Downloads", "Documents", "Desktop", "Movies", "Music", "Pictures", "Public", "Library",
    }
    for name, entry_path in home_non_dot_dirs:
        skills_path = os.path.join(entry_path, "skills")
        if os.path.isdir(skills_path):
            add_dir(skills_path)
        if name not in _NON_COLLECTION_HOME_DIRS:
            if _has_skill_md(entry_path, _has_skill_md_cache):
                add_dir(entry_path, _validated=True)

    # 2b. ~/Downloads/ — scan subdirs for skill collections + .agent/skills
    downloads = home / "Downloads"
    if downloads.is_dir():
        try:
            with os.scandir(downloads) as dit:
                for d in dit:
                    try:
                        if not d.is_dir():
                            continue
                    except OSError:
                        continue
                    d_path = d.path
                    if _has_skill_md(d_path, _has_skill_md_cache):
                        add_dir(d_path, _validated=True)
                    _walk_agent_single_pass(d_path, d.name, "Downloads", "", max_depth=2, depth=1)
                    for agent_name in (".claude", ".kiro", ".cursor", ".codex", ".alice"):
                        skills_path = os.path.join(d_path, agent_name, "skills")
                        if os.path.isdir(skills_path):
                            add_dir(skills_path)
        except (PermissionError, OSError):
            pass

    # 3. ~/projects/*//skills/ — project-level skill directories (single os.scandir walk)
    _project_roots_seen = set()
    _PROJECT_ROOT_NAMES = {"projects", "code", "workspace", "dev", "work", "src", "repos"}
    _CFG_ROOT_NAMES = {"projects", "code", "workspace"}

    def _walk_project_skills(cur_path: str, depth: int = 0) -> None:
        if depth >= 5:
            return
        try:
            with os.scandir(cur_path) as it:
                for entry in it:
                    ename = entry.name
                    if ename in _SKIP_DEEP:
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    epath = entry.path
                    if ename.startswith(".") and not ename.startswith(".."):
                        sp = os.path.join(epath, "skills")
                        if os.path.isdir(sp):
                            add_dir(sp)
                    _walk_project_skills(epath, depth + 1)
        except (PermissionError, OSError):
            pass

    for name, entry_path in home_non_dot_dirs:
        low_name = name.lower()
        if low_name not in _PROJECT_ROOT_NAMES:
            continue
        try:
            st = os.stat(entry_path)
            inode_key = (st.st_dev, st.st_ino)
            if inode_key in _project_roots_seen:
                continue
            _project_roots_seen.add(inode_key)
        except OSError:
            continue

        _walk_project_skills(entry_path, depth=0)

        # Also inspect immediate project children for .skill-dashboard.json
        if low_name in _CFG_ROOT_NAMES:
            try:
                with os.scandir(entry_path) as pit:
                    for proj in pit:
                        try:
                            if not proj.is_dir():
                                continue
                        except OSError:
                            continue
                        cfg_file = os.path.join(proj.path, ".skill-dashboard.json")
                        if os.path.isfile(cfg_file):
                            try:
                                pcfg = json.loads(Path(cfg_file).read_text("utf-8"))
                                for p in pcfg.get("paths", []):
                                    add_dir(Path(p).expanduser())
                            except Exception:
                                pass
            except (PermissionError, OSError):
                pass

    # 4. Host app bundled skill roots found by host inspectors.
    for skill_root in known_host_app_skill_roots():
        add_dir(skill_root)

    # 5. Config files (XDG + legacy)
    cfg = _read_skill_dashboard_config()
    for p in cfg.get("skill_paths", []):
        add_dir(Path(p).expanduser())
    for p in cfg.get("paths", []):
        add_dir(Path(p).expanduser())

    # 5b. Environment variables
    for p in _env_roots("CLAUDE_SKILL_ROOTS"):
        add_dir(Path(p).expanduser())

    # 6. Custom sources (legacy)
    try:
        cf = STATE_DIR / "custom-sources.json"
        if cf.exists():
            for p in json.loads(cf.read_text()):
                add_dir(Path(p).expanduser())
    except Exception:
        pass

    # Filter: must contain SKILL.md entries, exclude Trash
    result = tuple(
        d for d in candidates
        if ".Trash" not in str(d)
        and d.is_dir()
        and (str(d) in validated_paths or _has_skill_md(d, _has_skill_md_cache))
    )
    with _DISCOVER_CACHE_LOCK:
        _DISCOVER_SKILL_DIRS_CACHE = result
        _DISCOVER_SKILL_DIRS_CACHE_TS = now
        _DISCOVER_SKILL_DIRS_CACHE_HOME = home_key
    _save_discovery_index(home_key, result, now)
    return result


def _trigger_background_refresh(home: Path, home_key: str) -> bool:
    """Trigger at most one background daemon thread to refresh the discovery cache."""
    with _BG_REFRESH_LOCK:
        if home_key in _BG_REFRESH_ACTIVE:
            return False
        _BG_REFRESH_ACTIVE.add(home_key)

    def _worker() -> None:
        try:
            _DISCOVER_FLIGHT.do(home_key, lambda: _scan_skill_dirs_uncached(home, home_key))
        except Exception:
            pass
        finally:
            with _BG_REFRESH_LOCK:
                _BG_REFRESH_ACTIVE.discard(home_key)

    t = threading.Thread(target=_worker, name="skilldash-discovery-refresh", daemon=True)
    t.start()
    return True


def _discover_skill_dirs(force=False, *, force_refresh=False, blocking=False):
    """Discover all skill directories on the system.
    Returns a list of Path objects pointing to directories that contain SKILL.md entries.

    Supports stale-while-revalidate (SWR) via a persisted disk index at
    `.data/cache/discovery-index.json` plus a SingleFlight lock so concurrent
    callers share one filesystem scan instead of thundering-herding.

    force / force_refresh=True: bypass cache and run a fresh blocking scan.
    blocking=True: bypass stale SWR fast-path if cache is cold or expired.
    """
    global _DISCOVER_SKILL_DIRS_CACHE, _DISCOVER_SKILL_DIRS_CACHE_TS, _DISCOVER_SKILL_DIRS_CACHE_HOME
    effective_force = bool(force or force_refresh)
    home = Path.home()
    try:
        home_key = str(home.resolve())
    except OSError:
        home_key = str(home)
    now = time.time()

    if not effective_force:
        with _DISCOVER_CACHE_LOCK:
            if (_DISCOVER_SKILL_DIRS_CACHE is not None
                    and _DISCOVER_SKILL_DIRS_CACHE_HOME == home_key):
                if (now - _DISCOVER_SKILL_DIRS_CACHE_TS) < _DISCOVER_SKILL_DIRS_TTL:
                    return list(_DISCOVER_SKILL_DIRS_CACHE)
                if not blocking:
                    stale = list(_DISCOVER_SKILL_DIRS_CACHE)
                    _trigger_background_refresh(home, home_key)
                    return stale

        if not blocking:
            disk = _load_discovery_index(home_key)
            if disk is not None:
                disk_paths, disk_ts = disk
                with _DISCOVER_CACHE_LOCK:
                    if (_DISCOVER_SKILL_DIRS_CACHE is None
                            or _DISCOVER_SKILL_DIRS_CACHE_HOME != home_key):
                        _DISCOVER_SKILL_DIRS_CACHE = disk_paths
                        _DISCOVER_SKILL_DIRS_CACHE_TS = disk_ts
                        _DISCOVER_SKILL_DIRS_CACHE_HOME = home_key
                if (now - disk_ts) >= _DISCOVER_SKILL_DIRS_TTL:
                    _trigger_background_refresh(home, home_key)
                return list(disk_paths)

    return list(_DISCOVER_FLIGHT.do(home_key, lambda: _scan_skill_dirs_uncached(home, home_key)))


def _scan_command_dirs_uncached(home: Path, home_key: str) -> tuple[Path, ...]:
    """Scan agent dot-dirs and project roots for command directories using os.scandir()."""
    global _DISCOVER_COMMAND_DIRS_CACHE, _DISCOVER_COMMAND_DIRS_CACHE_TS, _DISCOVER_COMMAND_DIRS_CACHE_HOME
    now = time.time()
    candidates = []
    seen = set()

    def add_dir(d):
        try:
            d = Path(d).resolve()
        except OSError:
            return
        ds = str(d)
        if ds in seen or not d.is_dir():
            return
        seen.add(ds)
        candidates.append(d)

    # Agent roots: ~/.xxx/commands/
    try:
        with os.scandir(home) as it:
            for entry in it:
                name = entry.name
                if not name.startswith(".") or name in _SHALLOW_SKIP or name.startswith(".."):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                commands_path = os.path.join(entry.path, "commands")
                if os.path.isdir(commands_path):
                    add_dir(commands_path)
    except (PermissionError, OSError):
        pass

    _CMD_SKIP = _SKIP_DEEP

    def _is_command_dir(d):
        """A directory is a command dir if it contains .md files and no SKILL.md subdirs."""
        has_md = False
        try:
            with os.scandir(d) as it:
                for f in it:
                    if f.name in _CMD_SKIP:
                        continue
                    try:
                        if f.is_file() and f.name.endswith(".md"):
                            has_md = True
                        elif f.is_dir() and os.path.exists(os.path.join(f.path, "SKILL.md")):
                            return False
                    except OSError:
                        continue
        except (PermissionError, OSError):
            return False
        return has_md

    def _scan_project_commands(root_path: str, max_depth: int = 5, depth: int = 0) -> None:
        if depth >= max_depth:
            return
        try:
            with os.scandir(root_path) as it:
                for entry in it:
                    ename = entry.name
                    if ename in _CMD_SKIP:
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    epath = entry.path
                    if ename == "commands" and _is_command_dir(epath):
                        add_dir(epath)
                    if ename.startswith(".") and not ename.startswith(".."):
                        commands_dir = os.path.join(epath, "commands")
                        if os.path.isdir(commands_dir) and _is_command_dir(commands_dir):
                            add_dir(commands_dir)
                        skills_dir = os.path.join(epath, "skills")
                        if os.path.isdir(skills_dir) and _is_command_dir(skills_dir):
                            add_dir(skills_dir)
                    _scan_project_commands(epath, max_depth, depth + 1)
        except (PermissionError, OSError):
            pass

    _seen_proj_inodes = set()
    for root_name in ("projects", "code", "workspace", "dev", "work", "src", "repos"):
        root = home / root_name
        if not root.is_dir():
            continue
        try:
            st = root.stat()
            ikey = (st.st_dev, st.st_ino)
            if ikey in _seen_proj_inodes:
                continue
            _seen_proj_inodes.add(ikey)
        except OSError:
            continue
        _scan_project_commands(str(root), max_depth=5)

    # Config files
    cfg = _read_skill_dashboard_config()
    for p in cfg.get("command_paths", []):
        add_dir(Path(p).expanduser())

    # Environment variables
    for p in _env_roots("CLAUDE_COMMAND_ROOTS"):
        add_dir(Path(p).expanduser())

    result = tuple(d for d in candidates if _is_command_dir(d))
    with _COMMAND_CACHE_LOCK:
        _DISCOVER_COMMAND_DIRS_CACHE = result
        _DISCOVER_COMMAND_DIRS_CACHE_TS = now
        _DISCOVER_COMMAND_DIRS_CACHE_HOME = home_key
    return result


def _discover_command_dirs(force=False):
    """Discover all command directories on the system (TTL + SingleFlight cached).

    Command directories contain .md files (not SKILL.md subdirs).
    Primary pattern: ~/.claude/commands/ and .claude/commands/ under projects.
    """
    home = Path.home()
    try:
        home_key = str(home.resolve())
    except OSError:
        home_key = str(home)
    now = time.time()

    if not force:
        with _COMMAND_CACHE_LOCK:
            if (_DISCOVER_COMMAND_DIRS_CACHE is not None
                    and _DISCOVER_COMMAND_DIRS_CACHE_HOME == home_key
                    and (now - _DISCOVER_COMMAND_DIRS_CACHE_TS) < _DISCOVER_COMMAND_DIRS_TTL):
                return list(_DISCOVER_COMMAND_DIRS_CACHE)

    return list(_COMMAND_FLIGHT.do(home_key, lambda: _scan_command_dirs_uncached(home, home_key)))


def _scan_commands(commands_dirs):
    """Return list of command dicts from command directories."""
    commands = []
    seen = set()
    for cmd_dir in commands_dirs:
        try:
            for f in sorted(cmd_dir.iterdir()):
                if not f.is_file() or f.suffix != ".md":
                    continue
                name = f.stem
                key = f"{cmd_dir}/{name}"
                if key in seen:
                    continue
                seen.add(key)
                commands.append({
                    "name": name,
                    "dir": str(cmd_dir),
                    "agent": _agent_from_path(str(cmd_dir)),
                    "path": str(f),
                })
        except (PermissionError, OSError):
            pass
    return commands


_GLOBAL_CATS_BG_LOCK = threading.Lock()
_GLOBAL_CATS_BG_IN_FLIGHT = False


def _scan_global_categories():
    """Scan all skill dirs, classify unique skills, return distribution.
    Cached for 5 minutes with SWR stale-while-revalidate on disk snapshot.
    """
    global _GLOBAL_CATS_BG_IN_FLIGHT
    cache_file = CACHE_DIR / "global-categories.json"
    home_key = str(Path.home().resolve())

    def _compute():
        skill_dirs = _discover_skill_dirs()
        seen = {}       # name -> description (first seen wins)

        for tdir in skill_dirs:
            if not _target_is_active(_classify_skill_dir_detail(tdir)):
                continue
            try:
                entries = sorted(os.scandir(tdir), key=lambda e: e.name)
            except (PermissionError, OSError):
                continue
            for entry in entries:
                try:
                    if not entry.is_dir():
                        continue
                    if not os.path.exists(os.path.join(entry.path, "SKILL.md")):
                        continue
                except OSError:
                    continue
                name = entry.name
                if name not in seen:
                    seen[name] = _read_skill_description(Path(entry.path))

        cat_dist = {}
        for name, desc in seen.items():
            cat = _classify_skill(name, desc)
            cat_dist[cat] = cat_dist.get(cat, 0) + 1

        result = {
            "unique_skills": len(seen),
            "targets_scanned": len(skill_dirs),
            "category_distribution": cat_dist,
        }
        to_cache = dict(result)
        to_cache["_ts"] = time.time()
        to_cache["_home"] = home_key
        try:
            atomic_write_json(cache_file, to_cache, fsync=False)
        except Exception:
            pass
        return result

    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text("utf-8"))
            cached_home = cached.get("_home")
            if cached_home is None or cached_home == home_key:
                age = time.time() - cached.get("_ts", 0)
                payload = {k: v for k, v in cached.items() if not k.startswith("_")}
                if age < 300:  # 5 min fresh TTL
                    return payload
                # Stale SWR: return immediately and refresh in background daemon thread
                with _GLOBAL_CATS_BG_LOCK:
                    if not _GLOBAL_CATS_BG_IN_FLIGHT:
                        _GLOBAL_CATS_BG_IN_FLIGHT = True

                        def _bg_worker():
                            global _GLOBAL_CATS_BG_IN_FLIGHT
                            try:
                                _GLOBAL_CATS_FLIGHT.do(f"bg:{cache_file}", _compute)
                            except Exception:
                                pass
                            finally:
                                with _GLOBAL_CATS_BG_LOCK:
                                    _GLOBAL_CATS_BG_IN_FLIGHT = False

                        threading.Thread(
                            target=_bg_worker,
                            name="global-cats-swr-refresh",
                            daemon=True,
                        ).start()
                return payload
        except Exception:
            pass

    return _GLOBAL_CATS_FLIGHT.do(str(cache_file), _compute)
