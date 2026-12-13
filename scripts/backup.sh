#!/usr/bin/env bash
# Back up everything VietLaw cannot rebuild: the PostgreSQL database (source of truth) and the raw source files.
# The Qdrant index is derived data and can be rebuilt with `vietlaw index build`; a snapshot is taken anyway so
# a restore does not have to re-embed.
#
#   scripts/backup.sh [output-dir]            # dev stack
#   COMPOSE="docker compose --env-file deploy/.env.prod -f docker-compose.yml -f deploy/docker-compose.prod.yml" \
#     scripts/backup.sh /var/backups/vietlaw   # production overlay
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows must not rewrite container paths such as /app/data

COMPOSE=${COMPOSE:-docker compose}
OUT=${1:-backups}/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$OUT"

echo "[1/3] PostgreSQL -> $OUT/postgres.dump"
$COMPOSE exec -T postgres pg_dump -U vietlaw -d vietlaw --format=custom --no-owner > "$OUT/postgres.dump"

echo "[2/3] raw source files -> $OUT/raw_store.tar.gz"
if $COMPOSE ps --status running --services | grep -qx api; then
  $COMPOSE exec -T api tar -C /app/data -czf - raw > "$OUT/raw_store.tar.gz"
elif [ -d data/raw ]; then
  tar -C data -czf "$OUT/raw_store.tar.gz" raw
else
  echo "      no running api container and no ./data/raw: skipped"
fi

echo "[3/3] Qdrant snapshots -> $OUT/qdrant/"
mkdir -p "$OUT/qdrant"
# Runs inside the api container: it already has the Qdrant URL, the key and an HTTP client.
if $COMPOSE ps --status running --services | grep -qx api; then
  $COMPOSE exec -T api python - <<'PY' > "$OUT/qdrant/collections.txt"
from vietlaw.config import get_settings
from vietlaw.retrieval.index import qdrant_client

client = qdrant_client(get_settings())
for collection in client.get_collections().collections:
    snapshot = client.create_snapshot(collection.name, wait=True)
    print(collection.name, snapshot.name if snapshot else "FAILED")
PY
  cat "$OUT/qdrant/collections.txt"
  echo "      snapshot files are in the qdrant_snapshots volume (/qdrant/snapshots/<collection>/)"
else
  echo "      api container not running: skipped (the index can be rebuilt from PostgreSQL)"
fi

$COMPOSE exec -T postgres psql -U vietlaw -d vietlaw -Atc "select version_num from alembic_version" > "$OUT/alembic_version.txt"
( cd "$OUT" && sha256sum postgres.dump > SHA256SUMS )
echo "done: $OUT (schema revision $(cat "$OUT/alembic_version.txt"))"
