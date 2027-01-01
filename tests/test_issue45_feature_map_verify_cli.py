from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import verify_cli

ROOT = Path(__file__).resolve().parent.parent


def test_feature_map_has_navigation_contract_and_subdoc_index() -> None:
    text = (ROOT / "FEATURE_MAP.md").read_text("utf-8")
    for field in (
        "路由路径",
        "进入路径",
        "语义选择器",
        "data-testid",
        "ARIA",
        "异步完成态轮询/断言条件",
    ):
        assert field in text
    assert "| 路由路径 | 进入路径 |" in text
    assert "docs/feature-map/" in text
    assert "子文档索引" in text


def test_verify_cli_respects_400_line_limit() -> None:
    lines = (ROOT / "scripts" / "verify_cli.py").read_text("utf-8").splitlines()
    assert len(lines) <= 400


def test_doctor_checks_dependencies_port_browser_and_feature_map(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = verify_cli.cmd_doctor(SimpleNamespace(json=True))
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    checks = report["checks"]
    assert checks["dependencies"]["ok"] is True
    assert checks["port"]["ok"] is True
    assert checks["feature_map"]["ok"] is True
    assert "ok" in checks["browser"]
    assert "available" in checks["browser"]
    assert "detail" in checks["browser"]

    monkeypatch.setattr(verify_cli, "ROOT", tmp_path)
    code = verify_cli.cmd_doctor(SimpleNamespace(json=True))
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["passed"] is False
    assert report["checks"]["feature_map"]["ok"] is False


def _fake_pw(event: str, message: str) -> Any:
    class FakeResp:
        status = 200

    class FakeRespInfo:
        value = FakeResp()

        def __enter__(self) -> FakeRespInfo:
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

    def noop(self: Any, *args: Any, **kwargs: Any) -> None:
        return None

    class FakePage:
        def __init__(self) -> None:
            self.handlers: dict[str, Any] = {}

        def on(self, name: str, handler: Any) -> None:
            self.handlers[name] = handler

        def goto(self, *args: Any, **kwargs: Any) -> FakeResp:
            if event == "console" and "console" in self.handlers:
                self.handlers["console"](SimpleNamespace(type="error", text=message))
            if event == "pageerror" and "pageerror" in self.handlers:
                self.handlers["pageerror"](message)
            return FakeResp()

        def screenshot(self, path: str) -> None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\x89PNG\r\n\x1a\nfake")

        def expect_response(self, *args: Any, **kwargs: Any) -> FakeRespInfo:
            return FakeRespInfo()

        def evaluate(self, *args: Any, **kwargs: Any) -> dict[str, bool]:
            return {"present": True, "done": True}

        fill = click = wait_for_selector = wait_for_function = reload = noop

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

    class FakeCM:
        def __enter__(self) -> FakePlaywright:
            return FakePlaywright()

        def __exit__(self, *args: Any) -> bool:
            return False

    return FakeCM


@pytest.mark.parametrize("command", ["smoke", "check-route"])
@pytest.mark.parametrize("event", ["console", "pageerror"])
def test_console_errors_and_page_errors_fail_commands(
    command: str,
    event: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = f"{command}-{event}-boom"
    monkeypatch.setattr(
        verify_cli, "_try_import_playwright", lambda: _fake_pw(event, message)
    )
    if command == "smoke":
        args = SimpleNamespace(
            shard="1/1", out=str(tmp_path), no_browser=False, json=True
        )
        code = verify_cli.cmd_smoke(args)
    else:
        args = SimpleNamespace(
            route="/tasks", out=str(tmp_path), no_browser=False, json=True
        )
        code = verify_cli.cmd_check_route(args)
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert report["passed"] is False
    assert report["status"] == "FAIL"
    assert message in report["console_errors"]
