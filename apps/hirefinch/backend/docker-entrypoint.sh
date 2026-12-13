#!/bin/sh
# Apply migrations, then serve. Startup recovery (interrupted submissions) runs inside the app.
set -e

alembic upgrade head
# Place columns for jobs ingested before they existed: a no-op once filled. Not fatal: the site still serves,
# and region filters miss only the jobs not yet filled until `hirefinch backfill-places` is run by hand.
hirefinch backfill-places --yes || echo "warning: backfill-places failed; run it by hand" >&2

# Reachable only through the nginx container on the private compose network. Only proxies on private
# networks are trusted for X-Forwarded-For: with "*" a client could name its own address and dodge the
# per-IP sign-in limits; this way the client address is the last one a private proxy added.
exec uvicorn --factory hirefinch.app:create_app \
    --host 0.0.0.0 --port 8000 \
    --proxy-headers --forwarded-allow-ips="127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7" \
    --no-server-header
