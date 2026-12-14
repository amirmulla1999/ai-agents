#!/bin/sh
# Start (or update) HireFinch on this PC with docker-compose.home.yml, then print its public address.
#
# Tunnel, picked by which files are present in data/ (HIREFINCH_TUNNEL=cloudflare-named, =tailscale or
# =cloudflare picks one explicitly):
#   cloudflare-named  secrets/cloudflare.token + data/cloudflare.hostname: a Cloudflare named tunnel, fixed
#                     https://<hostname> on your own domain (README: "A fixed address on your own domain")
#   tailscale         secrets/tailscale.key: Tailscale Funnel, fixed https://hirefinch.<tailnet>.ts.net
#   cloudflare        otherwise: a Cloudflare quick tunnel (free, but a new address each time it restarts)
# Secrets live in secrets/ (mode 700), never in data/: the API mounts data/, and a copy of data/ (a backup)
# must not carry the key that decrypts it. The API's settings go to secrets/api.env, Tailscale's key to
# secrets/tailscale.env, and the named tunnel's token stays in secrets/cloudflare.token, read only by that
# tunnel. Files an older version kept in data/ are moved here on the next start. Nothing is printed.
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

since_start_logs() {  # $1: tunnel service (also its profile). Only what it printed since it last started:
    # a restarted (not recreated) container keeps the logs of earlier runs, whose addresses no longer work.
    cid=$($COMPOSE --profile "$1" ps -q "$1")
    [ -n "$cid" ] || return 0
    docker logs --since "$(docker inspect -f '{{.State.StartedAt}}' "$cid")" "$cid" 2>&1
}

stop_tunnels_except() {  # $1: the tunnel to keep
    for t in tailscale cloudflare cloudflare-named; do
        [ "$t" = "$1" ] || $COMPOSE --profile "$t" stop "$t" >/dev/null 2>&1 || true
    done
}

# Secrets out of data/ (older versions kept them there), then fresh settings; the address is filled in once
# the tunnel reports it.
(umask 077; mkdir -p "$SECRETS"); chmod 700 "$SECRETS"
move_secret .encryption_key encryption_key
move_secret cloudflare.token cloudflare.token
move_secret tailscale.key tailscale.key
rm -f "$DATA/home.env"  # replaced by secrets/api.env and secrets/tailscale.env
[ -s "$SECRETS/encryption_key" ] || die "no encryption key in $SECRETS/encryption_key: restore it from where you saved it (without it, saved passwords and keys cannot be read)"
write_env "$(cat "$DATA/public_url" 2>/dev/null || echo http://localhost:4173)"
mkdir -p "$DATA/tailscale"

# The old hand-started containers would hold the ports.
docker rm -f hirefinch-web hirefinch-tunnel >/dev/null 2>&1 || true

if [ -s "$SECRETS/cloudflare.token" ]; then default=cloudflare-named
elif [ -s "$SECRETS/tailscale.key" ]; then default=tailscale
else default=cloudflare
fi
TUNNEL="${HIREFINCH_TUNNEL:-$default}"
url=""
case "$TUNNEL" in
cloudflare-named)
    [ -s "$SECRETS/cloudflare.token" ] || die "no tunnel token: put it in $SECRETS/cloudflare.token (README)"
    host=$(tr -d ' \r\n' 2>/dev/null < "$DATA/cloudflare.hostname" | tr 'A-Z' 'a-z' || true)
    case "$host" in
        *[!a-z0-9.-]*|[.-]*|*[.-]|*..*|*-.*|*.-*) host="" ;;  # not a valid host name
        *.*) ;;
        *) host="" ;;                                    # a bare word, not a domain
    esac
    [ -n "$host" ] || die "put the tunnel's public hostname (e.g. hirefinch.example.com) in $DATA/cloudflare.hostname"
    chmod 600 "$SECRETS/cloudflare.token"
    stop_tunnels_except cloudflare-named
    $COMPOSE --profile cloudflare-named up -d cloudflare-named
    # The address is fixed; wait until the tunnel is connected to Cloudflare so a bad token shows up here.
    for _ in $(seq 1 30); do
        if since_start_logs cloudflare-named | grep -q 'Registered tunnel connection'; then
            url="https://$host"; break
        fi
        sleep 2
    done
    [ -n "$url" ] || die "the named tunnel did not connect (wrong or revoked token?); see: $COMPOSE --profile cloudflare-named logs cloudflare-named"
    ;;
tailscale)
    stop_tunnels_except tailscale
    $COMPOSE --profile tailscale up -d tailscale
    for _ in $(seq 1 60); do
        host=$($COMPOSE exec -T tailscale tailscale status --json --peers=false 2>/dev/null \
            | sed -n 's/.*"DNSName": *"\([^"]*\)\.".*/\1/p' | head -n 1)
        [ -n "$host" ] && url="https://$host" && break
        sleep 2
    done
    ;;
cloudflare)
    stop_tunnels_except cloudflare
    $COMPOSE --profile cloudflare up -d cloudflare
    for _ in $(seq 1 60); do
        url=$(since_start_logs cloudflare | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -n 1 || true)
        [ -n "$url" ] && break
        sleep 2
    done
    ;;
*) die "HIREFINCH_TUNNEL must be cloudflare-named, tailscale or cloudflare (got: $TUNNEL)" ;;
esac
[ -n "$url" ] || die "the tunnel did not report its address; see: $COMPOSE logs"

write_env "$url"
echo "HIREFINCH_PUBLIC_URL=$url" > "$DATA/web.env"  # the web app accepts this host name (not a secret)
$COMPOSE up -d --build api web heartbeat
echo "$url" > "$DATA/public_url"
echo "HireFinch: $url"
