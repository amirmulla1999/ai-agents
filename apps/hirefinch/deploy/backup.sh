#!/usr/bin/env bash
# Back up the production database and files together, and keep the last KEEP_DAYS days (default 14).
#
#   apps/hirefinch/deploy/backup.sh                  # from the workspace root on the server
#
# Writes BACKUP_DIR/hirefinch-<timestamp>/{db.dump,files.tgz,SHA256SUMS} (default ./backups, mode 700).
# The encryption key is NOT included on purpose: keep HIREFINCH_ENCRYPTION_KEYS in a password manager.
# Without it, users' saved SMTP passwords and AI keys in the dump cannot be read.
#
# Daily at 02:30, as the deploy user (crontab -e):
#   30 2 * * * cd /opt/hirefinch && apps/hirefinch/deploy/backup.sh >> backups/backup.log 2>&1
# Off-site copy: a backup on the same disk does not survive losing that disk. With RESTIC_REPOSITORY set
# in apps/hirefinch/secrets/backup.env (mode 600, KEY=value lines: RESTIC_REPOSITORY, RESTIC_PASSWORD, and
# the bucket's keys, e.g. AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_DEFAULT_REGION), each backup is
# also uploaded with restic (encrypted with RESTIC_PASSWORD before it leaves the server) and old snapshots
# are pruned to 14 daily and 8 weekly. Keep RESTIC_PASSWORD in the password manager too: without it the
# off-site copies cannot be read. Prove a backup restores with deploy/restore-check.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$ROOT"
BACKUP_DIR="${BACKUP_DIR:-$ROOT/backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"
C=(docker compose --env-file .env -f apps/hirefinch/docker-compose.yml -f apps/hirefinch/docker-compose.prod.yml)

umask 077
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="$BACKUP_DIR/hirefinch-$stamp"
mkdir -p "$out"

"${C[@]}" exec -T db pg_dump -U hirefinch -Fc hirefinch > "$out/db.dump"
# Read the files volume through the backend container, so the volume name does not matter.
"${C[@]}" exec -T backend tar czf - -C /var/lib/hirefinch . > "$out/files.tgz"
[[ -s "$out/db.dump" && -s "$out/files.tgz" ]] || { echo "backup is empty: $out" >&2; exit 1; }
(cd "$out" && sha256sum db.dump files.tgz > SHA256SUMS)

BACKUP_ENV="$ROOT/apps/hirefinch/secrets/backup.env"
if [[ -f "$BACKUP_ENV" ]]; then
    # KEY=value lines only; nothing in the file is run as a command.
    while IFS='=' read -r key value; do
        [[ "$key" =~ ^[A-Z][A-Z0-9_]*$ ]] && export "$key=$value"
    done < "$BACKUP_ENV"
fi
if [[ -n "${RESTIC_REPOSITORY:-}" ]]; then
    [[ -n "${RESTIC_PASSWORD:-}" ]] || { echo "RESTIC_REPOSITORY is set but RESTIC_PASSWORD is not" >&2; exit 1; }
    # Values pass by name (-e KEY), so no secret appears on a command line.
    RESTIC=(docker run --rm -e RESTIC_REPOSITORY -e RESTIC_PASSWORD -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY
            -e AWS_DEFAULT_REGION -e AWS_ENDPOINT_URL -v "$BACKUP_DIR:/backups:ro" restic/restic:0.17.3)
    "${RESTIC[@]}" cat config > /dev/null 2>&1 || "${RESTIC[@]}" init
    "${RESTIC[@]}" backup --quiet --host hirefinch --tag hirefinch "/backups/hirefinch-$stamp"
    "${RESTIC[@]}" forget --quiet --host hirefinch --tag hirefinch --keep-daily 14 --keep-weekly 8 --prune
    echo "off-site copy uploaded to $RESTIC_REPOSITORY"
else
    echo "warning: no off-site copy (set RESTIC_REPOSITORY in $BACKUP_ENV)" >&2
fi

# Keep recent backups only; this deletes nothing except older hirefinch-* folders in BACKUP_DIR.
find "$BACKUP_DIR" -maxdepth 1 -type d -name 'hirefinch-*' -mtime "+$KEEP_DAYS" -print -exec rm -rf {} +
echo "backup written: $out ($(du -sh "$out" | cut -f1))"
