from __future__ import annotations

import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from scripts import verify_cli


def _assert_json_failure_evidence(
    payload: dict[str, Any],
    *,
    require_console: bool = False,
) -> None:
    assert "passed" in payload or "status" in payload
    if "passed" in payload:
        assert payload["passed"] is False
    if "status" in payload:
        assert str(payload["status"]).upper() == "FAIL"

    checked_keys = ("errors", "console_errors") if require_console else ("errors",)
    found_non_empty = False
    for key in checked_keys:
        if key in payload:
            entries = payload[key]
            assert isinstance(entries, list)
            assert len(entries) >= 1
            found_non_empty = True
    assert found_non_empty


def _make_fake_playwright(event_name: str, event_arg: Any) -> Any:
    class FakePage:
        def __init__(self) -> None:
            self._handlers: dict[str, Any] = {}

        def on(self, event: str, handler: Any) -> None:
            self._handlers[event] = handler

        def goto(self, url: str, wait_until: str = "load") -> None:
            handler = self._handlers.get(event_name)
            if handler is not None:
                handler(event_arg)

        def screenshot(self, path: str) -> None:
            return None

        def fill(self, selector: str, value: str) -> None:
            return None

        def click(self, selector: str) -> None:
            return None

        def wait_for_selector(self, selector: str) -> None:
            return None

        def reload(self, wait_until: str = "load") -> None:
            return None

        def text_content(self, selector: str) -> str:
            return "自动实机冒烟任务"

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
        def launch(self, **kwargs: Any) -> FakeBrowser:
            return FakeBrowser()

    @contextmanager
    def fake_sync_playwright() -> Iterator[Any]:
        yield SimpleNamespace(chromium=FakeChromium())

    return fake_sync_playwright


def test_check_route_empty_runtime_error_fails_with_json_evidence(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def raise_empty_error(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError()

    monkeypatch.setattr(verify_cli.urllib.request, "urlopen", raise_empty_error)
    args = argparse.Namespace(route="/tasks", json=True)

    rc = verify_cli.cmd_check_route(args)
    out = capsys.readouterr().out.strip()

    assert rc != 0
    payload = json.loads(out)
    assert isinstance(payload, dict)
    assert payload.get("route") == "/tasks"
    _assert_json_failure_evidence(payload)


@pytest.mark.parametrize(
    ("event_name", "event_arg"),
    [
        ("pageerror", RuntimeError()),
        ("console", SimpleNamespace(type="error", text="")),
    ],
)
def test_smoke_empty_error_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    event_name: str,
    event_arg: Any,
) -> None:
    monkeypatch.setattr(
        verify_cli,
        "_try_import_playwright",
        lambda: _make_fake_playwright(event_name, event_arg),
    )
    args = argparse.Namespace(
        shard="1/1",
        out=str(tmp_path),
        no_browser=False,
        json=True,
    )

    rc = verify_cli.cmd_smoke(args)
    out = capsys.readouterr().out.strip()

    assert rc != 0
    if out.startswith("{"):
        payload = json.loads(out)
        assert isinstance(payload, dict)
        _assert_json_failure_evidence(payload, require_console=True)
    else:
        assert "Status: FAIL" in out
        assert "Console Errors: 1" in out
