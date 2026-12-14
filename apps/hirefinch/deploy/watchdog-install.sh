#!/bin/sh
# Install (or with "remove", uninstall) the systemd user timer that runs deploy/tunnel-watchdog.sh every
# 2 minutes. User units: no root needed, and the watchdog runs as you, with your access to Docker.
#
# A user timer runs while you are logged in. To keep it running after a reboot before you log in:
#   sudo loginctl enable-linger "$USER"
set -eu

HERE=$(cd "$(dirname "$0")/.." && pwd)    # apps/hirefinch
UNITS=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user
NAME=hirefinch-tunnel-watchdog

if [ "${1:-}" = remove ]; then
    systemctl --user disable --now "$NAME.timer" 2>/dev/null || true
    rm -f "$UNITS/$NAME.service" "$UNITS/$NAME.timer"
    systemctl --user daemon-reload
    echo "removed the $NAME timer"
    exit 0
fi

command -v systemctl >/dev/null || { echo "this needs systemd" >&2; exit 1; }
mkdir -p "$UNITS"
cat > "$UNITS/$NAME.service" <<UNIT
[Unit]
Description=Restart the HireFinch tunnel when its public address stops answering

[Service]
Type=oneshot
ExecStart=$HERE/deploy/tunnel-watchdog.sh
UNIT
cat > "$UNITS/$NAME.timer" <<UNIT
[Unit]
Description=Check the HireFinch public address every 2 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$NAME.timer"
echo "installed: $NAME.timer (every 2 minutes). Log: journalctl --user -u $NAME"
loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q '=yes' \
    || echo "note: it runs only while you are logged in; to run it after a reboot too: sudo loginctl enable-linger $USER"
