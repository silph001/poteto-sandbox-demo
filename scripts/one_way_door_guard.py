#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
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

TIER1_IRREVERSIBLE_PATTERNS = [
    ".github/workflows/**",
    ".one_way_door.json",
    "scripts/one_way_door_guard.py",
    "config/governance.lock.json",
    "auth.py",
    "auth/**",
    "**/auth/**",
    "**/auth.py",
    "**/secrets/**",
    "**/secret/**",
    "*secret*",
    "**/*secret*",
    "*credential*",
    "**/*credential*",
    "**/keys/**",
    "**/id_rsa*",
    "**/id_ed25519*",
    "*.pem",
    "**/*.pem",
    "*.key",
    "**/*.key",
    ".env*",
    "**/.env*",
    "migrations/**",
    "**/migrations/**",
    "*.sql",
    "**/*.sql",
    "infra/**",
    "**/billing/**",
    "**/payment/**",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "max_diff_lines": 400,
    "max_diff_files": 12,
    "diff_line_exclude_paths": [],
    "high_risk_paths": [
        "migrations/**",
        "**/auth/**",
        "**/billing/**",
        "**/payment/**",
        "infra/**",
        "*.sql",
    ],
    "tier1_irreversible_paths": TIER1_IRREVERSIBLE_PATTERNS,
}

ATTESTATION_ANCHOR = "OWD_AI_ATTESTATION_V1"
ATTESTATION_RE = re.compile(r"<!--\s*OWD_AI_ATTESTATION_V1\s+([\s\S]*?)\s*-->")
REVERT_SUBJECT_RE = re.compile(r'^Revert ".+"(?: \(#\d+\))?$')
REVERT_BODY_RE = re.compile(r"(?m)^This reverts commit ([0-9a-fA-F]{7,40})\.[ \t]*$")
SIGNATURE_RE = re.compile(r"[0-9a-fA-F]{64}")


def _safe_git_bytes(args: list[str]) -> subprocess.CompletedProcess[bytes]:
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
    return subprocess.run(cmd, capture_output=True, env=env, check=False)


def _safe_git(args: list[str]) -> subprocess.CompletedProcess[str]:
    proc = _safe_git_bytes(args)
    return subprocess.CompletedProcess(
        args=proc.args,
        returncode=proc.returncode,
        stdout=proc.stdout.decode("utf-8", errors="surrogateescape"),
        stderr=proc.stderr.decode("utf-8", errors="surrogateescape"),
    )


def _match_glob(path: str, pattern: str) -> bool:
    norm_path = path.replace("\\", "/")
    if pattern.startswith("**/") and pattern.endswith("/**"):
        mid = pattern[3:-3]
        return f"/{mid}/" in f"/{norm_path}/"
    if pattern.endswith("/**"):
        prefix = pattern[:-3]
        return norm_path == prefix or norm_path.startswith(prefix + "/")
    return fnmatch.fnmatch(norm_path, pattern)


def _match_exclude_glob(path: str, pattern: str) -> bool:
    """Strict POSIX directory-prefix matching for diff_line_exclude_paths."""
    if not pattern or not path:
        return False
    if pattern.startswith("**/") and pattern.endswith("/**"):
        mid = pattern[3:-3].strip("/")
        if not mid:
            return False
        return f"/{mid}/" in f"/{path}"
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        if not prefix:
            return False
        return path.startswith(prefix + "/")
    return fnmatch.fnmatchcase(path, pattern)


def _is_excluded_diff_path(path: str, exclude_patterns: list[str]) -> bool:
    return any(_match_exclude_glob(path, pattern) for pattern in exclude_patterns)


def _count_diff_lines(diff_range: str, exclude_patterns: list[str]) -> tuple[int, int, str | None]:
    """Count added+deleted lines from git diff --numstat -z with conservative cross-boundary protection."""
    proc = _safe_git_bytes(["diff", "--numstat", "-z", "-M", "-C", diff_range])
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace")
        return 0, 0, f"git diff --numstat failed: {err}"

    tokens = proc.stdout.split(b"\0")
    total_lines = 0
    excluded_lines = 0
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry:
            continue
        parts = entry.split(b"\t", 2)
        if len(parts) < 3:
            continue
        added_b, deleted_b, path_b = parts
        entry_lines = 0
        if added_b.isdigit():
            entry_lines += int(added_b)
        if deleted_b.isdigit():
            entry_lines += int(deleted_b)

        if path_b == b"":
            # Rename or copy entry: <added>\t<deleted>\t\0<old_path>\0<new_path>\0
            if idx + 1 >= len(tokens):
                total_lines += entry_lines
                break
            old_path = tokens[idx].decode("utf-8", errors="surrogateescape")
            new_path = tokens[idx + 1].decode("utf-8", errors="surrogateescape")
            idx += 2
            old_excluded = _is_excluded_diff_path(old_path, exclude_patterns)
            new_excluded = _is_excluded_diff_path(new_path, exclude_patterns)
            if exclude_patterns and old_excluded and new_excluded:
                excluded_lines += entry_lines
            else:
                total_lines += entry_lines
        else:
            path = path_b.decode("utf-8", errors="surrogateescape")
            if exclude_patterns and _is_excluded_diff_path(path, exclude_patterns):
                excluded_lines += entry_lines
            else:
                total_lines += entry_lines

    return total_lines, excluded_lines, None


def _matches_any(path: str, patterns: list[str]) -> str | None:
    for pattern in patterns:
        if _match_glob(path, pattern):
            return pattern
    return None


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


def _resolve_commit(ref: str) -> str | None:
    proc = _safe_git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _is_ancestor(ancestor: str, descendant: str) -> bool:
    proc = _safe_git(["merge-base", "--is-ancestor", ancestor, descendant])
    return proc.returncode == 0


def _raw_tree_changes(commit: str) -> dict[str, tuple[str, str, str, str]] | None:
    proc = _safe_git(
        ["diff-tree", "-r", "--no-commit-id", "--no-renames", "--raw", "-z", f"{commit}^", commit]
    )
    if proc.returncode != 0:
        return None
    entries = proc.stdout.split("\0")
    changes: dict[str, tuple[str, str, str, str]] = {}
    idx = 0
    while idx + 1 < len(entries):
        header = entries[idx]
        path = entries[idx + 1]
        idx += 2
        if not header.startswith(":"):
            continue
        parts = header[1:].split(" ")
        if len(parts) < 5:
            return None
        old_mode, new_mode, old_blob, new_blob = parts[0], parts[1], parts[2], parts[3]
        changes[path] = (old_mode, new_mode, old_blob, new_blob)
    return changes


def _detect_clean_revert(
    base_ref: str, changed_files: list[str], tier1_patterns: list[str]
) -> bool:
    if any(_matches_any(path, tier1_patterns) for path in changed_files):
        return False
    count_proc = _safe_git(["rev-list", "--count", f"{base_ref}..HEAD"])
    if count_proc.returncode != 0 or count_proc.stdout.strip() != "1":
        return False
    sha_proc = _safe_git(["rev-parse", "HEAD"])
    range_proc = _safe_git(["rev-list", "-n", "1", f"{base_ref}..HEAD"])
    if sha_proc.returncode != 0 or range_proc.returncode != 0:
        return False
    revert_sha = sha_proc.stdout.strip()
    if not revert_sha or revert_sha != range_proc.stdout.strip():
        return False
    parents_proc = _safe_git(["show", "-s", "--format=%P", revert_sha])
    if parents_proc.returncode != 0:
        return False
    parents = parents_proc.stdout.strip().split()
    if len(parents) != 1 or not _is_ancestor(parents[0], base_ref):
        return False
    msg_proc = _safe_git(["show", "-s", "--format=%B", revert_sha])
    if msg_proc.returncode != 0:
        return False
    message = msg_proc.stdout
    lines = message.splitlines()
    if not lines or not REVERT_SUBJECT_RE.match(lines[0].strip()):
        return False
    match = REVERT_BODY_RE.search(message)
    if not match:
        return False
    original = _resolve_commit(match.group(1))
    if original is None or original == revert_sha or not _is_ancestor(original, base_ref):
        return False
    orig_parents_proc = _safe_git(["show", "-s", "--format=%P", original])
    if orig_parents_proc.returncode != 0:
        return False
    if len(orig_parents_proc.stdout.strip().split()) != 1:
        return False
    orig_changes = _raw_tree_changes(original)
    revert_changes = _raw_tree_changes(revert_sha)
    if not orig_changes or revert_changes is None:
        return False
    if set(orig_changes) != set(revert_changes):
        return False
    for path, (old_mode, new_mode, old_blob, new_blob) in orig_changes.items():
        if revert_changes[path] != (new_mode, old_mode, new_blob, old_blob):
            return False
    return True


def _collect_tier_patterns(cfg: dict[str, Any]) -> list[str]:
    patterns: list[str] = []
    configured = list(cfg.get("tier1_irreversible_paths", [])) + list(
        cfg.get("high_risk_paths", [])
    )
    for pattern in (*TIER1_IRREVERSIBLE_PATTERNS, *configured):
        if isinstance(pattern, str) and pattern and pattern not in patterns:
            patterns.append(pattern)
    return patterns


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_attestation_signature(payload: dict[str, Any], hmac_key: str) -> str:
    unsigned = {key: value for key, value in payload.items() if key != "signature"}
    return hmac.new(
        hmac_key.encode("utf-8"),
        canonical_json(unsigned).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _parse_iso_utc(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _review_sort_key(review: dict[str, Any]) -> tuple[float, int]:
    submitted = _parse_iso_utc(review.get("submitted_at"))
    timestamp = submitted.timestamp() if submitted is not None else 0.0
    review_id = review.get("id")
    id_int = review_id if isinstance(review_id, int) and not isinstance(review_id, bool) else 0
    return (timestamp, id_int)


def verify_attestation_reviews(
    reviews: list[dict[str, Any]],
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    hmac_key: str,
    now: datetime | None = None,
) -> tuple[bool, str]:
    if not hmac_key:
        return False, "缺少 OWD_ATTEST_HMAC_KEY，无法验证 Tier-2 AI 评审签章 (fail-closed)"
    candidates: list[dict[str, Any]] = []
    for review in reviews:
        if not isinstance(review, dict):
            continue
        body = review.get("body")
        if review.get("commit_id") != head_sha or not isinstance(body, str):
            continue
        if ATTESTATION_RE.search(body):
            candidates.append(review)
    if not candidates:
        return (
            False,
            f"未找到挂在当前 HEAD_SHA={head_sha} 上的 {ATTESTATION_ANCHOR} 评审签章 "
            "(fail-closed)",
        )
    latest = max(candidates, key=_review_sort_key)
    latest_body = latest.get("body")
    if not isinstance(latest_body, str):
        return False, "最新评审正文为空，无法验证签章 (fail-closed)"
    matches = ATTESTATION_RE.findall(latest_body)
    if len(matches) != 1:
        return False, f"最新评审中签章锚点数量为 {len(matches)}，必须恰好 1 个 (fail-closed)"
    try:
        payload = json.loads(matches[0])
    except json.JSONDecodeError as exc:
        return False, f"签章 JSON 解析失败: {exc} (fail-closed)"
    if not isinstance(payload, dict):
        return False, "签章内容必须是 JSON 对象 (fail-closed)"
    signature = payload.get("signature")
    if not isinstance(signature, str):
        return False, "签章缺少合法的 HMAC-SHA256 signature (fail-closed)"
    normalized_sig = signature.strip().lower()
    if normalized_sig.startswith("sha256="):
        normalized_sig = normalized_sig[len("sha256=") :]
    if not SIGNATURE_RE.fullmatch(normalized_sig):
        return False, "签章缺少合法的 HMAC-SHA256 signature (fail-closed)"
    expected = compute_attestation_signature(payload, hmac_key)
    if not hmac.compare_digest(expected, normalized_sig):
        return False, "HMAC-SHA256 签章校验失败：签名伪造或密钥不匹配 (fail-closed)"
    failures: list[str] = []
    if payload.get("repo") != repo:
        failures.append(f"repo 不匹配: expected={repo} got={payload.get('repo')}")
    payload_pr = payload.get("pr_number")
    pr_ok = isinstance(payload_pr, int) and not isinstance(payload_pr, bool)
    if not pr_ok or payload_pr != pr_number:
        failures.append(f"pr_number 不匹配: expected={pr_number} got={payload_pr}")
    if payload.get("head_sha") != head_sha:
        failures.append(f"head_sha 不匹配: expected={head_sha} got={payload.get('head_sha')}")
    if payload.get("verdict") != "GO":
        failures.append(f"verdict 必须为 GO: got={payload.get('verdict')}")
    reviewer_vendor = payload.get("reviewer_vendor")
    coder_vendor = payload.get("coder_vendor")
    rv = reviewer_vendor.strip().lower() if isinstance(reviewer_vendor, str) else ""
    cv = coder_vendor.strip().lower() if isinstance(coder_vendor, str) else ""
    if not rv or not cv:
        failures.append("reviewer_vendor/coder_vendor 必须为非空字符串")
    elif rv == cv:
        failures.append(f"跨模型供应商隔离失败: reviewer_vendor == coder_vendor ({rv})")
    expires_at = _parse_iso_utc(payload.get("expires_at"))
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    if expires_at is None:
        failures.append("expires_at 缺失或不是合法时间")
    elif current > expires_at:
        failures.append(
            f"签章已过期: expires_at={payload.get('expires_at')} now={current.isoformat()}"
        )
    if failures:
        return False, "Tier-2 AI 签章校验失败 (fail-closed): " + "; ".join(failures)
    return (
        True,
        f"Tier-2 AI 签章校验通过: repo={repo} pr=#{pr_number} head_sha={head_sha} "
        f"reviewer_vendor={rv} coder_vendor={cv} expires_at={payload.get('expires_at')}",
    )


def _run_verify_attestation(args: argparse.Namespace) -> int:
    if not args.repo or args.pr_number is None or not args.head_sha:
        print(
            "[owd_guard] --verify-attestation 需要 --repo --pr-number --head-sha",
            file=sys.stderr,
        )
        return 1
    hmac_key = os.environ.get("OWD_ATTEST_HMAC_KEY", "")
    if not hmac_key:
        print(
            "[owd_guard] 缺少 OWD_ATTEST_HMAC_KEY 环境变量，无法验证签章 (fail-closed)",
            file=sys.stderr,
        )
        return 1
    try:
        raw = Path(args.verify_attestation).read_text(encoding="utf-8")
        reviews = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[owd_guard] 读取评审记录失败: {exc} (fail-closed)", file=sys.stderr)
        return 1
    if not isinstance(reviews, list):
        print("[owd_guard] 评审记录必须是 JSON 数组 (fail-closed)", file=sys.stderr)
        return 1
    now = None
    if args.now:
        now = _parse_iso_utc(args.now)
        if now is None:
            print("[owd_guard] --now 时间非法 (fail-closed)", file=sys.stderr)
            return 1
    ok, message = verify_attestation_reviews(
        reviews,
        repo=args.repo,
        pr_number=args.pr_number,
        head_sha=args.head_sha,
        hmac_key=hmac_key,
        now=now,
    )
    print(json.dumps({"passed": ok, "reason": message}, ensure_ascii=False))
    if not ok:
        print(f"[owd_guard] {message}", file=sys.stderr)
    return 0 if ok else 1


def _run_guard(args: argparse.Namespace) -> int:
    cfg = _load_config(args.config_ref)
    diff_range = f"{args.base}...HEAD"

    name_proc = _safe_git(["diff", "--name-only", diff_range])
    if name_proc.returncode != 0:
        print(f"[owd_guard] git diff failed: {name_proc.stderr}", file=sys.stderr)
        return 1
    changed_files = [line.strip() for line in name_proc.stdout.splitlines() if line.strip()]

    raw_excludes = cfg.get("diff_line_exclude_paths")
    exclude_patterns = (
        [p for p in raw_excludes if isinstance(p, str) and p]
        if isinstance(raw_excludes, list)
        else []
    )
    total_lines, excluded_lines, diff_err = _count_diff_lines(diff_range, exclude_patterns)
    if diff_err is not None:
        print(f"[owd_guard] {diff_err}", file=sys.stderr)
        return 1

    tier1_patterns = _collect_tier_patterns(cfg)
    tier1_reasons: list[str] = []
    tier2_reasons: list[str] = []

    for path in changed_files:
        if path == ".arch_lint_baseline.json":
            err = _check_baseline_semantic(args.base)
            if err:
                tier2_reasons.append(err)
            continue
        if path == "FEATURE_MAP.md":
            err = _check_feature_map_semantic(args.base)
            if err:
                tier2_reasons.append(err)
            continue
        tier1_pattern = _matches_any(path, tier1_patterns)
        if tier1_pattern:
            tier1_reasons.append(
                f"命中 Tier-1 不可逆路径: {path} (pattern={tier1_pattern})"
            )
            continue
        protected_pattern = _matches_any(path, SELF_PROTECTED_PATTERNS)
        if protected_pattern:
            tier2_reasons.append(
                f"命中受保护可逆路径: {path} (pattern={protected_pattern})"
            )

    max_files = int(cfg.get("max_diff_files", 12))
    max_lines = int(cfg.get("max_diff_lines", 400))
    if len(changed_files) > max_files:
        tier2_reasons.append(f"改动文件数 {len(changed_files)} 超过上限 {max_files}")
    if total_lines > max_lines:
        tier2_reasons.append(f"总改动行数 {total_lines} 超过上限 {max_lines}")

    is_clean_revert = _detect_clean_revert(args.base, changed_files, tier1_patterns)
    if is_clean_revert:
        tier2_reasons.append("检测到纯单 commit 的 git revert（未触碰 Tier-1 不可逆路径）")

    reasons = tier1_reasons + tier2_reasons
    if tier1_reasons:
        tier = "TIER1_IRREVERSIBLE"
        exit_code = 2
    elif tier2_reasons:
        tier = "TIER2_REVERSIBLE"
        exit_code = 3
    else:
        tier = "TWO_WAY"
        exit_code = 0

    decision = "ONE_WAY_DOOR" if tier != "TWO_WAY" else "TWO_WAY_DOOR"
    report = {
        "decision": decision,
        "tier": tier,
        "is_clean_revert": is_clean_revert,
        "base": args.base,
        "changed_files_count": len(changed_files),
        "total_diff_lines": total_lines,
        "excluded_diff_lines": excluded_lines,
        "diff_line_exclude_paths": exclude_patterns,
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
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description="Trusted Base One-Way-Door Guard (Pure Stdlib)")
    parser.add_argument("--base", default=None, help="基准引用，例如 origin/main")
    parser.add_argument("--config-ref", default=None, help="例如 origin/main:.one_way_door.json")
    parser.add_argument("--out", default=None, help="输出 JSON 报告路径")
    parser.add_argument("--verify-attestation", default=None, help="Tier-2 评审签章 JSON 文件")
    parser.add_argument("--repo", default=None, help="仓库全名 owner/name")
    parser.add_argument("--pr-number", type=int, default=None, help="PR 编号")
    parser.add_argument("--head-sha", default=None, help="PR HEAD SHA")
    parser.add_argument("--now", default=None, help="当前 UTC 时间（测试用 ISO-8601）")
    args = parser.parse_args()
    if args.verify_attestation:
        return _run_verify_attestation(args)
    if not args.base:
        parser.error("--base is required unless --verify-attestation is used")
    return _run_guard(args)


if __name__ == "__main__":
    sys.exit(main())
