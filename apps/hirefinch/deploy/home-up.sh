#!/bin/sh
# Start (or update) HireFinch on this PC with docker-compose.home.yml, then print its public address.
#
# Tunnel: Tailscale Funnel when secrets/tailscale.key holds an auth key (fixed https://hirefinch.<tailnet>.ts.net
# address), otherwise a Cloudflare quick tunnel (free, but a new address each time it restarts).
# HIREFINCH_TUNNEL=cloudflare or =tailscale picks one explicitly.
# Secrets live in secrets/ (mode 700), never in data/: the API mounts data/, and a copy of data/ (a backup)
# must not carry the key that decrypts it. The API's settings go to secrets/api.env and Tailscale's key to
# secrets/tailscale.env. Files an older version kept in data/ are moved here on the next start. Nothing is
# printed.
set -eu

HERE=$(cd "$(dirname "$0")/.." && pwd)    # apps/hirefinch
ROOT=$(cd "$HERE/../.." && pwd)           # workspace root
DATA="$HERE/data"
SECRETS="$HERE/secrets"
COMPOSE="docker compose -f $HERE/docker-compose.home.yml"
export HOME_UID="$(id -u)" HOME_GID="$(id -g)"

die() { echo "$*" >&2; exit 1; }

env_value() {  # the value of $1 in the workspace .env, without quotes
    sed -n "s/^$1=//p" "$ROOT/.env" | tail -n 1 | sed 's/^["'\'']//; s/["'\'']$//'
}

move_secret() {  # $1: old file in data/, $2: its name in secrets/. Copied, checked, only then removed.
    [ -e "$DATA/$1" ] || return 0
    if [ -e "$SECRETS/$2" ]; then
        cmp -s "$DATA/$1" "$SECRETS/$2" || die "both data/$1 and secrets/$2 exist and differ: keep the right one, remove the other"
    else
        cp -p "$DATA/$1" "$SECRETS/$2" && chmod 600 "$SECRETS/$2"
        cmp -s "$DATA/$1" "$SECRETS/$2" || die "copying data/$1 to secrets/$2 failed; nothing was removed"
        echo "moved data/$1 to secrets/$2"
    fi
    rm -f "$DATA/$1"
}

write_env() {  # $1: public URL
    privacy=$(env_value HIREFINCH_PRIVACY_CONTACT_EMAIL)
    umask 077
    {
        echo "HIREFINCH_PUBLIC_URL=$1"
        echo "HIREFINCH_SECRET_KEY=$(env_value HIREFINCH_SECRET_KEY)"
        echo "HIREFINCH_SUPERADMIN_EMAIL=$(env_value HIREFINCH_SUPERADMIN_EMAIL)"
        # Published on the privacy notice; the superadmin's address unless the .env names another.
        echo "HIREFINCH_PRIVACY_CONTACT_EMAIL=${privacy:-$(env_value HIREFINCH_SUPERADMIN_EMAIL)}"
        echo "HIREFINCH_ENCRYPTION_KEYS=$(cat "$SECRETS/encryption_key")"
    } > "$SECRETS/api.env.tmp"
    mv "$SECRETS/api.env.tmp" "$SECRETS/api.env"
    if [ -s "$SECRETS/tailscale.key" ]; then echo "TS_AUTHKEY=$(cat "$SECRETS/tailscale.key")"; fi > "$SECRETS/tailscale.env.tmp"
    mv "$SECRETS/tailscale.env.tmp" "$SECRETS/tailscale.env"
}

# Secrets out of data/ (older versions kept them there), then fresh settings; the address is filled in once
# the tunnel reports it.
(umask 077; mkdir -p "$SECRETS"); chmod 700 "$SECRETS"
move_secret .encryption_key encryption_key
move_secret tailscale.key tailscale.key
rm -f "$DATA/home.env"  # replaced by secrets/api.env and secrets/tailscale.env
[ -s "$SECRETS/encryption_key" ] || die "no encryption key in $SECRETS/encryption_key: restore it from where you saved it (without it, saved passwords and keys cannot be read)"
write_env "$(cat "$DATA/public_url" 2>/dev/null || echo http://localhost:4173)"
mkdir -p "$DATA/tailscale"

# The old hand-started containers would hold the ports.
docker rm -f hirefinch-web hirefinch-tunnel >/dev/null 2>&1 || true

TUNNEL="${HIREFINCH_TUNNEL:-$([ -s "$SECRETS/tailscale.key" ] && echo tailscale || echo cloudflare)}"
if [ "$TUNNEL" = tailscale ]; then
    $COMPOSE --profile tailscale up -d tailscale
    $COMPOSE stop cloudflare >/dev/null 2>&1 || true
    url=""
    for _ in $(seq 1 60); do
        host=$($COMPOSE exec -T tailscale tailscale status --json --peers=false 2>/dev/null \
            | sed -n 's/.*"DNSName": *"\([^"]*\)\.".*/\1/p' | head -n 1)
        [ -n "$host" ] && url="https://$host" && break
        sleep 2
    done
else
    $COMPOSE --profile tailscale stop tailscale >/dev/null 2>&1 || true
    $COMPOSE --profile cloudflare up -d cloudflare
    url=""
    for _ in $(seq 1 60); do
        url=$($COMPOSE logs cloudflare 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -n 1 || true)
        [ -n "$url" ] && break
        sleep 2
    done
fi
[ -n "$url" ] || { echo "the tunnel did not report its address; see: $COMPOSE logs" >&2; exit 1; }

write_env "$url"
$COMPOSE up -d --build api web
echo "$url" > "$DATA/public_url"
echo "HireFinch: $url"
