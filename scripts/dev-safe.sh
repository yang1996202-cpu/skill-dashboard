#!/usr/bin/env bash
set -euo pipefail

# Safe startup script for Skill Dashboard.
# Uses strictly port-based listener lookup (lsof) — NEVER pgrep -f / pkill -f.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

PORT="${SKILL_DASHBOARD_PORT:-3457}"
HOST="127.0.0.1"
RESTART=0
NO_OPEN=0

usage() {
  cat <<'EOF'
Usage: ./scripts/dev-safe.sh [options]

Options:
  --port <port>   Port to bind (default: $SKILL_DASHBOARD_PORT or 3457)
  --host <host>   Host to bind (default: 127.0.0.1)
  --restart       Stop existing listener on <port> before starting
  --no-open       Do not automatically open the browser
  -h, --help      Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      PORT="${2:-}"
      shift 2
      ;;
    --host)
      HOST="${2:-}"
      shift 2
      ;;
    --restart)
      RESTART=1
      shift
      ;;
    --no-open)
      NO_OPEN=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if ! [[ "${PORT}" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "Invalid port: ${PORT}" >&2
  exit 2
fi

listener_pids() {
  lsof -nP -t -iTCP:"${PORT}" -sTCP:LISTEN 2>/dev/null | sort -u || true
}

EXISTING_PIDS="$(listener_pids)"
if [[ -n "${EXISTING_PIDS}" ]]; then
  if [[ "${RESTART}" -eq 1 ]]; then
    echo "Stopping existing listener(s) on port ${PORT}: ${EXISTING_PIDS//$'\n'/ }"
    for pid in ${EXISTING_PIDS}; do
      if [[ "${pid}" != "$$" ]]; then
        kill "${pid}" 2>/dev/null || true
      fi
    done
    # Wait up to 3s for clean shutdown
    for _ in 1 2 3 4 5 6; do
      sleep 0.5
      if [[ -z "$(listener_pids)" ]]; then
        break
      fi
    done
    STILL_UP="$(listener_pids)"
    if [[ -n "${STILL_UP}" ]]; then
      echo "Listener(s) still bound on port ${PORT} after SIGTERM: ${STILL_UP//$'\n'/ }" >&2
      exit 1
    fi
  else
    echo "Port ${PORT} is already in use:" >&2
    lsof -nP -iTCP:"${PORT}" -sTCP:LISTEN >&2 || true
    echo "Re-run with --restart to stop the existing listener, or pass --port <other>." >&2
    exit 1
  fi
fi

ARGS=("--host" "${HOST}" "--port" "${PORT}")
if [[ "${NO_OPEN}" -eq 1 ]]; then
  ARGS+=("--no-open")
fi

cd "${PROJECT_DIR}"
exec python3 serve.py "${ARGS[@]}"
