# Skill Dashboard — Claude Code Instructions

> All engineering guardrails, architecture rules, and hard gates are maintained in **[AGENTS.md](AGENTS.md)** (single source of truth). Read and follow `AGENTS.md` before making any changes.

## Quick Checklist

- **Start / Restart**: `./scripts/dev-safe.sh --no-open` (strictly port-based via `lsof -nP -iTCP:<port> -sTCP:LISTEN`; NEVER use `pgrep -f` / `pkill -f`).
- **File Ceiling & Cleanliness**: Keep new/refactored modules under ~500 lines; delete dead/superseded code immediately.
- **Invariants**: Preserve `is_symlink_farm` classification; keep `SCAN_SCHEMA_VERSION` (`5`) synced between `skilldash/routes/scan.py` and `static/app-core.js`; keep badge counts and filtered lists on the same pool; never commit `.data/`.
- **GBrain**: Use `/Users/yang/.local/bin/gbrain` (local Postgres 5432). Do NOT use retired `127.0.0.1:14243` HTTP MCP.
- **Verify Before Done**:
  - `python3 -m unittest discover -s tests -t .` (isolated temp dirs, zero touch on real `~`)
  - `node --check static/*.js` (and `node tests/test_frontend_stub.cjs` when present)
  - Real HTTP smoke check on target routes & static assets
- **API Docs**: See [docs/api-reference.md](docs/api-reference.md).
