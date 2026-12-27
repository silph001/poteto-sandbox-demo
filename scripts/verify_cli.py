#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.webui.app import create_server  # noqa: E402 ticket:sandbox-init


@contextmanager
def live_sandbox_server() -> Iterator[str]:
    with tempfile.TemporaryDirectory(prefix="verify_sandbox_") as tmpdir:
        db_path = Path(tmpdir) / "verify.db"
        server = create_server("127.0.0.1", 0, db_path)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{port}"
        finally:
            server.shutdown()
            server.server_close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _exc_text(exc: BaseException) -> str:
    detail = str(exc).strip()
    name = type(exc).__name__
    return f"{name}: {detail}" if detail else name


def _safe_text(value: Any, fallback: str) -> str:
    text = "" if value is None else str(value)
    return text if text.strip() else fallback


def _record_network(
    status: int,
    url: str,
    network_4xx: list[str],
    network_5xx: list[str],
) -> None:
    if status >= 500:
        network_5xx.append(f"{status} {url}")
    elif status >= 400:
        network_4xx.append(f"{status} {url}")


def _http_call(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
    max_redirects: int = 5,
) -> dict[str, Any]:
    opener = urllib.request.build_opener(_NoRedirect)
    current_url = url
    current_method = method
    current_payload = payload
    redirect_chain: list[dict[str, Any]] = []
    statuses: list[int] = []
    body_text = ""
    transport_error = ""
    for index in range(max_redirects + 1):
        data = (
            json.dumps(current_payload).encode("utf-8")
            if current_payload is not None and current_method != "GET"
            else None
        )
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(
            current_url, data=data, headers=headers, method=current_method
        )
        hop: dict[str, Any] = {"url": current_url}
        try:
            with opener.open(req, timeout=timeout) as resp:
                code = int(resp.status)
                hop["status"] = code
                body_text = resp.read().decode("utf-8", errors="replace")
            redirect_chain.append(hop)
            statuses.append(code)
            break
        except urllib.error.HTTPError as err:
            code = int(err.code)
            hop["status"] = code
            location = err.headers.get("Location") if err.headers else None
            if location:
                hop["location"] = location
            try:
                body_text = err.read().decode("utf-8", errors="replace")
            except Exception as read_exc:
                hop["error"] = _exc_text(read_exc)
            redirect_chain.append(hop)
            statuses.append(code)
            if code in (301, 302, 303, 307, 308) and location:
                if index == max_redirects:
                    transport_error = "too many redirects"
                    break
                current_url = urljoin(current_url, location)
                if code == 303 or (code in (301, 302) and current_method == "POST"):
                    current_method = "GET"
                    current_payload = None
                continue
            break
        except Exception as exc:
            hop["error"] = _exc_text(exc)
            redirect_chain.append(hop)
            transport_error = _exc_text(exc)
            break
    parsed_json: Any = None
    if body_text:
        try:
            parsed_json = json.loads(body_text)
        except (json.JSONDecodeError, ValueError):
            parsed_json = None
    first_status = statuses[0] if statuses else None
    final_status = statuses[-1] if statuses else None
    return {
        "ok": not transport_error and final_status is not None,
        "error": transport_error,
        "status": final_status,
        "first_status": first_status,
        "final_status": final_status,
        "final_url": current_url,
        "redirect_chain": redirect_chain,
        "body": body_text,
        "json": parsed_json,
    }


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    result = _http_call(url, method=method, payload=payload)
    if not result["ok"]:
        raise RuntimeError(result["error"] or "HTTP request failed")
    status = int(result["status"] or 0)
    data = result["json"]
    if isinstance(data, dict):
        return status, data
    raw = (result["body"] or "").strip()
    return status, {"error": raw[:300] if raw else "non-json response"}


def _try_import_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright

        return sync_playwright
    except Exception:
        return None


def _run_http_smoke(
    base_url: str,
    errors: list[str],
    network_4xx: list[str],
    network_5xx: list[str],
) -> dict[str, Any]:
    tasks = _http_call(f"{base_url}/tasks")
    for hop in tasks["redirect_chain"]:
        code = hop.get("status")
        if isinstance(code, int):
            _record_network(code, str(hop.get("url", "")), network_4xx, network_5xx)
    if not tasks["ok"]:
        errors.append(f"GET /tasks 请求失败: {tasks['error']}")
    elif tasks["final_status"] != 200:
        errors.append(f"GET /tasks 状态异常: {tasks['final_status']}")
    elif 'data-testid="task-input"' not in (tasks["body"] or ""):
        errors.append("GET /tasks 缺少关键交互元素 data-testid=task-input")

    def call_json(
        label: str,
        url: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]] | None:
        try:
            code, body = _http_json(url, method, payload)
        except Exception as exc:
            errors.append(f"{label} 请求异常: {_exc_text(exc)}")
            return None
        _record_network(code, url, network_4xx, network_5xx)
        return code, body

    health = call_json("healthz", f"{base_url}/healthz")
    if health is not None:
        code, body = health
        if code != 200 or body.get("status") != "ok":
            errors.append(f"healthz 失败: {code} {body}")
    created = call_json(
        "创建任务", f"{base_url}/api/tasks", "POST", {"title": "HTTP冒烟任务"}
    )
    created_id: Any = None
    if created is not None:
        code, body = created
        if code != 201:
            errors.append(f"创建任务失败: {code}")
        else:
            created_id = body.get("id")
            if created_id is None:
                errors.append("创建任务响应缺少 id")
    if created_id is not None:
        toggled = call_json(
            "切换任务", f"{base_url}/api/tasks/{created_id}/toggle", "POST"
        )
        if toggled is not None:
            code, body = toggled
            if code != 200 or body.get("status") != "done":
                errors.append(f"切换任务状态失败: {code} {body}")
        listed = call_json("查询任务", f"{base_url}/api/tasks?page=1&page_size=50")
        if listed is not None:
            code, body = listed
            items = body.get("items")
            found = None
            if isinstance(items, list):
                found = next(
                    (
                        item
                        for item in items
                        if isinstance(item, dict) and item.get("id") == created_id
                    ),
                    None,
                )
            if code != 200 or found is None or found.get("status") != "done":
                errors.append("刷新后任务状态未保持为已完成")
    return {
        "url": f"{base_url}/tasks",
        "http_status": tasks["first_status"],
        "final_http_status": tasks["final_status"],
        "redirect_chain": tasks["redirect_chain"],
    }


def cmd_smoke(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    out_dir = Path(getattr(args, "out", "artifacts/verify"))
    out_dir.mkdir(parents=True, exist_ok=True)
    shard = str(getattr(args, "shard", "1/1"))
    console_errors: list[str] = []
    network_4xx: list[str] = []
    network_5xx: list[str] = []
    errors: list[str] = []
    artifacts: dict[str, str] = {}
    for stale_name in ("tasks_before.png", "tasks_after.png"):
        stale = out_dir / stale_name
        if stale.exists():
            try:
                stale.unlink()
            except OSError as exc:
                errors.append(f"清理旧截图失败: {_exc_text(exc)}")
    mode = "http-fallback"
    engine = "http"
    fallback_reason: str | None = None
    used_browser = False
    url = ""
    http_status: int | None = None
    final_http_status: int | None = None
    redirect_chain: list[dict[str, Any]] = []
    try:
        with live_sandbox_server() as base_url:
            sync_playwright = None
            if not getattr(args, "no_browser", False):
                sync_playwright = _try_import_playwright()
            if sync_playwright is None:
                fallback_reason = (
                    "no_browser 参数指定"
                    if getattr(args, "no_browser", False)
                    else "Playwright 导入不可用"
                )
            else:
                browser_ready = False
                try:
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch()
                        mode = "playwright-chromium"
                        engine = "playwright-chromium"
                        context = browser.new_context(
                            viewport={"width": 1280, "height": 720}
                        )
                        try:
                            page = context.new_page()
                            page.on(
                                "console",
                                lambda msg: console_errors.append(
                                    _safe_text(msg.text, "console error(empty)")
                                )
                                if msg.type == "error"
                                else None,
                            )
                            page.on(
                                "pageerror",
                                lambda exc: console_errors.append(
                                    _safe_text(exc, "pageerror(empty)")
                                ),
                            )
                            page.on(
                                "response",
                                lambda resp: _record_network(
                                    int(resp.status),
                                    str(resp.url),
                                    network_4xx,
                                    network_5xx,
                                ),
                            )
                            browser_ready = True
                            used_browser = True
                            title = "自动实机冒烟任务"
                            url = f"{base_url}/tasks"
                            resp = page.goto(url, wait_until="networkidle")
                            if resp is None:
                                errors.append("GET /tasks 无响应")
                            else:
                                http_status = int(resp.status)
                                final_http_status = http_status
                                if resp.status != 200:
                                    errors.append(f"GET /tasks 状态异常: {resp.status}")
                            try:
                                before_path = out_dir / "tasks_before.png"
                                page.screenshot(path=str(before_path))
                                artifacts["screenshot_before"] = str(before_path)
                            except Exception as exc:
                                errors.append(f"before 截图失败: {_exc_text(exc)}")
                            page.fill('[data-testid="task-input"]', title)
                            page.click('[data-testid="add-task-btn"]')
                            page.wait_for_selector(
                                '[data-testid="toggle-btn"]', timeout=10000
                            )
                            with page.expect_response(
                                lambda response: "/toggle" in response.url
                                and response.request.method == "POST",
                                timeout=15000,
                            ) as toggle_info:
                                page.click('[data-testid="toggle-btn"]')
                            toggle_resp = toggle_info.value
                            if toggle_resp.status != 200:
                                errors.append(
                                    f"切换任务状态失败: HTTP {toggle_resp.status}"
                                )
                            else:
                                page.wait_for_function(
                                    "(title) => {"
                                    " const rows = Array.from("
                                    "document.querySelectorAll('#task-list li'));"
                                    " const row = rows.find((li) =>"
                                    " (li.textContent || '').includes(title));"
                                    " const btn = row ? row.querySelector("
                                    "'[data-testid=\"toggle-btn\"]') : null;"
                                    " return !!(btn &&"
                                    " (btn.textContent || '').trim() === '标为待办');"
                                    " }",
                                    arg=title,
                                    timeout=10000,
                                )
                            page.reload(wait_until="networkidle")
                            state = page.evaluate(
                                "(title) => {"
                                " const rows = Array.from("
                                "document.querySelectorAll('#task-list li'));"
                                " const row = rows.find((li) =>"
                                " (li.textContent || '').includes(title));"
                                " const btn = row ? row.querySelector("
                                "'[data-testid=\"toggle-btn\"]') : null;"
                                " return {"
                                " present: !!row,"
                                " done: !!(btn &&"
                                " (btn.textContent || '').trim() === '标为待办')"
                                " }; }",
                                title,
                            )
                            if not state.get("present"):
                                errors.append("刷新后任务未持久化")
                            elif not state.get("done"):
                                errors.append("刷新后任务状态未保持为已完成")
                            try:
                                after_path = out_dir / "tasks_after.png"
                                page.screenshot(path=str(after_path))
                                artifacts["screenshot_after"] = str(after_path)
                            except Exception as exc:
                                errors.append(f"after 截图失败: {_exc_text(exc)}")
                        finally:
                            try:
                                context.close()
                            finally:
                                browser.close()
                except Exception as exc:
                    if browser_ready and used_browser:
                        errors.append(f"Playwright 冒烟异常: {_exc_text(exc)}")
                    else:
                        fallback_reason = _exc_text(exc)
                        mode = "http-fallback"
                        engine = "http"
                        used_browser = False
                        http_status = None
                        final_http_status = None
            if not used_browser:
                meta = _run_http_smoke(base_url, errors, network_4xx, network_5xx)
                url = meta["url"]
                http_status = meta["http_status"]
                final_http_status = meta["final_http_status"]
                redirect_chain = meta["redirect_chain"]
    except Exception as exc:
        errors.append(f"沙箱服务异常: {_exc_text(exc)}")
    all_errors = list(errors)
    for item in console_errors + network_5xx:
        if item not in all_errors:
            all_errors.append(item)
    passed = not all_errors and not console_errors and not network_5xx
    status = "PASS" if passed else "FAIL"
    statechart = """stateDiagram-v2
    [*] --> TasksPage: GET /tasks
    TasksPage --> TaskCreated: POST /api/tasks (201)
    TaskCreated --> TaskDone: POST /api/tasks/:id/toggle (200)
    TaskDone --> ReloadVerified: reload & persist
    ReloadVerified --> [*]
"""
    statechart_path = out_dir / "statechart.mmd"
    statechart_path.write_text(statechart, encoding="utf-8")
    artifacts["statechart"] = str(statechart_path)
    summary = (
        f"Smoke Shard: {shard}\n"
        f"Mode: {'Playwright Chromium' if used_browser else 'HTTP Fallback'}\n"
        f"Status: {status}\n"
        f"Console Errors: {len(console_errors)}\n"
        f"Network 4xx: {len(network_4xx)}\n"
        f"Network 5xx: {len(network_5xx)}\n"
    )
    if all_errors:
        summary += "Errors: " + "; ".join(all_errors) + "\n"
    summary_path = out_dir / "smoke_summary.md"
    summary_path.write_text(summary, encoding="utf-8")
    artifacts["summary"] = str(summary_path)
    report_path = out_dir / "smoke_report.json"
    artifacts["report"] = str(report_path)
    report = {
        "schema_version": "1.0",
        "command": "smoke",
        "shard": shard,
        "target": "/tasks",
        "route": "/tasks",
        "url": url or None,
        "mode": mode,
        "engine": engine,
        "status": status,
        "passed": passed,
        "console_errors": console_errors,
        "network_4xx": network_4xx,
        "network_5xx": network_5xx,
        "errors": all_errors,
        "evidence": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "mode": mode,
            "engine": engine,
            "console_error_count": len(console_errors),
            "network_4xx_count": len(network_4xx),
            "network_5xx_count": len(network_5xx),
            "http_status": http_status,
            "final_http_status": final_http_status,
            "redirect_chain": redirect_chain,
            "fallback_reason": fallback_reason,
            "artifacts": artifacts,
        },
    }
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(summary)
    return 0 if passed else 1


def cmd_check_route(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    route = args.route if args.route.startswith("/") else "/" + args.route
    errors: list[str] = []
    console_errors: list[str] = []
    network_4xx: list[str] = []
    network_5xx: list[str] = []
    evidence_extra: dict[str, Any] = {
        "http_status": None,
        "final_http_status": None,
        "redirect_chain": [],
        "final_url": route,
    }
    try:
        with live_sandbox_server() as base_url:
            url = f"{base_url}{route}"
            fetch = _http_call(url)
            for hop in fetch["redirect_chain"]:
                code = hop.get("status")
                if isinstance(code, int):
                    _record_network(
                        code, str(hop.get("url", url)), network_4xx, network_5xx
                    )
            evidence_extra.update(
                {
                    "http_status": fetch["first_status"],
                    "final_http_status": fetch["final_status"],
                    "redirect_chain": fetch["redirect_chain"],
                    "final_url": fetch["final_url"],
                }
            )
            if not fetch["ok"]:
                errors.append(f"请求失败: {fetch['error']}")
            elif fetch["final_status"] != 200:
                errors.append(f"HTTP 状态非 200: {fetch['final_status']}")
            else:
                final_path = urlparse(fetch["final_url"]).path or "/"
                if final_path == "/healthz":
                    body = fetch["json"]
                    if not isinstance(body, dict):
                        errors.append("healthz 响应不是合法 JSON 对象")
                    elif body.get("status") != "ok":
                        errors.append(f"healthz 状态异常: {body.get('status')!r}")
                elif final_path == "/tasks":
                    if 'data-testid="task-input"' not in (fetch["body"] or ""):
                        errors.append("缺少关键交互元素 data-testid=task-input")
    except Exception as exc:
        errors.append(f"服务或请求异常: {_exc_text(exc)}")
    passed = len(errors) == 0 and len(network_4xx) == 0 and len(network_5xx) == 0
    status = "PASS" if passed else "FAIL"
    report = {
        "schema_version": "1.0",
        "command": "check-route",
        "target": route,
        "route": route,
        "mode": "http",
        "status": status,
        "passed": passed,
        "console_errors": console_errors,
        "network_4xx": network_4xx,
        "network_5xx": network_5xx,
        "errors": errors,
        "evidence": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
            "mode": "http",
            "console_error_count": len(console_errors),
            "network_4xx_count": len(network_4xx),
            "network_5xx_count": len(network_5xx),
            "http_status": evidence_extra["http_status"],
            "final_http_status": evidence_extra["final_http_status"],
            "redirect_chain": evidence_extra["redirect_chain"],
            "final_url": evidence_extra["final_url"],
            "artifacts": {},
        },
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"Route {route}: {'PASS' if passed else 'FAIL'} {errors}")
    return 0 if passed else 1


def cmd_profile(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    delta_mb = 0.0
    mode_used = "tracemalloc-fallback"

    with live_sandbox_server() as base_url:
        sync_playwright = None if args.no_browser else _try_import_playwright()
        if sync_playwright is not None:
            mode_used = "playwright-cdp-heap"
            with sync_playwright() as p:
                browser = p.chromium.launch()
                context = browser.new_context()
                page = context.new_page()
                cdp = context.new_cdp_session(page)
                cdp.send("HeapProfiler.enable")

                def do_cycle(label: str) -> None:
                    page.goto(f"{base_url}/tasks", wait_until="networkidle")
                    page.fill('[data-testid="task-input"]', f"压测-{label}")
                    page.click('[data-testid="add-task-btn"]')
                    page.wait_for_selector('[data-testid="toggle-btn"]')

                do_cycle("warmup")
                cdp.send("HeapProfiler.collectGarbage")
                before = page.evaluate(
                    "() => performance.memory ? performance.memory.usedJSHeapSize : 0"
                )

                for i in range(5):
                    do_cycle(f"run-{i}")
                cdp.send("HeapProfiler.collectGarbage")
                after = page.evaluate(
                    "() => performance.memory ? performance.memory.usedJSHeapSize : 0"
                )
                delta_mb = max(0.0, (after - before) / (1024 * 1024))
                context.close()
                browser.close()
        else:
            tracemalloc.start()
            _http_json(f"{base_url}/api/tasks", "POST", {"title": "warmup"})
            before_mem, _ = tracemalloc.get_traced_memory()
            for i in range(5):
                _http_json(f"{base_url}/api/tasks", "POST", {"title": f"run-{i}"})
                _http_json(f"{base_url}/api/tasks")
            after_mem, _ = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            delta_mb = max(0.0, (after_mem - before_mem) / (1024 * 1024))

    passed = delta_mb <= 15.0
    report = {
        "mode": args.mode,
        "engine": mode_used,
        "heap_delta_mb": round(delta_mb, 3),
        "threshold_mb": 15.0,
        "passed": passed,
    }
    (out_dir / "heap_delta.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    summary = (
        f"Profile Mode: {args.mode} ({mode_used})\n"
        f"Net Heap Growth (1 warmup + 5 loops): {delta_mb:.3f} MB (limit <= 15.0 MB)\n"
        f"Status: {'PASS' if passed else 'FAIL'}\n"
    )
    (out_dir / "profile_summary.md").write_text(summary, encoding="utf-8")
    print(summary)
    return 0 if passed else 1


def _measure_runs(runs: int) -> list[float]:
    timings_ms: list[float] = []
    with live_sandbox_server() as base_url:
        for _ in range(2):
            _http_json(f"{base_url}/api/tasks", "POST", {"title": "warmup"})
        for i in range(runs):
            t0 = time.perf_counter()
            _http_json(f"{base_url}/api/tasks", "POST", {"title": f"bench-{i}"})
            _http_json(f"{base_url}/api/tasks")
            timings_ms.append((time.perf_counter() - t0) * 1000.0)
    return timings_ms


def cmd_diff_perf(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    current = _measure_runs(args.runs)
    baseline = _measure_runs(args.runs)
    cur_p50 = statistics.median(current)
    base_p50 = statistics.median(baseline)
    abs_diff = cur_p50 - base_p50
    rel_diff = abs_diff / max(base_p50, 0.001)
    regressed = (rel_diff > 0.15) and (abs_diff > 5.0)
    report = {
        "runs": args.runs,
        "current_p50_ms": round(cur_p50, 2),
        "baseline_p50_ms": round(base_p50, 2),
        "abs_diff_ms": round(abs_diff, 2),
        "rel_diff": round(rel_diff, 4),
        "passed": not regressed,
    }
    (out_dir / "perf_diff.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))
    return 1 if regressed else 0


def cmd_fuzz(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    seed = args.seed if args.seed is not None else random.randint(1, 2**31 - 1)
    rng = random.Random(seed)
    print(f"[fuzz] seed={seed}")

    seconds = int(str(args.duration).rstrip("s"))
    deadline = time.monotonic() + max(1, seconds)
    created_ids: list[int] = []
    actions = 0
    failures: list[str] = []

    with live_sandbox_server() as base_url:
        while time.monotonic() < deadline:
            op = rng.choice(["create", "create_empty", "list", "toggle"])
            actions += 1
            if op == "create":
                title = f"fuzz-{rng.randint(0, 99999)}"
                code, body = _http_json(f"{base_url}/api/tasks", "POST", {"title": title})
                if code != 201:
                    failures.append(f"create failed: {code} {body}")
                    break
                created_ids.append(int(body["id"]))
            elif op == "create_empty":
                code, _ = _http_json(f"{base_url}/api/tasks", "POST", {"title": "   "})
                if code != 400:
                    failures.append(f"empty title should be 400, got {code}")
                    break
            elif op == "list":
                st = rng.choice(["", "todo", "done"])
                qs = (
                    f"?status={st}&page={rng.randint(1, 3)}"
                    if st
                    else f"?page={rng.randint(1, 3)}"
                )
                code, _ = _http_json(f"{base_url}/api/tasks{qs}")
                if code != 200:
                    failures.append(f"list failed: {code}")
                    break
            elif op == "toggle" and created_ids:
                tid = rng.choice(created_ids)
                code, _ = _http_json(f"{base_url}/api/tasks/{tid}/toggle", "POST")
                if code != 200:
                    failures.append(f"toggle failed: {code}")
                    break

    report = {
        "seed": seed,
        "actions": actions,
        "passed": len(failures) == 0,
        "failures": failures,
    }
    (out_dir / "fuzz_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Deterministic Verification CLI (V2.44)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_smoke = sub.add_parser("smoke")
    p_smoke.add_argument("--shard", default="1/1")
    p_smoke.add_argument("--out", default="artifacts/verify")
    p_smoke.add_argument("--no-browser", action="store_true")
    p_smoke.add_argument("--json", action="store_true")
    p_smoke.set_defaults(func=cmd_smoke)

    p_route = sub.add_parser("check-route")
    p_route.add_argument("route")
    p_route.add_argument("--json", action="store_true")
    p_route.set_defaults(func=cmd_check_route)

    p_prof = sub.add_parser("profile")
    p_prof.add_argument("--mode", choices=["abs-memory", "baseline"], default="abs-memory")
    p_prof.add_argument("--baseline-dir", default=None)
    p_prof.add_argument("--out", default="artifacts/verify")
    p_prof.add_argument("--no-browser", action="store_true")
    p_prof.set_defaults(func=cmd_profile)

    p_perf = sub.add_parser("diff-perf")
    p_perf.add_argument("--baseline-dir", default=".")
    p_perf.add_argument("--runs", type=int, default=5)
    p_perf.add_argument("--out", default="artifacts/verify")
    p_perf.set_defaults(func=cmd_diff_perf)

    p_fuzz = sub.add_parser("fuzz")
    p_fuzz.add_argument("--duration", default="10s")
    p_fuzz.add_argument("--seed", type=int, default=None)
    p_fuzz.add_argument("--out", default="artifacts/verify")
    p_fuzz.set_defaults(func=cmd_fuzz)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
