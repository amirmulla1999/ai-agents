"""Report to an outside monitor every few minutes that HireFinch is up, so an outage gets noticed even when
this machine cannot send anything itself (internet down, PC off, Docker stopped).

Each round checks the database (/readyz), the scheduler (/healthz/scheduler), the web app and the public
address. It then pings the monitor: the plain ping URL when everything passed, or the ping URL + ``/fail``
with a short list of what failed. The monitor emails when a failure is reported and when pings stop
arriving. Healthchecks.io (free) uses this ping API; so do its self-hosted copies.

A check that fails is tried once more after a short wait before it is reported, so a restart or a
one-off slow answer does not send an email. The report names checks and status codes only: no addresses,
no error text from tasks, and nothing about any user.

Settings (environment):
  HIREFINCH_HEARTBEAT_URL       the monitor's ping URL (secret: anyone holding it can send fake pings);
                                kept in secrets/heartbeat.env. Without it this does nothing.
  HIREFINCH_PUBLIC_URL          the public address to check (data/web.env); skipped when unset
  HIREFINCH_HEARTBEAT_INTERVAL  seconds between rounds (default 300)

  python -m hirefinch.heartbeat               run forever
  python -m hirefinch.heartbeat --once        one round; exit 1 if anything failed
  python -m hirefinch.heartbeat --test-alert  report a test failure, then a recovery (two emails)

Only the standard library is used, and nothing from the app is imported: it keeps working when the app
cannot start.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger("hirefinch.heartbeat")

API = "http://127.0.0.1:8000"
WEB = "http://127.0.0.1:4173"
TIMEOUT = 15  # seconds per request
RETRY_AFTER = 30  # seconds before a failed check is tried again
MAX_REPORT = 2000  # characters sent to the monitor

_PING_URL = re.compile(r"https://[^\s/]+/\S+")


@dataclass(frozen=True)
class Check:
    label: str
    url: str


def checks(public_url: str | None) -> list[Check]:
    found = [Check("database", f"{API}/readyz"), Check("scheduler", f"{API}/healthz/scheduler"),
             Check("web app", f"{WEB}/")]
    if public_url and public_url.startswith("https://"):
        found.append(Check("public address", public_url.rstrip("/") + "/"))
    return found


def _problem(check: Check, timeout: float) -> str | None:
    """None when the check passes, else a short reason without addresses or task error text."""
    try:
        with urllib.request.urlopen(check.url, timeout=timeout) as resp:  # noqa: S310 (fixed http/https URLs)
            resp.read(64 * 1024)
        return None
    except urllib.error.HTTPError as exc:
        reason = f"HTTP {exc.code}"
        if check.label == "scheduler":
            reason += _scheduler_tasks(exc)
        return reason
    except Exception as exc:  # timeouts, refused connections, DNS, TLS
        return _kind(exc)


def _kind(exc: Exception) -> str:
    """The kind of network error (ConnectionRefusedError, TimeoutError ...), never its text, which may hold addresses."""
    reason = getattr(exc, "reason", None)
    return type(reason if isinstance(reason, BaseException) else exc).__name__


def _scheduler_tasks(exc: urllib.error.HTTPError) -> str:
    """The names of the tasks in trouble (the text before each problem's first colon), not their errors."""
    try:
        problems = json.loads(exc.read(64 * 1024)).get("problems") or []
        keys = sorted({str(p).split(":", 1)[0].strip()[:60] for p in problems if str(p).strip()})
    except Exception:
        return ""
    return f" ({', '.join(keys)})" if keys else ""


def run_round(found: list[Check], *, timeout: float = TIMEOUT, retry_after: float | None = None,
              sleep: Callable[[float], None] = time.sleep) -> list[str]:
    """Problems that stayed after one retry, as "label: reason" lines."""
    first = {c: p for c in found if (p := _problem(c, timeout))}
    if not first:
        return []
    sleep(RETRY_AFTER if retry_after is None else retry_after)
    return [f"{c.label}: {p}" for c in first if (p := _problem(c, timeout))]


def ping(ping_url: str, problems: list[str], *, timeout: float = TIMEOUT) -> bool:
    """Tell the monitor how the round went. False when it could not be reached (it alerts on its own then)."""
    url = ping_url.rstrip("/") + ("/fail" if problems else "")
    body = ("\n".join(problems) if problems else "all checks passed")[:MAX_REPORT].encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "text/plain",
                                                                          "User-Agent": "hirefinch-heartbeat"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (checked to be https)
            return 200 <= resp.status < 300
    except Exception as exc:
        log.warning("could not reach the monitor: %s", _kind(exc))
        return False


def ping_url_from_env() -> str | None:
    url = os.environ.get("HIREFINCH_HEARTBEAT_URL", "").strip()
    if not url:
        return None
    if not _PING_URL.fullmatch(url):
        raise SystemExit("HIREFINCH_HEARTBEAT_URL must be an https:// ping URL")
    return url


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m hirefinch.heartbeat", description=__doc__.split("\n\n")[0])
    parser.add_argument("--once", action="store_true", help="one round, then exit (1 if anything failed)")
    parser.add_argument("--test-alert", action="store_true", help="report a test failure, then a recovery")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)

    ping_url = ping_url_from_env()
    if ping_url is None:
        if args.once or args.test_alert:
            raise SystemExit("HIREFINCH_HEARTBEAT_URL is not set (make hirefinch-home-heartbeat)")
        log.info("no HIREFINCH_HEARTBEAT_URL: nothing to report to, idle")
        while True:
            time.sleep(86400)

    if args.test_alert:
        sent = ping(ping_url, ["test alert from `make hirefinch-home-heartbeat-test`; a recovery follows"])
        time.sleep(5)
        sent = ping(ping_url, []) and sent
        log.info("test alert %s", "sent" if sent else "NOT sent")
        return 0 if sent else 1

    interval = max(60, int(os.environ.get("HIREFINCH_HEARTBEAT_INTERVAL", "300")))
    found = checks(os.environ.get("HIREFINCH_PUBLIC_URL"))
    while True:
        started = time.monotonic()
        problems = run_round(found)
        sent = ping(ping_url, problems)
        log.info("%s; %s", "; ".join(problems) or "all checks passed", "reported" if sent else "not reported")
        if args.once:
            return 1 if problems or not sent else 0
        time.sleep(max(0.0, interval - (time.monotonic() - started)))


if __name__ == "__main__":
    sys.exit(main())
