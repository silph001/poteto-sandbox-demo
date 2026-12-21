#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
JOURNAL_FILE = ROOT / ".local_session_journal.jsonl"
SAFE_SESSION_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
DANGEROUS_CMD_PATTERNS = [
    r"git\s+push\s+.*--force",
    r"rm\s+-rf\s+/",
    r"\.env($|\s|/)",
]


def _sanitize_session_id(raw: str) -> str:
    if SAFE_SESSION_RE.fullmatch(raw):
        return raw
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _append_journal(stage: str, protocol: str, status: str, detail: str) -> None:
    record = {
        "event_id": str(uuid.uuid4()),
        "ts": datetime.now(timezone.utc).isoformat(),
        "protocol": protocol,
        "stage": stage,
        "status": status,
        "detail": detail[:500],
    }
    with JOURNAL_FILE.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_stdin_json() -> dict[str, Any]:
    try:
        raw = sys.stdin.read().strip()
        return json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {}


def _emit_block(protocol: str, reason: str) -> int:
    if protocol == "antigravity":
        print(json.dumps({"decision": "block", "reason": reason}, ensure_ascii=False))
        return 0
    print(reason, file=sys.stderr)
    return 2


def handle_pre(protocol: str, payload: dict[str, Any]) -> int:
    cmd_text = json.dumps(payload, ensure_ascii=False)
    for pat in DANGEROUS_CMD_PATTERNS:
        if re.search(pat, cmd_text):
            _append_journal("pre", protocol, "blocked", f"Blocked dangerous pattern: {pat}")
            return _emit_block(protocol, f"PreToolUse 安全拦截：命中危险命令模式 {pat}")
    return 0


def handle_post(protocol: str) -> int:
    proc = subprocess.run(
        [sys.executable, "scripts/gate.py", "--fast"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        tail = (proc.stdout + "\n" + proc.stderr)[-600:]
        _append_journal("post", protocol, "fast_gate_failed", tail)
        return _emit_block(protocol, f"PostToolUse 快速门禁失败，请立即修复：\n{tail}")
    return 0


def handle_stop(protocol: str, payload: dict[str, Any]) -> int:
    raw_sid = str(payload.get("session_id", "default"))
    safe_sid = _sanitize_session_id(raw_sid)
    stop_hook_active = bool(payload.get("stop_hook_active", False))
    state_file = Path(tempfile.gettempdir()) / f"hook_stop_{safe_sid}.json"

    count = 0
    if state_file.exists():
        try:
            count = int(json.loads(state_file.read_text(encoding="utf-8")).get("count", 0))
        except Exception:
            count = 0

    if stop_hook_active and count >= 3:
        state_file.unlink(missing_ok=True)
        return 0

    proc = subprocess.run(
        [sys.executable, "scripts/gate.py", "--all"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        state_file.unlink(missing_ok=True)
        return 0

    count += 1
    tail = (proc.stdout + "\n" + proc.stderr)[-600:]
    _append_journal("stop", protocol, f"failed_attempt_{count}", tail)

    if count >= 3:
        state_file.unlink(missing_ok=True)
        return 0

    state_file.write_text(json.dumps({"count": count}), encoding="utf-8")
    return _emit_block(protocol, f"Stop 门禁失败（第 {count}/3 次），请修复后再结束：\n{tail}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Cross-Platform Unified Hook Gate (V2.44)")
    parser.add_argument("--protocol", choices=["antigravity", "claude"], required=True)
    parser.add_argument("--stage", choices=["pre", "post", "stop"], required=True)
    args = parser.parse_args()

    payload = _read_stdin_json()
    if args.stage == "pre":
        return handle_pre(args.protocol, payload)
    if args.stage == "post":
        return handle_post(args.protocol)
    return handle_stop(args.protocol, payload)


if __name__ == "__main__":
    sys.exit(main())
