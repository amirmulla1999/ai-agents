#!/bin/sh
# Save the uptime monitor's ping URL in secrets/heartbeat.env and (re)start the heartbeat service.
#
# The ping URL comes from a free Healthchecks.io check (https://healthchecks.io): period 5 minutes, grace
# 10 minutes, email notifications on. It is a secret (anyone holding it can send fake "all is well"
# pings), so it is read without echoing, stored with mode 600 in secrets/ (ignored by git) and never
# printed. Then `make hirefinch-home-heartbeat-test` sends a test failure and a recovery.
set -eu

HERE=$(cd "$(dirname "$0")/.." && pwd)    # apps/hirefinch
SECRETS="$HERE/secrets"
export HOME_UID="$(id -u)" HOME_GID="$(id -g)"

printf 'Ping URL (https://hc-ping.com/...): '
stty -echo 2>/dev/null || true
read -r url
stty echo 2>/dev/null || true
echo
url=$(printf '%s' "$url" | tr -d '[:space:]')
case "$url" in
    https://?*/?*) ;;
    *) echo "that is not an https:// ping URL; nothing was saved" >&2; exit 1 ;;
esac

(umask 077; mkdir -p "$SECRETS"); chmod 700 "$SECRETS"
(umask 077; printf 'HIREFINCH_HEARTBEAT_URL=%s\n' "$url" > "$SECRETS/heartbeat.env.tmp")
mv "$SECRETS/heartbeat.env.tmp" "$SECRETS/heartbeat.env"
echo "saved secrets/heartbeat.env"

docker compose -f "$HERE/docker-compose.home.yml" up -d --no-deps --force-recreate heartbeat
echo "heartbeat started; its first report arrives within a minute. Test the email: make hirefinch-home-heartbeat-test"
