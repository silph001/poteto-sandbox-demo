from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import verify_cli
from src.core.service import TaskService


def _run_smoke(
    out_dir: Path, capsys: pytest.CaptureFixture[str], **overrides: Any
) -> tuple[int, dict[str, Any]]:
    args = SimpleNamespace(
        shard=overrides.pop("shard", "1/1"),
        out=str(overrides.pop("out", out_dir)),
        no_browser=overrides.pop("no_browser", True),
        json=True,
    )
    for k, v in overrides.items():
        setattr(args, k, v)
    code = verify_cli.cmd_smoke(args)
    return code, json.loads(capsys.readouterr().out)


def _fake_pw_factory(
    *,
    goto_exc: Exception | None = None,
    exit_exc: Exception | None = None,
    launch_exc: Exception | None = None,
    enter_exc: Exception | None = None,
    console_error: str | None = None,
    page_error: str | None = None,
) -> Any:
    class FakeResp:
        status = 200

    class FakeRespInfo:
        value = FakeResp()

        def __enter__(self) -> FakeRespInfo:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    def noop(self, *args: Any, **kwargs: Any) -> None:
        return None

    class FakePage:
        def __init__(self) -> None:
            self.handlers: dict[str, Any] = {}

        def on(self, event: str, handler: Any) -> None:
            self.handlers[event] = handler

        def goto(self, *args: Any, **kwargs: Any) -> FakeResp:
            if goto_exc is not None:
                raise goto_exc
            if console_error is not None and "console" in self.handlers:
                self.handlers["console"](SimpleNamespace(type="error", text=console_error))
            if page_error is not None and "pageerror" in self.handlers:
                self.handlers["pageerror"](page_error)
            return FakeResp()

        def screenshot(self, path: str) -> None:
            Path(path).write_bytes(b"\x89PNG\r\n\x1a\nfake")

        def expect_response(self, *args: Any, **kwargs: Any) -> FakeRespInfo:
            return FakeRespInfo()

        def evaluate(self, *args: Any, **kwargs: Any) -> dict[str, bool]:
            return {"present": True, "done": True}

        fill = click = wait_for_selector = wait_for_function = reload = close = noop

    class FakeContext:
        def new_page(self) -> FakePage:
            return FakePage()

        def close(self) -> None:
            return None

    class FakeBrowser:
        def new_context(self, **kwargs: Any) -> FakeContext:
            return FakeContext()

        def close(self) -> None:
            return None

    class FakeChromium:
        def launch(self) -> FakeBrowser:
            if launch_exc is not None:
                raise launch_exc
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeCM:
        def __enter__(self) -> FakePlaywright:
            if enter_exc is not None:
                raise enter_exc
            return FakePlaywright()

        def __exit__(self, *args: Any) -> bool:
            if exit_exc is not None:
                raise exit_exc
            return False

    return FakeCM


def test_smoke_json_http_fallback_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 0
    assert report["schema_version"] == "1.0"
    assert report["command"] == "smoke"
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["mode"] == "http-fallback"
    assert report["route"] == "/tasks"
    assert report["console_errors"] == []
    assert report["network_4xx"] == []
    assert report["network_5xx"] == []
    assert report["errors"] == []
    assert report["screenshots"] == []
    assert report["duration_ms"] >= 0
    ev = report["evidence"]
    assert ev["http_status"] == 200
    assert ev["final_http_status"] == 200
    assert ev["console_error_count"] == 0
    assert ev["network_5xx_count"] == 0
    assert "screenshot_before" not in ev["artifacts"]
    assert "screenshot_after" not in ev["artifacts"]
    for name in ("report", "summary", "statechart"):
        assert Path(ev["artifacts"][name]).is_file()


def test_smoke_json_cleans_stale_screenshots(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tasks_before.png").write_bytes(b"stale-before")
    (tmp_path / "tasks_after.png").write_bytes(b"stale-after")
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 0
    assert "screenshot_before" not in report["evidence"]["artifacts"]
    assert "screenshot_after" not in report["evidence"]["artifacts"]
    assert not (tmp_path / "tasks_before.png").exists()
    assert not (tmp_path / "tasks_after.png").exists()


def test_smoke_http_fallback_requests_tasks_route(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    orig = verify_cli.create_server

    def wrapped(host: str, port: int, db: Path) -> Any:
        srv = orig(host, port, db)
        cls = srv.RequestHandlerClass
        orig_get = cls.do_GET

        def patched_get(handler: Any) -> None:
            if urllib.parse.urlparse(handler.path).path == "/tasks":
                handler._send_json(500, {"error": "tasks down"})
                return
            orig_get(handler)

        cls.do_GET = patched_get
        return srv

    monkeypatch.setattr(verify_cli, "create_server", wrapped)
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert report["evidence"]["http_status"] == 500
    assert any("500" in item and "/tasks" in item for item in report["network_5xx"])
    assert report["errors"]


def test_smoke_empty_exception_message_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError()

    monkeypatch.setattr(verify_cli, "_http_json", boom)
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 1
    assert report["passed"] is False
    assert report["evidence"]["http_status"] == 200
    assert any("RuntimeError" in item for item in report["errors"])


def test_smoke_falls_back_when_playwright_import_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: None)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["engine"] == "http"
    assert report["passed"] is True
    assert report["evidence"]["fallback_reason"]


def test_smoke_falls_back_when_browser_launch_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(launch_exc=RuntimeError("browser executable is missing"))
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["passed"] is True
    assert "browser executable is missing" in str(report["evidence"]["fallback_reason"])
    assert "screenshot_before" not in report["evidence"]["artifacts"]


def test_smoke_handles_playwright_enter_exception(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(enter_exc=RuntimeError("pw init boom"))
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["passed"] is True
    assert "pw init boom" in str(report["evidence"]["fallback_reason"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_browser_flow_error_still_outputs_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(goto_exc=RuntimeError("nav boom"))
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["passed"] is False
    assert any("nav boom" in item for item in report["errors"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_playwright_exit_exception_still_outputs_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(exit_exc=RuntimeError("pw exit boom"))
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is False
    assert any("pw exit boom" in item for item in report["errors"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_console_error_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(console_error="Uncaught TypeError: boom")
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert "Uncaught TypeError: boom" in report["console_errors"]
    assert "Uncaught TypeError: boom" in report["errors"]


def test_smoke_pageerror_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(page_error="ReferenceError: missing is not defined")
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert "ReferenceError: missing is not defined" in report["console_errors"]


def test_smoke_zero_console_error_writes_screenshots_and_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory()
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["console_errors"] == []
    assert report["duration_ms"] >= 0
    assert len(report["screenshots"]) == 2
    for shot in report["screenshots"]:
        assert Path(shot).is_file()
    assert Path(report["evidence"]["artifacts"]["screenshot_before"]).is_file()
    assert Path(report["evidence"]["artifacts"]["screenshot_after"]).is_file()


def test_check_route_console_error_returns_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory(console_error="route console boom")
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    args = SimpleNamespace(route="/tasks", out=str(tmp_path), no_browser=False, json=True)
    code = verify_cli.cmd_check_route(args)
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert "route console boom" in report["console_errors"]


def test_check_route_zero_console_error_writes_screenshot_and_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pw = _fake_pw_factory()
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: pw)
    args = SimpleNamespace(route="/tasks", out=str(tmp_path), no_browser=False, json=True)
    code = verify_cli.cmd_check_route(args)
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["console_errors"] == []
    assert report["duration_ms"] >= 0
    assert len(report["screenshots"]) == 1
    assert Path(report["screenshots"][0]).is_file()
    assert Path(report["evidence"]["artifacts"]["screenshot"]).is_file()


def test_doctor_json_and_text_output(capsys: pytest.CaptureFixture[str]) -> None:
    code = verify_cli.cmd_doctor(SimpleNamespace(json=True))
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert report["schema_version"] == "1.0"
    assert report["command"] == "doctor"
    assert report["passed"] is True
    assert report["status"] == "PASS"
    assert report["duration_ms"] >= 0
    for key in ("python", "feature_map", "dependencies", "port", "browser"):
        assert key in report["checks"]
    assert verify_cli.cmd_doctor(SimpleNamespace(json=False)) == 0
    text = capsys.readouterr().out
    assert "[doctor] feature_map:" in text
    assert "Status: PASS" in text


def test_doctor_fails_when_feature_map_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(verify_cli, "ROOT", tmp_path)
    code = verify_cli.cmd_doctor(SimpleNamespace(json=True))
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert report["checks"]["feature_map"]["ok"] is False


def test_smoke_playwright_waits_for_toggle_completion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    orig_toggle = TaskService.toggle_task

    def slow_toggle(self: TaskService, task_id: int) -> Any:
        time.sleep(1.5)
        return orig_toggle(self, task_id)

    monkeypatch.setattr(TaskService, "toggle_task", slow_toggle)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is True
    assert report["errors"] == []
    assert "screenshot_before" in report["evidence"]["artifacts"]
    assert "screenshot_after" in report["evidence"]["artifacts"]
