#!/usr/bin/env bash
set -euo pipefail

BACKEND_PYTHON="/opt/backend-venv/bin/python"
INTELLIGENCE_PYTHON="/opt/intelligence-venv/bin/python"
INTELLIGENCE_DIR="/app/intelligence_service/HealOps_Unified_Intelligence"

BACKEND_HOST="0.0.0.0"
BACKEND_PORT="${PORT:-10000}"
INTELLIGENCE_HOST="127.0.0.1"
INTELLIGENCE_PORT="8003"

# Enforce private loopback binding for the intelligence service
export HEALOPS_HOST="$INTELLIGENCE_HOST"
export HEALOPS_PORT="$INTELLIGENCE_PORT"
export HEALOPS_INTELLIGENCE_URL="${HEALOPS_INTELLIGENCE_URL:-http://${INTELLIGENCE_HOST}:${INTELLIGENCE_PORT}}"

# Bridge private shared API key between backend and loopback intelligence sidecar
if [[ -z "${HEALOPS_API_KEY:-}" && -n "${HEALOPS_INTELLIGENCE_API_KEY:-}" ]]; then
    export HEALOPS_API_KEY="$HEALOPS_INTELLIGENCE_API_KEY"
elif [[ -n "${HEALOPS_API_KEY:-}" && -z "${HEALOPS_INTELLIGENCE_API_KEY:-}" ]]; then
    export HEALOPS_INTELLIGENCE_API_KEY="$HEALOPS_API_KEY"
elif [[ -z "${HEALOPS_API_KEY:-}" && -z "${HEALOPS_INTELLIGENCE_API_KEY:-}" ]]; then
    echo "[startup] ERROR: HEALOPS_INTELLIGENCE_API_KEY must be set (>= 32 printable non-space ASCII chars)." >&2
    exit 1
fi

INTELLIGENCE_PID=""
BACKEND_PID=""
SHUTTING_DOWN=0

shutdown() {
    if [[ "$SHUTTING_DOWN" -eq 1 ]]; then
        return
    fi
    SHUTTING_DOWN=1
    echo "[startup] Graceful shutdown initiated..."

    if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" 2>/dev/null; then
        echo "[startup] Stopping backend (PID $BACKEND_PID)..."
        kill -TERM "$BACKEND_PID" 2>/dev/null || true
    fi
    if [[ -n "$INTELLIGENCE_PID" ]] && kill -0 "$INTELLIGENCE_PID" 2>/dev/null; then
        echo "[startup] Stopping intelligence service (PID $INTELLIGENCE_PID)..."
        kill -TERM "$INTELLIGENCE_PID" 2>/dev/null || true
    fi

    if [[ -n "$BACKEND_PID" ]]; then
        wait "$BACKEND_PID" 2>/dev/null || true
    fi
    if [[ -n "$INTELLIGENCE_PID" ]]; then
        wait "$INTELLIGENCE_PID" 2>/dev/null || true
    fi
    echo "[startup] Shutdown complete."
}

trap shutdown SIGTERM SIGINT

echo "[startup] Starting HealOps Unified Intelligence on ${INTELLIGENCE_HOST}:${INTELLIGENCE_PORT}..."
(
    cd "$INTELLIGENCE_DIR"
    exec "$INTELLIGENCE_PYTHON" run.py
) &
INTELLIGENCE_PID=$!

# Wait for intelligence service health before opening external backend port
READY=0
for _ in $(seq 1 60); do
    if ! kill -0 "$INTELLIGENCE_PID" 2>/dev/null; then
        echo "[startup] ERROR: Intelligence service exited prematurely." >&2
        exit 1
    fi
    if "$BACKEND_PYTHON" -c "import urllib.request; urllib.request.urlopen('http://${INTELLIGENCE_HOST}:${INTELLIGENCE_PORT}/health', timeout=2).read()" >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 1
done

if [[ "$READY" -ne 1 ]]; then
    echo "[startup] ERROR: Intelligence service failed health check within 60s." >&2
    shutdown
    exit 1
fi
echo "[startup] Intelligence service healthy on ${INTELLIGENCE_HOST}:${INTELLIGENCE_PORT}."

echo "[startup] Starting HealOps Main Backend on ${BACKEND_HOST}:${BACKEND_PORT}..."
"$BACKEND_PYTHON" -m uvicorn backend.app.main:create_app \
    --factory \
    --host "$BACKEND_HOST" \
    --port "$BACKEND_PORT" \
    --ws-max-size 4096 \
    --proxy-headers \
    --forwarded-allow-ips='*' \
    --no-access-log &
BACKEND_PID=$!

set +e
wait -n "$INTELLIGENCE_PID" "$BACKEND_PID"
EXIT_CODE=$?
set -e

if [[ "$SHUTTING_DOWN" -eq 1 ]]; then
    exit 0
fi

echo "[startup] ERROR: A supervised service exited unexpectedly (exit code $EXIT_CODE)." >&2
shutdown
exit "${EXIT_CODE:-1}"
