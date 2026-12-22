#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SELF_PROTECTED_PATTERNS = [
    "scripts/**",
    ".agents/**",
    ".claude/**",
    ".github/**",
    "AGENTS.md",
    "CLAUDE.md",
    ".one_way_door.json",
    "uv.lock",
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "Cargo.toml",
    "Cargo.lock",
    "go.mod",
    "go.sum",
    "Dockerfile*",
    "Makefile",
    "pytest.ini",
    "conftest.py",
    "playwright.config.*",
    "tsconfig.json",
    "eslint.config.*",
    "ruff.toml",
    ".pre-commit-config.yaml",
    ".env*",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "max_diff_lines": 400,
    "max_diff_files": 12,
    "high_risk_paths": [
        "migrations/**",
        "**/auth/**",
        "**/billing/**",
        "**/payment/**",
        "infra/**",
        "*.sql",
    ],
}


def _safe_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    cmd = [
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.pager=cat",
        *args,
    ]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)


def _match_glob(path: str, pattern: str) -> bool:
    norm_path = path.replace("\\", "/")
    if pattern.startswith("**/") and pattern.endswith("/**"):
        mid = pattern[3:-3]
        return f"/{mid}/" in f"/{norm_path}/"
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return norm_path == prefix or norm_path.startswith(prefix + "/")
    return fnmatch.fnmatch(norm_path, pattern)


def _git_show_optional(ref_path: str) -> str | None:
    proc = _safe_git(["show", ref_path])
    if proc.returncode != 0:
        return None
    return proc.stdout


def _load_config(config_ref: str | None) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    raw: str | None = None
    if config_ref:
        raw = _git_show_optional(config_ref)
    if raw is None and Path(".one_way_door.json").exists():
        raw = Path(".one_way_door.json").read_text(encoding="utf-8")
    if raw:
        loaded = json.loads(raw)
        if isinstance(loaded, dict):
            cfg.update(loaded)
    return cfg


def _extract_feature_map_invariants(md_text: str) -> tuple[set[str], set[str]]:
    headings: set[str] = set()
    invariants: set[str] = set()
    in_inv = False
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            headings.add(line)
            in_inv = False
            continue
        if "红线不变量" in line:
            in_inv = True
            continue
        if in_inv:
            if line.startswith("- **") and "红线不变量" not in line:
                in_inv = False
            elif line.startswith("- ") or line.startswith("* "):
                invariants.add(line)
    return headings, invariants


def _check_baseline_semantic(base_ref: str) -> str | None:
    base_raw = _git_show_optional(f"{base_ref}:.arch_lint_baseline.json")
    head_raw = _git_show_optional("HEAD:.arch_lint_baseline.json")
    if base_raw is None and head_raw is None:
        return None
    base_list = json.loads(base_raw) if base_raw else []
    head_list = json.loads(head_raw) if head_raw else []
    s_base = {
        item["fingerprint"]
        for item in base_list
        if isinstance(item, dict) and "fingerprint" in item
    }
    s_head = {
        item["fingerprint"]
        for item in head_list
        if isinstance(item, dict) and "fingerprint" in item
    }
    if not s_head.issubset(s_base):
        added = sorted(s_head - s_base)
        return f".arch_lint_baseline.json 新增或篡改了存量违规指纹: {added[:5]}"
    return None


def _check_feature_map_semantic(base_ref: str) -> str | None:
    base_raw = _git_show_optional(f"{base_ref}:FEATURE_MAP.md")
    head_raw = _git_show_optional("HEAD:FEATURE_MAP.md")
    if base_raw is None:
        return None
    if head_raw is None:
        return "FEATURE_MAP.md 被删除"
    base_h, base_inv = _extract_feature_map_invariants(base_raw)
    head_h, head_inv = _extract_feature_map_invariants(head_raw)
    missing_h = sorted(base_h - head_h)
    missing_inv = sorted(base_inv - head_inv)
    if missing_h or missing_inv:
        return (
            "FEATURE_MAP.md 修改或删除了既有路由标题/红线不变量: "
            f"headings={missing_h}, invariants={missing_inv}"
        )
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Trusted Base One-Way-Door Guard (Pure Stdlib)")
    parser.add_argument("--base", required=True, help="基准引用，例如 origin/main")
    parser.add_argument("--config-ref", default=None, help="例如 origin/main:.one_way_door.json")
    parser.add_argument("--out", default=None, help="输出 JSON 报告路径")
    args = parser.parse_args()

    cfg = _load_config(args.config_ref)
    diff_range = f"{args.base}...HEAD"

    name_proc = _safe_git(["diff", "--name-only", diff_range])
    if name_proc.returncode != 0:
        print(f"[owd_guard] git diff failed: {name_proc.stderr}", file=sys.stderr)
        return 1
    changed_files = [line.strip() for line in name_proc.stdout.splitlines() if line.strip()]

    numstat_proc = _safe_git(["diff", "--numstat", diff_range])
    if numstat_proc.returncode != 0:
        print(f"[owd_guard] git diff --numstat failed: {numstat_proc.stderr}", file=sys.stderr)
        return 1

    total_lines = 0
    for line in numstat_proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            for part in parts[:2]:
                if part.isdigit():
                    total_lines += int(part)

    reasons: list[str] = []
    high_risk_patterns = list(cfg.get("high_risk_paths", []))

    for path in changed_files:
        if path == ".arch_lint_baseline.json":
            err = _check_baseline_semantic(args.base)
            if err:
                reasons.append(err)
            continue
        if path == "FEATURE_MAP.md":
            err = _check_feature_map_semantic(args.base)
            if err:
                reasons.append(err)
            continue
        for pat in SELF_PROTECTED_PATTERNS:
            if _match_glob(path, pat):
                reasons.append(f"命中自保护红线文件: {path} (pattern={pat})")
                break
        for pat in high_risk_patterns:
            if _match_glob(path, pat):
                reasons.append(f"命中项目高危路径: {path} (pattern={pat})")
                break

    max_files = int(cfg.get("max_diff_files", 12))
    max_lines = int(cfg.get("max_diff_lines", 400))
    if len(changed_files) > max_files:
        reasons.append(f"改动文件数 {len(changed_files)} 超过上限 {max_files}")
    if total_lines > max_lines:
        reasons.append(f"总改动行数 {total_lines} 超过上限 {max_lines}")

    decision = "ONE_WAY_DOOR" if reasons else "TWO_WAY_DOOR"
    report = {
        "decision": decision,
        "base": args.base,
        "changed_files_count": len(changed_files),
        "total_diff_lines": total_lines,
        "changed_files": changed_files,
        "reasons": reasons,
    }
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    print(json.dumps(report, ensure_ascii=False))
    return 2 if reasons else 0


if __name__ == "__main__":
    sys.exit(main())

# tamper probe line
