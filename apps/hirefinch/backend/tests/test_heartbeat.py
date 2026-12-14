"""The heartbeat: what it checks, when it reports a failure, and that its reports carry no addresses or task errors."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hirefinch import heartbeat
from hirefinch.heartbeat import Check


class _Server:
    """A local HTTP server: answers from ``routes`` (path -> list of (status, body), one per request, the last
    repeated) and records POSTs."""

    def __init__(self, routes: dict[str, list[tuple[int, bytes]]] | None = None):
        self.routes = routes or {}
        self.posts: list[tuple[str, str]] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                answers = server.routes.get(self.path, [(404, b"")])
                status, body = answers.pop(0) if len(answers) > 1 else answers[0]
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._answer()

            def do_POST(self):
                size = int(self.headers.get("Content-Length") or 0)
                server.posts.append((self.path, self.rfile.read(size).decode()))
                self.send_response(200)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    made: list[_Server] = []

    def make(routes=None) -> _Server:
        made.append(_Server(routes))
        return made[-1]

    yield make
    for s in made:
        s.close()


def _no_wait(_seconds: float) -> None:
    pass


def test_checks_cover_database_scheduler_web_and_only_an_https_public_address():
    labels = [c.label for c in heartbeat.checks("https://jobs.example.com")]
    assert labels == ["database", "scheduler", "web app", "public address"]
    assert heartbeat.checks("https://jobs.example.com/")[-1].url == "https://jobs.example.com/"
    assert [c.label for c in heartbeat.checks(None)] == ["database", "scheduler", "web app"]
    assert [c.label for c in heartbeat.checks("http://localhost:4173")] == ["database", "scheduler", "web app"]


def test_all_passing_needs_no_retry(server):
    app = server({"/ok": [(200, b"fine")]})
    waits: list[float] = []
    assert heartbeat.run_round([Check("database", app.base + "/ok")], sleep=waits.append) == []
    assert waits == []


def test_a_one_off_failure_is_retried_and_not_reported(server):
    app = server({"/flaky": [(503, b""), (200, b"")]})
    waits: list[float] = []
    assert heartbeat.run_round([Check("database", app.base + "/flaky")], retry_after=7, sleep=waits.append) == []
    assert waits == [7]


def test_a_failure_that_stays_is_reported_without_addresses_or_task_errors(server):
    body = json.dumps({"status": "degraded", "problems": [
        "fetch-jobs: last run failed: https://secret.example.com said no to riya@example.com",
        "fetch-jobs: overdue by 40 min", "send-reminders: lease expired without being released"]}).encode()
    app = server({"/scheduler": [(503, body)], "/ok": [(200, b"")]})
    found = [Check("database", app.base + "/ok"), Check("scheduler", app.base + "/scheduler"),
             Check("web app", "http://127.0.0.1:9/")]  # nothing listens on the discard port
    problems = heartbeat.run_round(found, timeout=2, sleep=_no_wait)
    assert problems == ["scheduler: HTTP 503 (fetch-jobs, send-reminders)", "web app: ConnectionRefusedError"]
    text = "\n".join(problems)
    for leak in ("secret.example.com", "riya@", "127.0.0.1", "overdue", "said no"):
        assert leak not in text


def test_ping_reports_success_and_failure_to_the_right_endpoints(server):
    monitor = server()
    assert heartbeat.ping(monitor.base + "/abc-123", [])
    assert heartbeat.ping(monitor.base + "/abc-123/", ["database: HTTP 503", "web app: TimeoutError"])
    assert monitor.posts == [("/abc-123", "all checks passed"),
                             ("/abc-123/fail", "database: HTTP 503\nweb app: TimeoutError")]


def test_an_unreachable_monitor_is_logged_not_raised(monkeypatch):
    logged: list[str] = []
    monkeypatch.setattr(heartbeat.log, "warning", lambda msg, *args: logged.append(msg % args))
    assert heartbeat.ping("http://127.0.0.1:9/abc", [], timeout=2) is False
    assert logged == ["could not reach the monitor: ConnectionRefusedError"]


def test_ping_report_is_capped():
    assert heartbeat.MAX_REPORT <= 10_000  # the monitor keeps only the first 100 kB; stay well under


@pytest.mark.parametrize("url", ["http://hc-ping.com/abc", "https://hc-ping.com", "https://hc-ping.com/a b",
                                 "file:///etc/passwd", "hc-ping.com/abc"])
def test_only_an_https_ping_url_is_accepted(monkeypatch, url):
    monkeypatch.setenv("HIREFINCH_HEARTBEAT_URL", url)
    with pytest.raises(SystemExit):
        heartbeat.ping_url_from_env()


def test_ping_url_is_optional(monkeypatch):
    monkeypatch.delenv("HIREFINCH_HEARTBEAT_URL", raising=False)
    assert heartbeat.ping_url_from_env() is None
    monkeypatch.setenv("HIREFINCH_HEARTBEAT_URL", " https://hc-ping.com/0b6c2b8e-1f3a-4c55-9d1e-2a7f5e6b8c90 ")
    assert heartbeat.ping_url_from_env() == "https://hc-ping.com/0b6c2b8e-1f3a-4c55-9d1e-2a7f5e6b8c90"


def test_once_and_test_alert_refuse_to_run_without_a_ping_url(monkeypatch):
    monkeypatch.delenv("HIREFINCH_HEARTBEAT_URL", raising=False)
    for flag in ("--once", "--test-alert"):
        with pytest.raises(SystemExit, match="not set"):
            heartbeat.main([flag])


def test_once_reports_a_round_and_exits_with_its_result(monkeypatch, server):
    monitor = server()
    app = server({"/readyz": [(200, b"")], "/healthz/scheduler": [(200, b"")], "/": [(500, b"")]})
    monkeypatch.setattr(heartbeat, "API", app.base)
    monkeypatch.setattr(heartbeat, "WEB", app.base)
    monkeypatch.setattr(heartbeat, "RETRY_AFTER", 0)
    monkeypatch.setattr(heartbeat, "_PING_URL", __import__("re").compile(r"http://\S+"))  # the local monitor
    monkeypatch.setenv("HIREFINCH_HEARTBEAT_URL", monitor.base + "/check")
    monkeypatch.delenv("HIREFINCH_PUBLIC_URL", raising=False)
    assert heartbeat.main(["--once"]) == 1
    assert monitor.posts == [("/check/fail", "web app: HTTP 500")]

    app.routes["/"] = [(200, b"")]
    assert heartbeat.main(["--once"]) == 0
    assert monitor.posts[-1] == ("/check", "all checks passed")
