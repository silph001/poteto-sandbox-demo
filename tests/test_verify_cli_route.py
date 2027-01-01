from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import verify_cli


def _run_check_route(
    capsys: pytest.CaptureFixture[str],
    route: str = "/healthz",
    out_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    ns = SimpleNamespace(route=route, json=True)
    if out_dir is not None:
        ns.out = str(out_dir)
    code = verify_cli.cmd_check_route(ns)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_check_route_json_healthz(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, report = _run_check_route(capsys, "/healthz")
    assert code == 0
    assert report["schema_version"] == "1.0"
    assert report["command"] == "check-route"
    assert report["route"] == "/healthz"
    assert report["target"] == "/healthz"
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["evidence"]["http_status"] == 200
    assert report["evidence"]["final_http_status"] == 200


def test_check_route_json_root_records_redirect_chain(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    code, report = _run_check_route(capsys, "/", out_dir=tmp_path)
    assert code == 0
    assert report["passed"] is True
    evidence = report["evidence"]
    assert evidence["http_status"] == 302
    assert evidence["final_http_status"] == 200
    chain = evidence["redirect_chain"]
    assert chain[0]["status"] == 302
    assert chain[0]["location"] == "/tasks"
    assert chain[-1]["status"] == 200
    assert chain[-1]["url"].endswith("/tasks")


def test_check_route_json_not_found_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, report = _run_check_route(capsys, "/not-found")
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert report["network_4xx"]
    assert report["errors"]


def test_check_route_healthz_query_degraded_fails(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            body = b'{"status": "degraded"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    @contextmanager
    def fake_server() -> Any:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()

    monkeypatch.setattr(verify_cli, "live_sandbox_server", fake_server)
    code, report = _run_check_route(capsys, "/healthz?probe=1")
    assert code == 1
    assert report["passed"] is False
    assert any("healthz" in item for item in report["errors"])


def test_check_route_json_non_json_healthz_fails(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            body = b"plain text"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    @contextmanager
    def fake_server() -> Any:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}"
        finally:
            server.shutdown()
            server.server_close()

    monkeypatch.setattr(verify_cli, "live_sandbox_server", fake_server)
    code, report = _run_check_route(capsys, "/healthz")
    assert code == 1
    assert report["passed"] is False
    assert report["errors"]
