#!/bin/sh
# Restart the home stack's tunnel when the public address stops answering but everything else is fine.
#
# Why: after this PC wakes from sleep, the Tailscale tunnel can stay stuck (it cannot reach its
# coordination server again), and the site is down until the tunnel restarts. Run by a systemd user
# timer every 2 minutes (make hirefinch-home-watchdog), on this PC, outside the containers: the
# containers themselves get no control over Docker.
#
# It restarts the tunnel only when all of these hold, and at most once every 10 minutes:
#   * a fixed-address tunnel (tailscale or cloudflare-named) and the web app are running; a quick tunnel
#     is never restarted, because that would change its address
#   * the public address fails twice, 30 seconds apart
#   * an outside site answers, so the internet itself works (a restart cannot fix a lost connection)
# Only the tunnel container restarts; its saved state keeps the same address. Each decision is one line
# in the journal: journalctl --user -u hirefinch-tunnel-watchdog
set -u

HERE=$(cd "$(dirname "$0")/.." && pwd)    # apps/hirefinch
URL_FILE=${WATCHDOG_URL_FILE:-$HERE/data/public_url}
STATE=${WATCHDOG_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/hirefinch}
RETRY_AFTER=${WATCHDOG_RETRY_AFTER:-30}   # seconds
MIN_GAP=${WATCHDOG_MIN_GAP:-600}          # seconds between restarts
PROJECT=hirefinch-home

running() { [ "$(docker inspect -f '{{.State.Running}}' "$PROJECT-$1-1" 2>/dev/null)" = true ]; }
answers() { curl -fsS -o /dev/null --max-time 15 "$1" 2>/dev/null; }

url=$(cat "$URL_FILE" 2>/dev/null) || exit 0
case "$url" in https://*) ;; *) exit 0 ;; esac   # not shared yet, or only on localhost

tunnel=
for t in tailscale cloudflare-named; do
    if running "$t"; then tunnel=$t; break; fi
done
[ -n "$tunnel" ] || exit 0          # stack stopped, or a quick tunnel
running web || exit 0               # a restarted tunnel would have nothing to serve

answers "$url/" && exit 0
sleep "$RETRY_AFTER"
answers "$url/" && exit 0

if ! answers https://controlplane.tailscale.com/ && ! answers https://www.cloudflare.com/; then
    echo "public address not answering, but neither is the internet: not restarting the $tunnel tunnel"
    exit 0
fi

mkdir -p "$STATE"
now=$(date +%s)
last=$(cat "$STATE/tunnel-restart" 2>/dev/null || echo 0)
case "$last" in ''|*[!0-9]*) last=0 ;; esac
if [ $((now - last)) -lt "$MIN_GAP" ]; then
    echo "public address still not answering; the $tunnel tunnel restarted $((now - last)) s ago, waiting"
    exit 0
fi

echo "$now" > "$STATE/tunnel-restart"
if docker restart "$PROJECT-$tunnel-1" >/dev/null; then
    echo "public address not answering while the internet works: restarted the $tunnel tunnel"
else
    echo "public address not answering: restarting the $tunnel tunnel failed" >&2
    exit 1
fi
