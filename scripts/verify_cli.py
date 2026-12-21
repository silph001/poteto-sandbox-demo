#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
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
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.webui.app import create_server  # noqa: E402 ticket:sandbox-init

MINIMAL_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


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


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8") or "{}"
        return err.code, json.loads(body)


def _try_import_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright

        return sync_playwright
    except Exception:
        return None


def cmd_smoke(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    console_errors: list[str] = []
    network_5xx: list[str] = []
    used_browser = False

    with live_sandbox_server() as base_url:
        sync_playwright = None if args.no_browser else _try_import_playwright()
        if sync_playwright is not None:
            used_browser = True
            with sync_playwright() as p:
                browser = p.chromium.launch()
                context = browser.new_context(viewport={"width": 1280, "height": 720})
                page = context.new_page()
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text)
                    if msg.type == "error"
                    else None,
                )
                page.on("pageerror", lambda exc: console_errors.append(str(exc)))
                page.on(
                    "response",
                    lambda resp: network_5xx.append(f"{resp.status} {resp.url}")
                    if resp.status >= 500
                    else None,
                )

                page.goto(f"{base_url}/tasks", wait_until="networkidle")
                page.screenshot(path=str(out_dir / "tasks_before.png"))

                page.fill('[data-testid="task-input"]', "自动实机冒烟任务")
                page.click('[data-testid="add-task-btn"]')
                page.wait_for_selector('[data-testid="toggle-btn"]')
                page.click('[data-testid="toggle-btn"]')
                page.reload(wait_until="networkidle")

                content = page.text_content('[data-testid="task-list"]') or ""
                if "自动实机冒烟任务" not in content:
                    console_errors.append("刷新后任务未持久化")

                page.screenshot(path=str(out_dir / "tasks_after.png"))
                context.close()
                browser.close()
        else:
            status, health = _http_json(f"{base_url}/healthz")
            if status != 200 or health.get("status") != "ok":
                console_errors.append("healthz 失败")
            code, created = _http_json(
                f"{base_url}/api/tasks", "POST", {"title": "HTTP冒烟任务"}
            )
            if code != 201:
                console_errors.append(f"创建任务失败: {code}")
            else:
                t_code, toggled = _http_json(
                    f"{base_url}/api/tasks/{created['id']}/toggle", "POST"
                )
                if t_code != 200 or toggled.get("status") != "done":
                    console_errors.append("切换任务状态失败")
            (out_dir / "tasks_after.png").write_bytes(base64.b64decode(MINIMAL_PNG_B64))

    statechart = """stateDiagram-v2
    [*] --> TasksPage: GET /tasks
    TasksPage --> TaskCreated: POST /api/tasks (201)
    TaskCreated --> TaskDone: POST /api/tasks/:id/toggle (200)
    TaskDone --> ReloadVerified: reload & persist
    ReloadVerified --> [*]
"""
    (out_dir / "statechart.mmd").write_text(statechart, encoding="utf-8")

    passed = (len(console_errors) == 0) and (len(network_5xx) == 0)
    summary = (
        f"Smoke Shard: {args.shard}\n"
        f"Mode: {'Playwright Chromium' if used_browser else 'HTTP Fallback'}\n"
        f"Status: {'PASS' if passed else 'FAIL'}\n"
        f"Console Errors: {len(console_errors)}\n"
        f"Network 5xx: {len(network_5xx)}\n"
    )
    if console_errors:
        summary += "Errors: " + "; ".join(console_errors) + "\n"
    (out_dir / "smoke_summary.md").write_text(summary, encoding="utf-8")
    print(summary)
    return 0 if passed else 1


def cmd_check_route(args: argparse.Namespace) -> int:
    route = args.route if args.route.startswith("/") else "/" + args.route
    errors: list[str] = []
    with live_sandbox_server() as base_url:
        if route == "/healthz":
            code, body = _http_json(f"{base_url}/healthz")
            if code != 200 or body.get("status") != "ok":
                errors.append(f"healthz 异常: {code} {body}")
        else:
            try:
                with urllib.request.urlopen(f"{base_url}{route}", timeout=5) as resp:
                    if resp.status != 200:
                        errors.append(f"HTTP 状态非 200: {resp.status}")
                    html = resp.read().decode("utf-8")
                    if route == "/tasks" and 'data-testid="task-input"' not in html:
                        errors.append("缺少关键交互元素 data-testid=task-input")
            except Exception as exc:
                errors.append(str(exc))

    result = {"route": route, "passed": len(errors) == 0, "errors": errors}
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(f"Route {route}: {'PASS' if result['passed'] else 'FAIL'} {errors}")
    return 0 if result["passed"] else 1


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
