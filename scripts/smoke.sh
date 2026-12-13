#!/usr/bin/env bash
# Post-deploy smoke test: liveness, readiness (database + vector store), and one read endpoint.
#   scripts/smoke.sh http://127.0.0.1:8000          # API directly
#   scripts/smoke.sh http://127.0.0.1:8080/api      # through the reverse proxy
set -euo pipefail
BASE=${1:-http://127.0.0.1:8000}

check() {
  local path=$1 expect=$2 body code
  body=$(curl -sS -m 15 -w '\n%{http_code}' "$BASE$path") || { echo "FAIL $path: no response"; exit 1; }
  code=${body##*$'\n'}
  if [ "$code" != "$expect" ]; then echo "FAIL $path: HTTP $code (expected $expect): ${body%$'\n'*}"; exit 1; fi
  echo "ok   $path -> $code"
}

check /health 200
check /health/ready 200
check /research/tools 200
check /documents 200
echo "smoke test passed for $BASE"
