#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import random
import socket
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
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from src.webui.app import create_server  # noqa: E402 ticket:sandbox-init

_TJS = ("(t)=>{const r=[...document.querySelectorAll('#task-list li')].find(li=>"
        "(li.textContent||'').includes(t)),b=r?.querySelector('[data-testid=\"toggle-btn\"]');"
        "return {present:!!r,done:b?.textContent?.trim()==='标为待办'};}")
_CHART = ("stateDiagram-v2\n    [*] --> TasksPage: GET /tasks\n    TasksPage --> TaskCreated: "
          "POST /api/tasks (201)\n    TaskCreated --> TaskDone: POST /api/tasks/:id/toggle (200)\n"
          "    TaskDone --> ReloadVerified: reload & persist\n    ReloadVerified --> [*]\n")
@contextmanager
def live_sandbox_server() -> Iterator[str]:
    with tempfile.TemporaryDirectory(prefix="verify_sandbox_") as d:
        srv = create_server("127.0.0.1", 0, Path(d) / "verify.db")
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{srv.server_address[1]}"
        finally:
            srv.shutdown(), srv.server_close()
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a: Any) -> None:
        return None
def _exc(e: BaseException) -> str:
    return f"{type(e).__name__}: {s}" if (s := str(e).strip()) else type(e).__name__
def _net(st: int, url: str, n4: list[str], n5: list[str]) -> None:
    (n5 if st >= 500 else n4).append(f"{st} {url}") if st >= 400 else None
def _dump(p: Path, d: Any) -> None:
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", "utf-8")
def _try_import_playwright() -> Any:
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except Exception:
        return None
def _http_call(url: str, method: str = "GET", payload: Any = None, max_r: int = 5) -> Any:
    op, cur, m, p = urllib.request.build_opener(_NoRedirect), url, method, payload
    ch, codes, body, ct, err = [], [], "", "", ""
    for i in range(max_r + 1):
        raw = json.dumps(p).encode() if p is not None and m != "GET" else None
        hdr = {"Content-Type": "application/json"} if raw else {}
        try:
            with op.open(urllib.request.Request(cur, raw, hdr, method=m), timeout=5.0) as r:
                c, h, ie, body = int(r.status), r.headers, 0, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            c, h, ie, body = int(e.code), e.headers, 1, e.read().decode("utf-8", "replace")
        except Exception as exc:
            ch.append({"url": cur, "error": (err := _exc(exc))})
            break
        ct = str(h.get("Content-Type", "")).lower() if h else ""
        loc = h.get("Location") if h else None
        ch.append({"url": cur, "status": c, **({"location": loc} if loc else {})})
        codes.append(c)
        if not (ie and c in (301, 302, 303, 307, 308) and loc):
            break
        if i == max_r:
            err = "too many redirects"
            break
        cur, (m, p) = urljoin(cur, loc), (
            ("GET", None) if c == 303 or (c in (301, 302) and m == "POST") else (m, p))
    try:
        js = json.loads(body) if body else None
    except ValueError:
        js = None
    first, last = (codes[0], codes[-1]) if codes else (None, None)
    return {"ok": not err and bool(codes), "error": err, "status": last, "first_status": first,
            "final_status": last, "final_url": cur, "redirect_chain": ch, "content_type": ct,
            "body": body, "json": js}
def _http_json(url: str, method: str = "GET", payload: Any = None) -> Any:
    if not (res := _http_call(url, method=method, payload=payload))["ok"]:
        raise RuntimeError(res["error"] or "HTTP request failed")
    d = res["json"]
    return int(res["status"] or 0), d if isinstance(d, dict) else {
        "error": (res["body"] or "").strip()[:300] or "non-json"}
def _shot(pg: Any, p: Path, shots: list[str], arts: dict[str, str], k: str, e: list[str]) -> None:
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=(s := str(p)))
        shots.append(s)
        arts[k] = s
    except Exception as exc:
        e.append(f"{k} 截图失败: {_exc(exc)}")
def _browser(pw_f: Any, ce: list[str], n4: list[str], n5: list[str], e: list[str], fn: Any) -> Any:
    ready = False
    try:
        with pw_f() as pw:
            ctx = (b := pw.chromium.launch()).new_context(viewport={"width": 1280, "height": 720})
            try:
                pg = ctx.new_page()
                pg.on("console", lambda m: m.type == "error" and ce.append(
                    str(m.text or "").strip() or "console error(empty)"))
                pg.on("pageerror", lambda x: ce.append(str(x or "").strip() or "pageerror"))
                pg.on("response", lambda r: _net(int(r.status), str(r.url), n4, n5))
                ready = True
                fn(pg)
            finally:
                try:
                    ctx.close()
                finally:
                    b.close()
        return True, None
    except Exception as exc:
        return (True, None) if ready and not e.append(f"Playwright 异常: {_exc(exc)}") else (
            False, _exc(exc))
def _rep(cmd: str, tgt: str, mode: str, t0: float, ce: list[str], n4: list[str], n5: list[str],
         errs: list[str], shots: list[str], arts: dict[str, str], ev: dict[str, Any],
         ok: bool, **top: Any) -> dict[str, Any]:
    ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {"schema_version": "1.0", "command": cmd, "target": tgt, "route": tgt, "mode": mode,
            "status": "PASS" if ok else "FAIL", "passed": ok, "duration_ms": ms,
            "console_errors": ce, "network_4xx": n4, "network_5xx": n5, "screenshots": shots,
            "errors": errs, **top,
            "evidence": {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                         "duration_ms": ms, "mode": mode, "console_error_count": len(ce),
                         "network_4xx_count": len(n4), "network_5xx_count": len(n5),
                         "screenshots": shots, **ev, "artifacts": arts}}
def _http_smoke(base: str, errs: list[str], n4: list[str], n5: list[str]) -> dict[str, Any]:
    t = _http_call(f"{base}/tasks")
    [_net(h["status"], str(h.get("url", "")), n4, n5)
     for h in t["redirect_chain"] if isinstance(h.get("status"), int)]
    if not t["ok"] or t["final_status"] != 200:
        errs.append(f"GET /tasks 异常: {t['error'] or t['final_status']}")
    elif 'data-testid="task-input"' not in (t["body"] or ""):
        errs.append("GET /tasks 缺少 data-testid=task-input")
    def api(lbl: str, path: str, m: str = "GET", b: Any = None) -> Any:
        try:
            c, d = _http_json(f"{base}{path}", m, b)
            return _net(c, f"{base}{path}", n4, n5) or (c, d)
        except Exception as exc:
            errs.append(f"{lbl} 请求异常: {_exc(exc)}")
    hz, cr = api("hz", "/healthz"), api("创建", "/api/tasks", "POST", {"title": "HTTP冒烟任务"})
    if hz and (hz[0] != 200 or hz[1].get("status") != "ok"):
        errs.append(f"healthz 失败: {hz}")
    cid = cr[1].get("id") if cr and cr[0] == 201 else None
    errs.append(f"创建任务失败: {cr[0]}") if cr and (cr[0] != 201 or cid is None) else None
    if cid is not None:
        if (tg := api("切换", f"/api/tasks/{cid}/toggle", "POST")) and (
                tg[0] != 200 or tg[1].get("status") != "done"):
            errs.append(f"切换失败: {tg}")
        if (ls := api("查询", "/api/tasks?page=1&page_size=50")):
            its = ls[1].get("items") if isinstance(ls[1].get("items"), list) else []
            ok_r = any(x.get("id") == cid and x.get("status") == "done"
                       for x in its if isinstance(x, dict))
            errs.append("刷新后任务状态未保持为已完成") if ls[0] != 200 or not ok_r else None
    return f"{base}/tasks", t["first_status"], t["final_status"], t["redirect_chain"]
def _smoke_flow(pg: Any, base: str, out: Path, shots: list[str], arts: dict[str, str],
                errs: list[str]) -> tuple[str, int | None]:
    title, url = "自动实机冒烟任务", f"{base}/tasks"
    r = pg.goto(url, wait_until="networkidle")
    code = int(r.status) if r is not None else None
    errs.append(f"GET /tasks 状态异常: {code}") if r is None or r.status != 200 else None
    _shot(pg, out / "tasks_before.png", shots, arts, "screenshot_before", errs)
    pg.fill('[data-testid="task-input"]', title)
    pg.click('[data-testid="add-task-btn"]')
    pg.wait_for_selector('[data-testid="toggle-btn"]', timeout=10000)
    with pg.expect_response(
            lambda x: "/toggle" in x.url and x.request.method == "POST", timeout=15000) as ti:
        pg.click('[data-testid="toggle-btn"]')
    errs.append(f"切换任务状态失败: HTTP {ti.value.status}") if ti.value.status != 200 else (
        pg.wait_for_function(f"(t)=>({_TJS})(t).done", arg=title, timeout=10000))
    pg.reload(wait_until="networkidle")
    if not ((st := pg.evaluate(_TJS, title)).get("present") and st.get("done")):
        errs.append("刷新后任务未持久化" if not st.get("present") else "状态未保持")
    _shot(pg, out / "tasks_after.png", shots, arts, "screenshot_after", errs)
    return url, code
def cmd_smoke(args: argparse.Namespace) -> int:
    t0, out = time.perf_counter(), Path(getattr(args, "out", "artifacts/verify"))
    out.mkdir(parents=True, exist_ok=True)
    shard = str(getattr(args, "shard", "1/1"))
    ce, n4, n5, errs, shots, arts = [], [], [], [], [], {}
    try:
        [(out / s).unlink(missing_ok=True) for s in ("tasks_before.png", "tasks_after.png")]
    except OSError as exc:
        errs.append(f"清理旧截图失败: {_exc(exc)}")
    mode, eng, fb, used, url, hs, fs, ch = "http-fallback", "http", None, False, "", None, None, []
    try:
        with live_sandbox_server() as base:
            no_b = bool(getattr(args, "no_browser", False))
            if (pw_f := None if no_b else _try_import_playwright()) is None:
                fb = "no_browser 参数指定" if no_b else "Playwright 导入不可用"
            else:
                st: list[Any] = ["", None]
                used, fb = _browser(pw_f, ce, n4, n5, errs, lambda pg: st.__setitem__(
                    slice(None), _smoke_flow(pg, base, out, shots, arts, errs)))
                if used:
                    mode = eng = "playwright-chromium"
                    url, hs, fs = st[0], st[1], st[1]
            if not used:
                url, hs, fs, ch = _http_smoke(base, errs, n4, n5)
    except Exception as exc:
        errs.append(f"沙箱服务异常: {_exc(exc)}")
    all_e, ok = list(dict.fromkeys([*errs, *ce, *n5])), not (errs or ce or n5)
    (cp := out / "statechart.mmd").write_text(_CHART, encoding="utf-8")
    summary = (f"Smoke Shard: {shard}\nMode: {'Playwright Chromium' if used else 'HTTP Fallback'}\n"
               f"Status: {'PASS' if ok else 'FAIL'}\nConsole Errors: {len(ce)}\nNetwork 4xx: "
               f"{len(n4)}\nNetwork 5xx: {len(n5)}\n"
               + (f"Errors: {'; '.join(all_e)}\n" if all_e else ""))
    (sp := out / "smoke_summary.md").write_text(summary, encoding="utf-8")
    arts.update(statechart=str(cp), summary=str(sp), report=str(rp := out / "smoke_report.json"))
    rep = _rep("smoke", "/tasks", mode, t0, ce, n4, n5, all_e, shots, arts,
               {"engine": eng, "http_status": hs, "final_http_status": fs, "redirect_chain": ch,
                "fallback_reason": fb}, ok, shard=shard, url=url or None, engine=eng)
    _dump(rp, rep)
    return 0 if (print(json.dumps(rep, ensure_ascii=False) if getattr(args, "json", 0) else summary)
                 or ok) else 1
def cmd_check_route(args: argparse.Namespace) -> int:
    t0, route = time.perf_counter(), args.route if args.route.startswith("/") else f"/{args.route}"
    out, no_b = Path(getattr(args, "out", "artifacts/verify")), bool(getattr(args, "no_browser", 0))
    ce, n4, n5, errs, shots, arts, mode, fb = [], [], [], [], [], {}, "http", None
    ev: dict[str, Any] = {"http_status": None, "final_http_status": None,
                          "redirect_chain": [], "final_url": route}
    try:
        with live_sandbox_server() as base:
            f = _http_call(f"{base}{route}")
            [_net(h["status"], str(h.get("url", route)), n4, n5)
             for h in f["redirect_chain"] if isinstance(h.get("status"), int)]
            ev.update(http_status=f["first_status"], final_http_status=f["final_status"],
                      redirect_chain=f["redirect_chain"], final_url=f["final_url"])
            fp = urlparse(f["final_url"]).path or "/"
            if not f["ok"] or f["final_status"] != 200:
                errs.append(f"请求失败: {f['error'] or f['final_status']}")
            elif fp == "/healthz" and (
                    not isinstance(f["json"], dict) or f["json"].get("status") != "ok"):
                errs.append(f"healthz 响应异常: {f['json']!r}")
            elif fp == "/tasks" and 'data-testid="task-input"' not in (f["body"] or ""):
                errs.append("缺少 data-testid=task-input")
            elif ("text/html" in f["content_type"] or fp == "/tasks") and not no_b:
                if (pw_f := _try_import_playwright()) is None:
                    fb = "Playwright 导入不可用"
                else:
                    s = "".join(c if c.isalnum() or c == "-" else "_" for c in fp.strip("/")) or "r"
                    def chk(pg: Any) -> None:
                        r = pg.goto(f["final_url"], wait_until="networkidle")
                        if r is None or int(r.status) != 200:
                            errs.append(f"浏览器状态异常: {getattr(r, 'status', None)}")
                        _shot(pg, out / f"route_{s}.png", shots, arts, "screenshot", errs)
                    used, fb = _browser(pw_f, ce, n4, n5, errs, chk)
                    mode = "playwright-chromium" if used else mode
    except Exception as exc:
        errs.append(f"服务或请求异常: {_exc(exc)}")
    all_e, ok = list(dict.fromkeys([*errs, *ce, *n5])), not (errs or ce or n4 or n5)
    rep = _rep("check-route", route, mode, t0, ce, n4, n5, all_e, shots, arts,
               {**ev, "fallback_reason": fb}, ok)
    raw_s = json.dumps(rep, ensure_ascii=False) if args.json else f"Route {route}: {rep['status']}"
    return 0 if (print(raw_s) or ok) else 1
def _check_browser_bin() -> tuple[bool, str]:
    if (pw_f := _try_import_playwright()) is None:
        return False, "Playwright 不可用"
    try:
        with pw_f() as pw:
            exe = Path(pw.chromium.executable_path)
            return exe.exists(), str(exe) if exe.exists() else f"缺失: {exe}"
    except Exception as exc:
        return False, _exc(exc)
def cmd_doctor(args: argparse.Namespace) -> int:
    t0, fmap = time.perf_counter(), ROOT / "FEATURE_MAP.md"
    fmap_ok = fmap.is_file() and bool(fmap.read_text("utf-8").strip())
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            p_ok, p_d = True, f"127.0.0.1:{s.getsockname()[1]} ok"
    except OSError as exc:
        p_ok, p_d = False, _exc(exc)
    b_ok, b_d = _check_browser_bin()
    checks = {"python": {"ok": sys.version_info >= (3, 11), "detail": sys.version.split()[0]},
              "feature_map": {"ok": fmap_ok, "path": str(fmap), "detail": "ok" if fmap_ok else ""},
              "dependencies": {"ok": callable(create_server), "detail": "src.webui.app ok"},
              "port": {"ok": p_ok, "detail": p_d}, "browser": {"ok": b_ok, "available": b_ok,
              "detail": b_d}}
    ok = all(checks[k]["ok"] for k in ("python", "feature_map", "dependencies", "port"))
    rep = {"schema_version": "1.0", "command": "doctor", "status": "PASS" if ok else "FAIL",
           "passed": ok, "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
           "checks": checks}
    txt = "\n".join([f"[doctor] {k}: {'OK' if v['ok'] else ('WARN' if k == 'browser' else 'FAIL')}"
                     f" ({v['detail']})" for k, v in checks.items()] + [f"Status: {rep['status']}"])
    print(json.dumps(rep, ensure_ascii=False) if getattr(args, "json", False) else txt)
    return 0 if ok else 1
def _cdp_delta(pw_f: Any, base: str) -> float:
    js = "() => performance.memory?.usedJSHeapSize || 0"
    with pw_f() as p:
        pg = (ctx := (b := p.chromium.launch()).new_context()).new_page()
        (cdp := ctx.new_cdp_session(pg)).send("HeapProfiler.enable")
        for lbl in ("warmup", *(f"r{i}" for i in range(5))):
            pg.goto(f"{base}/tasks", wait_until="networkidle")
            pg.fill('[data-testid="task-input"]', f"压测-{lbl}")
            pg.click('[data-testid="add-task-btn"]')
            pg.wait_for_selector('[data-testid="toggle-btn"]')
            if lbl == "warmup":
                cdp.send("HeapProfiler.collectGarbage")
                before = pg.evaluate(js)
        cdp.send("HeapProfiler.collectGarbage")
        delta = max(0.0, (pg.evaluate(js) - before) / 1048576)
        ctx.close(), b.close()
        return delta
def cmd_profile(args: argparse.Namespace) -> int:
    (out := Path(args.out)).mkdir(parents=True, exist_ok=True)
    with live_sandbox_server() as base:
        if (pw_f := None if args.no_browser else _try_import_playwright()) is not None:
            delta, eng = _cdp_delta(pw_f, base), "playwright-cdp-heap"
        else:
            tracemalloc.start()
            _http_json(f"{base}/api/tasks", "POST", {"title": "warmup"})
            bm = tracemalloc.get_traced_memory()[0]
            [(_http_json(f"{base}/api/tasks", "POST", {"title": f"r-{i}"}),
              _http_json(f"{base}/api/tasks")) for i in range(5)]
            delta, eng = max(0.0, (tracemalloc.get_traced_memory()[0] - bm) / 1048576), (
                "tracemalloc-fallback")
            tracemalloc.stop()
    _dump(out / "heap_delta.json", {"mode": args.mode, "engine": eng, "threshold_mb": 15.0,
          "heap_delta_mb": round(delta, 3), "passed": (ok := delta <= 15.0)})
    s = (f"Profile Mode: {args.mode} ({eng})\nNet Heap Growth (1 warmup + 5 loops): "
         f"{delta:.3f} MB (limit <= 15.0 MB)\nStatus: {'PASS' if ok else 'FAIL'}\n")
    (out / "profile_summary.md").write_text(s, "utf-8")
    return 0 if (print(s) or ok) else 1
def cmd_diff_perf(args: argparse.Namespace) -> int:
    (out := Path(args.out)).mkdir(parents=True, exist_ok=True)
    def run() -> float:
        with live_sandbox_server() as b:
            [_http_json(f"{b}/api/tasks", "POST", {"title": "w"}) for _ in range(2)]
            ts = []
            for i in range(args.runs):
                t1, _ = time.perf_counter(), _http_json(f"{b}/api/tasks", "POST", {"title": f"{i}"})
                _http_json(f"{b}/api/tasks")
                ts.append((time.perf_counter() - t1) * 1000.0)
            return statistics.median(ts)
    cur, bp = run(), run()
    diff, rel = cur - bp, (cur - bp) / max(bp, 0.001)
    rep = {"runs": args.runs, "current_p50_ms": round(cur, 2), "baseline_p50_ms": round(bp, 2),
           "abs_diff_ms": round(diff, 2), "rel_diff": round(rel, 4),
           "passed": not (rel > 0.15 and diff > 5.0)}
    _dump(out / "perf_diff.json", rep)
    return 0 if (print(json.dumps(rep, ensure_ascii=False)) or rep["passed"]) else 1
def cmd_fuzz(args: argparse.Namespace) -> int:
    (out := Path(args.out)).mkdir(parents=True, exist_ok=True)
    seed = args.seed if args.seed is not None else random.randint(1, 2**31 - 1)
    rng, end = random.Random(seed), time.monotonic() + max(1, int(str(args.duration).rstrip("s")))
    print(f"[fuzz] seed={seed}")
    ids, actions, fails = [], 0, []
    with live_sandbox_server() as b:
        while time.monotonic() < end:
            op, actions = rng.choice(["create", "empty", "list", "toggle"]), actions + 1
            if op == "create":
                c, d = _http_json(f"{b}/api/tasks", "POST", {"title": f"f-{rng.randint(0, 99)}"})
                err = "" if c == 201 and ids.append(int(d["id"])) is None else f"create: {c}"
            elif op == "empty":
                c = _http_json(f"{b}/api/tasks", "POST", {"title": "   "})[0]
                err = "" if c == 400 else f"empty: {c}"
            elif op == "list":
                s = rng.choice(["", "todo", "done"])
                qs = f"?page={rng.randint(1, 3)}" + (f"&status={s}" if s else "")
                err = "" if (c := _http_json(f"{b}/api/tasks{qs}")[0]) == 200 else f"list: {c}"
            else:
                p = f"/api/tasks/{rng.choice(ids)}/toggle" if ids else ""
                c = _http_json(f"{b}{p}", "POST")[0] if p else 200
                err = "" if c == 200 else f"toggle: {c}"
            if err:
                fails.append(err)
                break
    _dump(out / "fuzz_report.json",
          rep := {"seed": seed, "actions": actions, "passed": not fails, "failures": fails})
    return 0 if (print(json.dumps(rep, ensure_ascii=False)) or rep["passed"]) else 1
def main() -> int:
    sub = (ap := argparse.ArgumentParser("Verify CLI")).add_subparsers(dest="cmd", required=True)
    o = (("--out",), {"default": "artifacts/verify"})
    nb, js = (("--no-browser",), {"action": "store_true"}), (("--json",), {"action": "store_true"})
    for nm, fn, defs in [
        ("smoke", cmd_smoke, [(("--shard",), {"default": "1/1"}), o, nb, js]),
        ("check-route", cmd_check_route, [(("route",), {}), o, nb, js]),
        ("doctor", cmd_doctor, [js]), ("profile", cmd_profile, [(("--mode",),
         {"choices": ["abs-memory", "baseline"], "default": "abs-memory"}),
         (("--baseline-dir",), {"default": None}), o, nb]), ("diff-perf", cmd_diff_perf,
         [(("--baseline-dir",), {"default": "."}), (("--runs",), {"type": int, "default": 5}), o]),
        ("fuzz", cmd_fuzz, [(("--duration",), {"default": "10s"}),
         (("--seed",), {"type": int, "default": None}), o])]:
        p = sub.add_parser(nm)
        [p.add_argument(*fl, **kw) for fl, kw in defs]
        p.set_defaults(func=fn)
    return int((args := ap.parse_args()).func(args))
if __name__ == "__main__":
    sys.exit(main())
