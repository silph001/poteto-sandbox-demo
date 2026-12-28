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
    out_dir: Path,
    capsys: pytest.CaptureFixture[str],
    **overrides: Any,
) -> tuple[int, dict[str, Any]]:
    args = SimpleNamespace(
        shard=overrides.pop("shard", "1/1"),
        out=str(overrides.pop("out", out_dir)),
        no_browser=overrides.pop("no_browser", True),
        json=True,
    )
    for key, value in overrides.items():
        setattr(args, key, value)
    code = verify_cli.cmd_smoke(args)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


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
    evidence = report["evidence"]
    assert evidence["http_status"] == 200
    assert evidence["final_http_status"] == 200
    assert evidence["console_error_count"] == 0
    assert evidence["network_5xx_count"] == 0
    assert "screenshot_before" not in evidence["artifacts"]
    assert "screenshot_after" not in evidence["artifacts"]
    for name in ("report", "summary", "statechart"):
        assert Path(evidence["artifacts"][name]).is_file()
    assert (tmp_path / "smoke_report.json").is_file()
    assert (tmp_path / "smoke_summary.md").is_file()
    assert (tmp_path / "statechart.mmd").is_file()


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
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_create_server = verify_cli.create_server

    def wrapped_create_server(host: str, port: int, db: Path) -> Any:
        server = original_create_server(host, port, db)
        handler_cls = server.RequestHandlerClass
        original_get = handler_cls.do_GET

        def patched_get(handler: Any) -> None:
            if urllib.parse.urlparse(handler.path).path == "/tasks":
                handler._send_json(500, {"error": "tasks down"})
                return
            original_get(handler)

        handler_cls.do_GET = patched_get
        return server

    monkeypatch.setattr(verify_cli, "create_server", wrapped_create_server)
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert report["evidence"]["http_status"] == 500
    assert any("500" in item and "/tasks" in item for item in report["network_5xx"])
    assert report["errors"]


def test_smoke_empty_exception_message_is_reported(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError()

    monkeypatch.setattr(verify_cli, "_http_json", boom)
    code, report = _run_smoke(tmp_path, capsys)
    assert code == 1
    assert report["passed"] is False
    assert report["evidence"]["http_status"] == 200
    assert report["errors"]
    assert any("RuntimeError" in item for item in report["errors"])


def test_smoke_falls_back_when_playwright_import_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: None)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["engine"] == "http"
    assert report["passed"] is True
    assert report["evidence"]["fallback_reason"]


def test_smoke_falls_back_when_browser_launch_fails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Chromium:
        def launch(self) -> Any:
            raise RuntimeError("browser executable is missing")

    class Playwright:
        chromium = Chromium()

    class Context:
        def __enter__(self) -> Playwright:
            return Playwright()

        def __exit__(self, *args: Any) -> bool:
            return False

    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: Context)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["passed"] is True
    assert "browser executable is missing" in str(
        report["evidence"]["fallback_reason"]
    )
    assert "screenshot_before" not in report["evidence"]["artifacts"]


def test_smoke_handles_playwright_enter_exception(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Context:
        def __enter__(self) -> Any:
            raise RuntimeError("pw init boom")

        def __exit__(self, *args: Any) -> bool:
            return False

    monkeypatch.setattr(verify_cli, "_try_import_playwright", lambda: Context)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "http-fallback"
    assert report["passed"] is True
    assert "pw init boom" in str(report["evidence"]["fallback_reason"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_browser_flow_error_still_outputs_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakePage:
        def on(self, *args: Any, **kwargs: Any) -> None:
            return None

        def goto(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("nav boom")

        def close(self) -> None:
            return None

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
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeContextManager:
        def __enter__(self) -> FakePlaywright:
            return FakePlaywright()

        def __exit__(self, *args: Any) -> bool:
            return False

    monkeypatch.setattr(
        verify_cli, "_try_import_playwright", lambda: FakeContextManager
    )
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["passed"] is False
    assert report["errors"]
    assert any("nav boom" in item for item in report["errors"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_playwright_exit_exception_still_outputs_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        status = 200

    class FakeToggleResponse:
        status = 200

    class FakeResponseInfo:
        value = FakeToggleResponse()

        def __enter__(self) -> FakeResponseInfo:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    class FakePage:
        def on(self, *args: Any, **kwargs: Any) -> None:
            return None

        def goto(self, *args: Any, **kwargs: Any) -> FakeResponse:
            return FakeResponse()

        def screenshot(self, path: str) -> None:
            Path(path).write_bytes(b"png")

        def fill(self, *args: Any, **kwargs: Any) -> None:
            return None

        def click(self, *args: Any, **kwargs: Any) -> None:
            return None

        def wait_for_selector(self, *args: Any, **kwargs: Any) -> None:
            return None

        def expect_response(self, *args: Any, **kwargs: Any) -> FakeResponseInfo:
            return FakeResponseInfo()

        def wait_for_function(self, *args: Any, **kwargs: Any) -> None:
            return None

        def reload(self, *args: Any, **kwargs: Any) -> None:
            return None

        def evaluate(self, *args: Any, **kwargs: Any) -> dict[str, bool]:
            return {"present": True, "done": True}

        def close(self) -> None:
            return None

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
            return FakeBrowser()

    class FakePlaywright:
        chromium = FakeChromium()

    class FakeContextManager:
        def __enter__(self) -> FakePlaywright:
            return FakePlaywright()

        def __exit__(self, *args: Any) -> bool:
            raise RuntimeError("pw exit boom")

    monkeypatch.setattr(
        verify_cli, "_try_import_playwright", lambda: FakeContextManager
    )
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 1
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is False
    assert any("pw exit boom" in item for item in report["errors"])
    assert (tmp_path / "smoke_report.json").is_file()


def test_smoke_playwright_waits_for_toggle_completion(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_toggle = TaskService.toggle_task

    def slow_toggle(self: TaskService, task_id: int) -> Any:
        time.sleep(1.5)
        return original_toggle(self, task_id)

    monkeypatch.setattr(TaskService, "toggle_task", slow_toggle)
    code, report = _run_smoke(tmp_path, capsys, no_browser=False)
    assert code == 0
    assert report["mode"] == "playwright-chromium"
    assert report["passed"] is True
    assert report["errors"] == []
    assert "screenshot_before" in report["evidence"]["artifacts"]
    assert "screenshot_after" in report["evidence"]["artifacts"]
