#!/usr/bin/env bash
# Back up HireFinch as shared from this PC (docker-compose.home.yml): the SQLite database, master resumes,
# mailbox and generated resumes, in one archive. Safe while the site is running.
#
#   make hirefinch-home-backup                       # or: apps/hirefinch/deploy/home-backup.sh [DIR]
#
# Writes DIR/hirefinch-home-<timestamp>.tar.gz (default apps/hirefinch/backups, mode 600) and checks it.
# Not included, on purpose:
#   - secrets/ (the encryption key, tunnel token, settings): save secrets/encryption_key once in a password
#     manager. Without it, the saved SMTP passwords, AI keys and Gmail tokens in a backup cannot be read.
#   - data/tailscale (this PC's Tailscale identity).
#   - data/backups (database copies taken by hand before past upgrades: backups themselves, and large).
# Copy the archive off this PC as well (another disk, or cloud storage): a backup on the same disk does not
# survive losing that disk. Old archives are never deleted here; remove the ones you no longer need.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # apps/hirefinch
DATA="$HERE/data"
ARTIFACTS="$HERE/artifacts"
OUT="${1:-$HERE/backups}"
DB="$DATA/hirefinch.db"

[[ -s "$DB" ]] || { echo "no database at $DB: nothing to back up" >&2; exit 1; }
umask 077
mkdir -p "$OUT"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# A consistent copy of the live database (SQLite's online backup; WAL and all), checked before it is kept.
python3 - "$DB" "$work/hirefinch.db" <<'PY'
import sqlite3, sys
src, dst = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True), sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
src.close(); dst.close()
sys.exit(0 if ok == "ok" else f"the database copy failed its integrity check: {ok}")
PY

archive="$OUT/hirefinch-home-$stamp.tar.gz"
# data/ without the live database files (the checked copy goes in instead) and without the Tailscale identity;
# secrets never live in data/ (deploy/home-up.sh moves them out), and are excluded here in case of an old layout.
dirs=(data)
if [[ -d "$ARTIFACTS" ]]; then dirs+=(artifacts); fi
tar cf "$work/backup.tar" -C "$HERE" \
    --exclude='data/hirefinch.db' --exclude='data/hirefinch.db-wal' --exclude='data/hirefinch.db-shm' \
    --exclude='data/tailscale' --exclude='data/backups' --exclude='data/.encryption_key' --exclude='data/home.env' \
    --exclude='data/cloudflare.token' --exclude='data/tailscale.key' "${dirs[@]}"
tar rf "$work/backup.tar" -C "$work" --transform 's,^hirefinch\.db$,data/hirefinch.db,' hirefinch.db
gzip -c "$work/backup.tar" > "$archive.part"
tar tzf "$archive.part" | grep -qx 'data/hirefinch.db' || { echo "the archive has no database; not kept" >&2; exit 1; }
mv "$archive.part" "$archive"
echo "backup written: $archive ($(du -h "$archive" | cut -f1))"
echo "copy it off this PC; restore with: make hirefinch-home-restore BACKUP=$archive"
