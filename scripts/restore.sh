#!/usr/bin/env bash
# Restore a backup made by scripts/backup.sh. DESTRUCTIVE: replaces the database contents.
#
#   scripts/restore.sh backups/20261129T120000Z --yes
#
# Afterwards: `alembic upgrade head` if the code is newer than the backup's schema revision, then either
# recover the Qdrant snapshots or rebuild the index (`vietlaw index build` + `vietlaw index release <id>`).
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash on Windows must not rewrite container paths such as /app/data

COMPOSE=${COMPOSE:-docker compose}
SRC=${1:?usage: restore.sh <backup-dir> --yes}
[ "${2:-}" = "--yes" ] || { echo "refusing to overwrite the database without --yes"; exit 2; }
[ -f "$SRC/postgres.dump" ] || { echo "no postgres.dump in $SRC"; exit 2; }
( cd "$SRC" && sha256sum --check --quiet SHA256SUMS )

echo "[1/3] stopping writers (api, monitor)"
$COMPOSE stop api monitor 2>/dev/null || true

echo "[2/3] restoring PostgreSQL from $SRC/postgres.dump (schema revision $(cat "$SRC/alembic_version.txt" 2>/dev/null || echo unknown))"
$COMPOSE exec -T postgres psql -U vietlaw -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS vietlaw WITH (FORCE)" -c "CREATE DATABASE vietlaw OWNER vietlaw"
$COMPOSE exec -T postgres pg_restore -U vietlaw -d vietlaw --no-owner --exit-on-error < "$SRC/postgres.dump"

echo "[3/3] raw source files"
if [ -f "$SRC/raw_store.tar.gz" ]; then
  $COMPOSE run --rm --no-deps -T --entrypoint tar api -C /app/data -xzf - < "$SRC/raw_store.tar.gz" \
    || tar -C data -xzf "$SRC/raw_store.tar.gz"
fi

echo "restored. Next: $COMPOSE up -d   (migrate runs first), then check GET /health/ready and 'vietlaw index list'."
