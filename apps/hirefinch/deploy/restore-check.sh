#!/usr/bin/env bash
# Prove a backup can be restored, without touching production: check its checksums, restore db.dump into a
# throwaway PostgreSQL container with no network, count the rows of the main tables, and read the files
# archive. Run it monthly, and after any change to backups.
#
#   apps/hirefinch/deploy/restore-check.sh                 # the newest backup in BACKUP_DIR (default ./backups)
#   apps/hirefinch/deploy/restore-check.sh <backup folder> # a given one, e.g. restored with `restic restore`
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$ROOT/backups}"
dir="${1:-$(find "$BACKUP_DIR" -maxdepth 1 -type d -name 'hirefinch-*' 2>/dev/null | sort | tail -1)}"
[[ -n "$dir" && -f "$dir/db.dump" && -f "$dir/files.tgz" && -f "$dir/SHA256SUMS" ]] \
    || { echo "no complete backup folder (db.dump, files.tgz, SHA256SUMS) at '${dir:-$BACKUP_DIR}'" >&2; exit 1; }

(cd "$dir" && sha256sum --check --quiet SHA256SUMS) || { echo "checksums do not match: $dir" >&2; exit 1; }
files=$(tar tzf "$dir/files.tgz" | grep -vc '/$' || true)

name="hirefinch-restore-check-$$"
trap 'docker rm -f "$name" > /dev/null 2>&1 || true' EXIT
# No network and no published port: nothing can reach the restored personal data; it is gone on exit (tmpfs).
docker run -d --rm --name "$name" --network none --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_USER=hirefinch -e POSTGRES_DB=hirefinch postgres:16-alpine > /dev/null
# The image restarts PostgreSQL once after first-time setup: wait for that, then for it to accept connections.
for _ in $(seq 1 90); do
    docker logs "$name" 2>&1 | grep -q "PostgreSQL init process complete" \
        && docker exec "$name" pg_isready -U hirefinch -q 2> /dev/null && break
    sleep 1
done
docker exec "$name" pg_isready -U hirefinch -q || { echo "the scratch database did not start" >&2; exit 1; }

docker exec -i "$name" pg_restore -U hirefinch -d hirefinch --no-owner --exit-on-error < "$dir/db.dump"
count() { docker exec "$name" psql -U hirefinch -d hirefinch -tAc "SELECT count(*) FROM $1"; }
revision=$(docker exec "$name" psql -U hirefinch -d hirefinch -tAc "SELECT version_num FROM alembic_version")
echo "restore check passed: $dir"
echo "  migration $revision; users $(count app_user), jobs $(count job_posting), applications $(count application), activity $(count audit_event); $files files"
