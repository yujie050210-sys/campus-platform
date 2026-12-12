#!/usr/bin/env bash
# Exit 0 = all probes verified; 1 = failed; 2 = bad invocation; 3 = partial.
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd -- "$DEPLOY_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$DEPLOY_DIR/.env.example}"
COMPOSE_FILE="${COMPOSE_FILE:-$DEPLOY_DIR/docker-compose.yml}"
PROJECT="${PROJECT:-m1c2}"
OUT_DIR="${SMOKE_OUT_DIR:-$ROOT/tmp/m4b3-smoke-$(date -u +%Y%m%dT%H%M%SZ)}"
PYTHON="${PYTHON:-}"
WS_URL="${WS_URL:-}"
export SMOKE_ADMIN_TOKEN="${SMOKE_ADMIN_TOKEN:-}"
export WS_TOKEN="${WS_TOKEN:-}"
while (( $# )); do
    case "$1" in
        --out-dir) OUT_DIR="${2:?}"; shift 2 ;;
        --ws-url) WS_URL="${2:?}"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
if [[ -z "$PYTHON" ]]; then
    if [[ -x "$ROOT/.venv/Scripts/python.exe" ]]; then PYTHON="$ROOT/.venv/Scripts/python.exe";
    else PYTHON=python3; fi
fi
mkdir -p -- "$OUT_DIR"
OUT_DIR="$(cd -- "$OUT_DIR" && pwd)"
dc() {
    local files=(-f "$COMPOSE_FILE")
    if [[ -n "${STRESS_COMPOSE_FILE:-}" ]]; then files+=(-f "$STRESS_COMPOSE_FILE"); fi
    (cd "$ROOT" && docker compose --env-file "$ENV_FILE" "${files[@]}" -p "$PROJECT" "$@")
}

# Keep the ARQ round trip; an HTTP health response is not worker proof.
if dc exec -T api python - > "$OUT_DIR/worker-ping.json" <<'PY'
import asyncio
import json
from arq import create_pool
from arq.connections import RedisSettings

async def main():
    pool = await create_pool(RedisSettings.from_dsn("redis://redis:6379/0"))
    try:
        job = await pool.enqueue_job("ping")
        result = await job.result(timeout=15)
        if not isinstance(result, dict) or result.get("pong") is not True or "ts" not in result:
            raise RuntimeError("worker ping did not return the expected result")
        print(json.dumps({"status": "verified", "result": result}, ensure_ascii=False))
    finally:
        await pool.aclose()

asyncio.run(main())
PY
then :
else
    code=$?
    dc logs --tail 50 worker > "$OUT_DIR/worker-failure.log" 2>&1 || true
    echo "Worker ping failed; evidence: $OUT_DIR" >&2
    exit "$code"
fi

# No account/token is created. A missing token's 401 proves only the auth gate.
dc exec -T -e SMOKE_ADMIN_TOKEN api python - > "$OUT_DIR/http.json" <<'PY'
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

def get(path, token=""):
    request = Request("http://127.0.0.1:8000" + path)
    if token:
        request.add_header("Authorization", "Bearer " + token)
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        status = error.code
        error.close()
        return status, None

checks = {}
for name, path in (("live", "/health/live"), ("ready", "/health/ready")):
    status, body = get(path)
    if status != 200 or not isinstance(body, dict) or body.get("status") != "ok":
        raise RuntimeError(name + " probe failed with HTTP " + str(status))
    checks[name] = {"status": "verified", "http_status": status}
token = os.environ.get("SMOKE_ADMIN_TOKEN", "")
status, body = get("/api/v1/admin/rag-metrics?days=1", token)
if token:
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("summary"), dict):
        raise RuntimeError("synthetic admin metrics probe failed with HTTP " + str(status))
    series = body.get("series", body.get("daily"))
    if not isinstance(series, list) or len(series) != 1:
        raise RuntimeError("rag-metrics did not return one requested local day")
    checks["rag_metrics"] = {"status": "verified", "http_status": 200, "days": 1,
                              "note": "Endpoint/schema smoke only; arithmetic requires targeted tests."}
else:
    if status != 401:
        raise RuntimeError("unauthenticated metrics gate expected HTTP 401, got " + str(status))
    checks["rag_metrics"] = {"status": "auth_gate_only", "http_status": 401,
                              "metrics_verified": False,
                              "note": "No synthetic admin token supplied; authenticated metrics not verified."}
print(json.dumps(checks, ensure_ascii=False))
PY

# Metadata only. API and worker must both see the protected export volume.
for service in api worker; do
    dc exec -T "$service" python - > "$OUT_DIR/eval-permissions-$service.json" <<'PY'
import grp
import json
import os
from pathlib import Path
import pwd
import stat

root = Path(os.environ.get("EVAL_EXPORT_DIR", "/data/eval"))
uid, gid = pwd.getpwnam("app").pw_uid, grp.getgrnam("app").gr_gid
if root.is_symlink() or not root.is_dir():
    raise RuntimeError("EVAL_EXPORT_DIR is missing or is a symlink")
metadata = root.stat()
if (metadata.st_uid, metadata.st_gid, stat.S_IMODE(metadata.st_mode)) != (uid, gid, 0o700):
    raise RuntimeError("EVAL_EXPORT_DIR must be app:app 0700")
files = 0
for entry in root.rglob("*"):
    if entry.is_symlink():
        raise RuntimeError("symlink in EVAL_EXPORT_DIR")
    metadata = entry.stat()
    expected_mode = 0o700 if entry.is_dir() else 0o600
    if (metadata.st_uid, metadata.st_gid, stat.S_IMODE(metadata.st_mode)) != (uid, gid, expected_mode):
        raise RuntimeError("export entry owner/mode check failed")
    files += entry.is_file()
print(json.dumps({"status": "verified", "directory": str(root), "owner": "app:app",
                  "directory_mode": "0700", "file_mode": "0600", "files_checked": files}))
PY
done

if [[ -n "$WS_TOKEN" ]]; then
    [[ -n "$WS_URL" ]] || { echo 'WS_URL is required when WS_TOKEN is supplied' >&2; exit 2; }
    # Probe sends the Bearer in its first JSON frame, never in URL/header/cookie.
    "$PYTHON" "$SCRIPT_DIR/ws_probe.py" --url "$WS_URL" --token-env WS_TOKEN --timeout 10 --out "$OUT_DIR/ws.json"
else
    "$PYTHON" - "$OUT_DIR/ws.json" <<'PY'
import json
from pathlib import Path
import sys
Path(sys.argv[1]).write_text(json.dumps({"status": "unavailable", "authenticated_ws_verified": False,
    "reason": "No synthetic WS_TOKEN supplied; first-frame authentication was not exercised."}) + "\n", encoding="utf-8")
PY
fi

"$PYTHON" - "$OUT_DIR" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
checks = {name: json.loads((root / (name + ".json")).read_text(encoding="utf-8-sig"))
          for name in ("worker-ping", "http", "eval-permissions-api", "eval-permissions-worker", "ws")}
http_verified = checks["http"]["rag_metrics"]["status"] == "verified"
ws_verified = checks["ws"].get("status") in ("verified", "ok", "passed")
summary = {"status": "verified" if http_verified and ws_verified else "partial", "checks": checks,
           "note": "Only explicitly supplied synthetic sessions are used. No cloud/deployment acceptance."}
(root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"status": summary["status"], "evidence": str(root), "metrics_verified": http_verified,
                  "authenticated_ws_verified": ws_verified}, ensure_ascii=False))
raise SystemExit(0 if summary["status"] == "verified" else 3)
PY
