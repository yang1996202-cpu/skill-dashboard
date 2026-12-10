# Skill Dashboard — Engineering Guardrails & Architecture

> Single source of truth for all coding agents (`CLAUDE.md` points here). Detailed API specs live in [docs/api-reference.md](docs/api-reference.md) and domain models in [docs/skill-model.md](docs/skill-model.md).

## 1. Hard Engineering Gates (MUST / NEVER)

1. **Module Size Ceiling & Delete-on-Replace**:
   - New or refactored Python/JS modules MUST stay under **~500 lines**. Split by responsibility instead of appending to god files.
   - NEVER leave dead code, parallel `_old`/`v2` copies, or unused modal/generator remnants behind. Delete superseded code in the same change.
2. **Symlink-Farm Invariant (`is_symlink_farm`)**:
   - External sync tools (`claude-skill-hub`, etc.) mirror `~/.claude/skills` into dozens of fake/empty agent roots.
   - NEVER break `is_symlink_farm` classification (`skilldash/discovery.py::_classify_skill_dir_detail`) or its UI badge (`sourceFarmBadge` in `static/sources.js`).
3. **Single Source of Truth ("Same-Pool Rule") & Schema Sync**:
   - Every badge, summary counter, and filtered list MUST compute from the exact same filter pool (e.g., global stats are `active-only`, excluding marketplace/cache/disabled).
   - `SCAN_SCHEMA_VERSION` (`5`) MUST stay identical between `skilldash/routes/scan.py` and `static/app-core.js`. Bump both together or never mismatch.
4. **Safe Server Lifecycle (No `pgrep -f` / `pkill -f`)**:
   - NEVER kill or restart servers with `pgrep -f` / `pkill -f` (can self-kill validation commands with exit 144).
   - ALWAYS inspect/stop listeners strictly by port via `lsof -nP -iTCP:<port> -sTCP:LISTEN` — use `./scripts/dev-safe.sh`.
   - Bind strictly to `127.0.0.1` by default, with `daemon_threads = True` and `allow_reuse_address = True`.
5. **Fast-Boot & Concurrency Discipline**:
   - NEVER run uncached synchronous full-disk scans on boot or duplicate in-flight requests. Keep `SingleFlight` locks on backend scans, in-flight Promise dedup (`_targetsInFlight`) + `localStorage` SWR boot cache on frontend, and lazy DOM rendering for large dropdowns/lists.
   - All shared caches and state files (`.data/state/*`, `.data/cache/*`) MUST be protected by locks and written atomically (`tmp + os.replace`).
   - All JSON responses use compact JSON + `gzip` + `ETag/304`; static assets with `?v=` use `immutable` caching.
6. **Zero Runtime Data in Git**:
   - NEVER commit `.data/`, caches, scan snapshots, or local history to git. Keep `.data/` gitignored.
7. **Mandatory Verification Before Finishing**:
   - Python tests MUST run isolated in temp dirs (zero touch on real `~/.claude` / `~/.agents` / repo tree):
     ```bash
     python3 -m unittest discover -s tests -t .
     ```
   - Frontend JS MUST pass syntax check (`node --check static/*.js`) AND stub-DOM runtime verification (`node tests/test_frontend_stub.cjs` when present).
   - Verify HTTP responses (`200` on `/` and static assets, no `404` CSS/JS, real target routes) after server changes.
8. **GBrain Memory Hygiene**:
   - Query/save long-term project decisions via `/Users/yang/.local/bin/gbrain` (local Postgres 5432). Do NOT call retired HTTP MCP `127.0.0.1:14243`.

---

## 2. Quick Start

```bash
# Recommended safe startup (port check via lsof, supports --port / --restart / --no-open)
./scripts/dev-safe.sh --no-open

# Direct invocation
python3 serve.py --port 3457 --no-open
```

Default URL: `http://127.0.0.1:3457` (override port with `--port` or `SKILL_DASHBOARD_PORT`).

---

## 3. Architecture & File Map

Zero-dependency Python 3 stdlib (`ThreadingHTTPServer`) + vanilla HTML/CSS/JS (zero bundler).

### Backend (`serve.py` + `skilldash/`)
- `serve.py` — Thin HTTP entrypoint (`127.0.0.1`, `daemon_threads=True`, gzip/ETag/304, 10 MB `Content-Length` cap, CSRF/CORS, route dispatch).
- `skilldash/cache_store.py` — Shared atomic writes (`atomic_write_json`/`atomic_write_bytes`), `SingleFlight` lock, `(mtime_ns, size)` cache helper.
- `skilldash/paths.py` — Shared paths, default port (`3457`), `.data/` state/cache roots.
- `skilldash/discovery.py` — Single-pass `os.scandir()` skill/command discovery, `_SHALLOW_SKIP` pruning, persistent SWR disk index (`.data/cache/discovery-index.json`), `is_symlink_farm` & directory classification.
- `skilldash/host_inspectors.py` — Host-specific inspectors (Claude / Codex / Buddy / Copilot) + cached `npm root -g`.
- `skilldash/source_ops.py` — GitHub install/update/upstream check, `.git/config` direct remote parsing, `(mtime_ns, size)`-cached `.skill-lock.json`.
- `skilldash/skill_parser.py` — Zero-dependency `SKILL.md` frontmatter/markdown parser (single source of truth across all routes).
- `skilldash/classification.py` / `taxonomy.py` / `understanding.py` — Offline rule-based classification & understanding (no LLM tokens).
- `skilldash/overlap.py` / `cleanup.py` / `content_hash.py` / `code_search.py` — Duplicate detection, dry-run cleanup plans, hash tracking, source recovery.
- `skilldash/routes/{system,source,skill,cleanup,scan}.py` — Domain HTTP route mixins.

### Frontend (`index.html` + `static/`)
- `index.html` — Thin HTML shell (~150 lines).
- `static/skill-dashboard.css` — Theme tokens, layout, `content-visibility: auto` for long lists.
- `static/app-core.js` — Global state, `SCAN_SCHEMA_VERSION`, `hydrateTargetsPayload()` (compact + full `/api/targets`), `fetchTargets()` in-flight dedup, `localStorage` SWR boot cache, rAF-coalesced `scheduleDashboardRender()`, dashboard & current-skills views.
- `static/app-bootstrap.js` — Lazy-rendered `#target-dropdown` (active-first + search), target switching, history view, boot call (`loadData()`).
- `static/sources.js` — Capability sources map (by-agent & by-author), rescan, batch sync/delete, inline MCP blocks.
- `static/issues-cleanup.js` — Health scan config, duplicate/broken-link triage, cleanup dry-run & trash recovery.
- `static/install.js` — Dedicated install view (GitHub steal, npx skills CLI, zip import).
- `static/upstream.js` — Upstream version check & batch update view.
- `static/skill-detail.js` — Skill preview, diff/compare, category overrides.

---

## 4. Data & Boot Flow

1. **Instant SWR Paint (<10 ms on repeat visits)**: `hydrateSwrCache()` paints last snapshot from `localStorage` (`sd-swr-boot-v1`).
2. **Parallel Revalidation**: `loadData()` fires `/api/fast-scan`, `/api/targets` (compact default: `targets[]` + `groups[].dir_indices`, singleflight on backend + `_targetsInFlight` on frontend), `/api/global-stats`, `/api/scan-result`, `/api/trash*`, `/api/installed-plugins`, `/api/mcp-inventory`, `/api/operation-stats`, `/api/governance-stats` concurrently; renders coalesce via `requestAnimationFrame`.
3. **On-Demand Heavy Analysis**: Cross-directory overlap, structure checks, and upstream GitHub checks are user-triggered via `/api/scan-run` (never auto-run on boot).

---

## 5. Key Domain Invariants

- **File Inventory ≠ Runtime Exposure**: Marketplace/cache/disabled directories are kept separate from active runtime capabilities (`active-user`, `active-system`, `active-plugin`, `active-connector`).
- **Safe Cleanup**: Identical content hash alone is NOT sufficient to auto-delete; always prefer reversible trash (`move_to_trash`) with explicit reason tracking (`same-name`, `identical`, `broken`).
- **Write Safety**: Never expose destructive mutations over `GET` (CSRF protection requires `POST`/`PATCH`/`DELETE`).
- **Full API Reference**: Update [docs/api-reference.md](docs/api-reference.md) whenever adding or changing HTTP routes.
