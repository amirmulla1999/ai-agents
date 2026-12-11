#!/usr/bin/env bash
# Restore a backup made by home-backup.sh into this PC's HireFinch (docker-compose.home.yml).
#
#   make hirefinch-home-restore BACKUP=apps/hirefinch/backups/hirefinch-home-<timestamp>.tar.gz
#       shows what would happen and changes nothing
#   make hirefinch-home-restore BACKUP=... CONFIRM=yes
#       stops the API, moves what the backup replaces aside (nothing is deleted), unpacks the backup
#
# What the backup replaces is moved to data.before-restore-<timestamp>/ (each replaced entry of data/, and the
# database's -wal/-shm files) and artifacts.before-restore-<timestamp>/: delete them yourself once the restored
# site works. Everything in data/ the backup does not hold (data/tailscale, data/cloudflare.hostname,
# data/public_url, data/web.env) stays where it is.
# secrets/ is never touched: the backup's saved passwords and keys need the same secrets/encryption_key.
# Start the site again afterwards with: make hirefinch-home-up
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # apps/hirefinch
ARCHIVE="${1:-}"
CONFIRM="${2:-}"
die() { echo "$*" >&2; exit 1; }

[[ -n "$ARCHIVE" && -f "$ARCHIVE" ]] || die "usage: $0 <backup .tar.gz> [yes]"
listing="$(tar tzf "$ARCHIVE")" || die "$ARCHIVE is not a readable archive"
grep -qx 'data/hirefinch.db' <<<"$listing" || die "$ARCHIVE has no data/hirefinch.db: not a HireFinch home backup"
if grep -qvE '^(data|artifacts)(/|$)' <<<"$listing"; then
    die "$ARCHIVE holds files outside data/ and artifacts/: refusing to unpack it"
fi
if grep -qE '(^|/)\.\.(/|$)' <<<"$listing"; then
    die "$ARCHIVE holds paths with ..: refusing to unpack it"
fi

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
echo "Backup: $ARCHIVE ($(grep -c . <<<"$listing") entries)"
echo "This will:"
echo "  1. stop the HireFinch API (the web page and tunnel keep running and show it is unavailable)"
echo "  2. move what it replaces to data.before-restore-$stamp/ and artifacts/ to artifacts.before-restore-$stamp/"
echo "  3. unpack the backup into data/ and artifacts/ (data/tailscale and the address files stay)"
[[ "$CONFIRM" == "yes" ]] || { echo "Nothing changed. Run again with CONFIRM=yes to restore."; exit 0; }

[[ -s "$HERE/secrets/encryption_key" ]] || echo "warning: no secrets/encryption_key here; saved passwords and keys in the backup cannot be read until it is restored" >&2

export HOME_UID="$(id -u)" HOME_GID="$(id -g)"
docker compose -f "$HERE/docker-compose.home.yml" stop api

new="$(mktemp -d "$HERE/.restore-XXXXXX")"
trap 'rm -rf "$new"' EXIT
tar xzf "$ARCHIVE" -C "$new" --no-same-owner
mkdir -p "$new/artifacts" "$HERE/data"

aside="$HERE/data.before-restore-$stamp"
mkdir -p "$aside"
# The live database's -wal/-shm belong to the old database: left in place they would be replayed into the
# restored one.
for name in hirefinch.db-wal hirefinch.db-shm; do
    if [[ -e "$HERE/data/$name" ]]; then mv "$HERE/data/$name" "$aside/"; fi
done
for entry in "$new"/data/* "$new"/data/.[!.]*; do
    [[ -e "$entry" ]] || continue
    name="$(basename "$entry")"
    if [[ -e "$HERE/data/$name" ]]; then mv "$HERE/data/$name" "$aside/"; fi
    mv "$entry" "$HERE/data/$name"
done
if [[ -e "$HERE/artifacts" ]]; then mv "$HERE/artifacts" "$HERE/artifacts.before-restore-$stamp"; fi
mv "$new/artifacts" "$HERE/artifacts"
echo "Restored. The previous folders are in $HERE/data.before-restore-$stamp and artifacts.before-restore-$stamp."
echo "Start the site: make hirefinch-home-up"
