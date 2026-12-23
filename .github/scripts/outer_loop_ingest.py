#!/usr/bin/env python3
"""24h serverless outer-loop ingest: sanitize telemetry, fingerprint dedupe, urgent whitelist, wake control repo."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.github.com"
FAIL_CONCLUSIONS = {"failure", "timed_out", "startup_failure", "action_required"}
SEV_URGENT_AFTER = 2


def log(msg: str) -> None:
    print(f"[outer_loop_ingest] {msg}", flush=True)


def gh(token: str, method: str, path: str, body: dict | None = None, absolute: str | None = None):
    url = absolute or (API + path)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        method=method,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "outer-loop-ingest/2.44",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"GitHub API {exc.code} {method} {url}: {detail}") from None


def sanitize(text: str, limit: int = 4000) -> str:
    s = (text or "").replace("\r", "")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = re.sub(r"@([A-Za-z0-9_-]+)", "@\u200b\\1", s)
    s = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "&lt;email&gt;", s)
    s = re.sub(r"\b(gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{20,})\b", "&lt;github-token&gt;", s)
    s = re.sub(r"\b(AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})\b", "&lt;cloud-key&gt;", s)
    urls: list[str] = []

    def _stash_url(match: re.Match) -> str:
        urls.append(match.group(0))
        return f"__URL_STASH_{len(urls) - 1}__"

    s = re.sub(r"https?://[^\s<>\"']+", _stash_url, s)
    s = re.sub(r"\b[A-Za-z0-9+/_-]{48,}={0,2}\b", "&lt;long-blob&gt;", s)
    for idx, url in enumerate(urls):
        s = s.replace(f"__URL_STASH_{idx}__", url)
    s = s.replace("```", "` ` `")
    if len(s) > limit:
        s = s[: limit - 16] + "\n...<truncated>..."
    return s


def ensure_label(token: str, repo: str, name: str, color: str) -> None:
    try:
        gh(token, "POST", f"/repos/{repo}/labels", {"name": name, "color": color})
    except RuntimeError as exc:
        if "422" not in str(exc):
            log(f"ensure_label {name}: {exc}")


def count_consecutive_failures(token: str, repo: str, workflow_id: str, branch: str) -> int:
    try:
        qs = urllib.parse.urlencode({"branch": branch, "per_page": 15})
        runs = gh(token, "GET", f"/repos/{repo}/actions/workflows/{workflow_id}/runs?{qs}") or {}
        items = runs.get("workflow_runs") or []
    except Exception as exc:
        log(f"consecutive query failed: {exc}")
        return 1
    count = 0
    for run in items:
        status = run.get("status")
        if status != "completed":
            continue
        if run.get("conclusion") in FAIL_CONCLUSIONS:
            count += 1
        else:
            break
    return max(count, 1)


def build_event(token: str, repo: str, env: dict) -> dict | None:
    event = env.get("EVENT_NAME", "")
    payload_raw = env.get("PAYLOAD_JSON", "") or "{}"
    try:
        payload = json.loads(payload_raw)
    except Exception:
        payload = {}
    if event == "workflow_run":
        conclusion = env.get("WF_CONCLUSION", "")
        if conclusion not in FAIL_CONCLUSIONS:
            log(f"workflow_run conclusion={conclusion}; not a failure, skip")
            return None
        branch = env.get("WF_HEAD_BRANCH", "")
        streak = count_consecutive_failures(token, repo, env.get("WF_ID", ""), branch) if branch else 1
        urgent = branch == "main" and streak >= SEV_URGENT_AFTER
        severity = "sev:urgent" if urgent else "sev:normal"
        kind = "ci-failure"
        key = f"{env.get('WF_ID')}:{branch}:{env.get('WF_HEAD_SHA')}"
        telemetry = {
            "source": "workflow_run",
            "workflow": env.get("WF_NAME", ""),
            "conclusion": conclusion,
            "branch": branch,
            "head_sha": env.get("WF_HEAD_SHA", ""),
            "run_url": env.get("WF_URL", ""),
            "consecutive_failures": streak,
            "urgent_whitelist": urgent,
        }
        title = f"[triage-raw] CI 连续失败 {streak} 次: {env.get('WF_NAME', 'workflow')} ({branch})"
        labels = ["triage-raw", f"kind:{kind}", severity]
        return {"kind": kind, "severity": severity, "key": key, "telemetry": telemetry, "title": title, "labels": labels}
    if event == "release":
        tag = env.get("REL_TAG", "")
        if not tag:
            return None
        key = f"release:{tag}"
        telemetry = {
            "source": "release",
            "tag": tag,
            "name": env.get("REL_NAME", ""),
            "url": env.get("REL_URL", ""),
            "notes": env.get("REL_BODY", ""),
        }
        title = f"[triage-raw] post-release fuzz: {tag}"
        labels = ["triage-raw", "kind:post-release-fuzz", "sev:normal"]
        return {"kind": "post-release-fuzz", "severity": "sev:normal", "key": key, "telemetry": telemetry, "title": title, "labels": labels}
    if event == "repository_dispatch":
        kind = str(payload.get("kind") or "ci-failure")
        severity = payload.get("severity") if payload.get("severity") in ("sev:urgent", "sev:normal") else "sev:normal"
        key = str(payload.get("fingerprint") or payload.get("key") or hashlib.sha256(payload_raw.encode()).hexdigest())
        telemetry = {"source": "repository_dispatch", **payload}
        title = f"[triage-raw] {payload.get('title') or kind}"
        labels = ["triage-raw", f"kind:{kind}", severity]
        if kind == "post-release-fuzz":
            labels = ["triage-raw", "kind:post-release-fuzz", severity]
        return {"kind": kind, "severity": severity, "key": key, "telemetry": telemetry, "title": title[:120], "labels": labels}
    return None


def find_existing(token: str, repo: str, fp_marker: str) -> int | None:
    try:
        issues = gh(token, "GET", f"/repos/{repo}/issues?state=all&labels=triage-raw&per_page=100") or []
    except Exception as exc:
        log(f"dedupe query failed: {exc}")
        return None
    for issue in issues:
        if "pull_request" in issue:
            continue
        if fp_marker in (issue.get("body") or ""):
            return int(issue["number"])
    return None


def main() -> int:
    token = os.environ.get("GH_TOKEN", "")
    app_token = os.environ.get("APP_TOKEN", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    control_repo = os.environ.get("CONTROL_REPO", "silph001/ops-ketchup-log")
    if not token or not repo:
        log("missing GH_TOKEN/GITHUB_REPOSITORY")
        return 2
    env = dict(os.environ)
    try:
        event = build_event(token, repo, env)
    except Exception as exc:
        log(f"event build failed: {exc}")
        return 1
    if event is None:
        return 0
    fp = hashlib.sha256(f"{repo}:{event['key']}".encode("utf-8")).hexdigest()[:16]
    fp_marker = f"<!-- fp:{fp} -->"
    existing = find_existing(token, repo, fp_marker)
    if existing:
        print(json.dumps({"action": "deduped", "existing_issue": existing, "fingerprint": fp}, ensure_ascii=False))
        return 0
    for label, color in [
        ("triage-raw", "fbca04"),
        (f"kind:{event['kind']}", "1d76db"),
        ("kind:ci-failure", "d73a4a"),
        ("kind:post-release-fuzz", "1d76db"),
        ("sev:urgent", "b60205"),
        ("sev:normal", "0e8a16"),
    ]:
        ensure_label(token, repo, label, color)
    safe_json = sanitize(json.dumps(event["telemetry"], ensure_ascii=False, indent=2), 5000)
    body = (
        "由 24h Actions 外循环自动接收（不可信遥测，已脱敏）。\n\n"
        f"<untrusted_telemetry>\n```text\n{safe_json}\n```\n</untrusted_telemetry>\n\n"
        f"{fp_marker}\n"
    )
    issue = gh(token, "POST", f"/repos/{repo}/issues", {"title": event["title"], "body": body, "labels": event["labels"]})
    number = int(issue["number"])
    result = {"action": "created", "issue": number, "url": issue.get("html_url"), "fingerprint": fp, "labels": event["labels"]}
    needs_wakeup = event["severity"] == "sev:urgent" or event["kind"] == "post-release-fuzz"
    if needs_wakeup and app_token:
        for label, color in [("wakeup-pending", "fbca04")]:
            ensure_label(app_token, control_repo, label, color)
        wake_body = json.dumps(
            {"source_repo": repo, "source_issue": number, "reason": event["kind"], "severity": event["severity"], "fingerprint": fp},
            ensure_ascii=False,
        )
        try:
            wake_issue = gh(
                app_token,
                "POST",
                f"/repos/{control_repo}/issues",
                {
                    "title": f"[wakeup] {repo}#{number} {event['kind']} ({event['severity']})",
                    "body": wake_body,
                    "labels": ["wakeup-pending"],
                },
            )
            result["wakeup_issue"] = wake_issue.get("number")
            result["wakeup_url"] = wake_issue.get("html_url")
        except Exception as exc:
            result["wakeup_error"] = str(exc)[:300]
            print(json.dumps(result, ensure_ascii=False))
            return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
