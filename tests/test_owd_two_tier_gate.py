from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD_PATH = REPO_ROOT / "scripts" / "one_way_door_guard.py"
CONFIG_PATH = REPO_ROOT / ".one_way_door.json"
HMAC_KEY = "test-hmac-key-for-owd-two-tier-gate"
REPO_FULL = "silph001/poteto-sandbox-demo"
PR_NUMBER = 42
HEAD_SHA = "a" * 40
SPEC = importlib.util.spec_from_file_location("one_way_door_guard", GUARD_PATH)
assert SPEC is not None and SPEC.loader is not None
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("GITHUB_BASE_REF", "GITHUB_HEAD_REF", "GITHUB_ACTIONS"):
        env.pop(key, None)
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=_clean_env(),
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    shutil.copy2(CONFIG_PATH, repo / ".one_way_door.json")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _run_guard(
    repo: Path, base: str = "main"
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    out = repo / "artifacts" / "owd.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(GUARD_PATH),
            "--base",
            base,
            "--config-ref",
            f"{base}:.one_way_door.json",
            "--out",
            str(out),
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=_clean_env(),
    )
    report = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    return proc, report


def _now() -> datetime:
    return datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payload(**overrides: Any) -> dict[str, Any]:
    now = _now()
    payload: dict[str, Any] = {
        "version": 1,
        "repo": REPO_FULL,
        "pr_number": PR_NUMBER,
        "head_sha": HEAD_SHA,
        "verdict": "GO",
        "reviewer_vendor": "openai",
        "coder_vendor": "anthropic",
        "issued_at": _iso(now),
        "expires_at": _iso(now + timedelta(hours=1)),
    }
    payload.update(overrides)
    return payload


def _sign(payload: dict[str, Any], key: str) -> dict[str, Any]:
    unsigned = {k: v for k, v in payload.items() if k != "signature"}
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    signature = hmac.new(
        key.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return {**payload, "signature": signature}


def _body(signed: dict[str, Any]) -> str:
    serialized = json.dumps(signed, ensure_ascii=False, sort_keys=True)
    return f"Cross-vendor attestation\n<!-- OWD_AI_ATTESTATION_V1\n{serialized}\n-->"


def _review(
    body: str,
    *,
    commit_id: str = HEAD_SHA,
    rid: int = 1,
    submitted_at: str = "2026-12-30T00:00:00Z",
) -> dict[str, Any]:
    return {
        "id": rid,
        "commit_id": commit_id,
        "body": body,
        "submitted_at": submitted_at,
        "state": "COMMENTED",
        "user": {"login": "reviewer-bot"},
    }


def _verify(reviews: list[dict[str, Any]], hmac_key: str = HMAC_KEY) -> tuple[bool, str]:
    return MOD.verify_attestation_reviews(
        reviews,
        repo=REPO_FULL,
        pr_number=PR_NUMBER,
        head_sha=HEAD_SHA,
        hmac_key=hmac_key,
        now=_now(),
    )


@pytest.mark.parametrize(
    ("rel_path", "content"),
    [
        (".github/workflows/evil.yml", "name: evil\n"),
        (".one_way_door.json", "{}\n"),
        ("scripts/one_way_door_guard.py", "print('x')\n"),
        ("config/governance.lock.json", "{}\n"),
        ("src/auth/token.py", "TOKEN = 'x'\n"),
        ("migrations/0002_drop.sql", "DROP TABLE tasks;\n"),
        ("config/secrets.yaml", "token: x\n"),
        (".env.production", "SECRET=1\n"),
    ],
)
def test_tier1_paths_hard_block_exit_2(tmp_path: Path, rel_path: str, content: str) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/tier1")
    _commit_file(repo, rel_path, content, "touch tier1 path")
    proc, report = _run_guard(repo)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert report["tier"] == "TIER1_IRREVERSIBLE"
    assert report["decision"] == "ONE_WAY_DOOR"
    assert report["is_clean_revert"] is False
    assert report["reasons"]


def test_small_business_change_is_two_way_exit_0(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/small-change")
    _commit_file(repo, "src/app.py", "value = 2\n", "feat: small business change")
    proc, report = _run_guard(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["tier"] == "TWO_WAY"
    assert report["decision"] == "TWO_WAY_DOOR"
    assert report["is_clean_revert"] is False
    assert report["reasons"] == []


def test_tier2_without_attestation_blocked(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/large-change")
    content = "".join(f"value_{idx} = {idx}\n" for idx in range(430))
    _commit_file(repo, "src/big.py", content, "feat: large business change")
    proc, report = _run_guard(repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["decision"] == "ONE_WAY_DOOR"
    assert report["is_clean_revert"] is False
    ok, message = _verify([])
    assert ok is False
    assert "HEAD_SHA" in message
    ok_anchorless, anchorless_message = _verify([_review("plain comment without anchor")])
    assert ok_anchorless is False
    assert "OWD_AI_ATTESTATION_V1" in anchorless_message
    signed = _sign(_payload(), HMAC_KEY)
    ok_missing_key, missing_key_message = _verify([_review(_body(signed))], hmac_key="")
    assert ok_missing_key is False
    assert "OWD_ATTEST_HMAC_KEY" in missing_key_message


def test_forged_hmac_signature_blocked() -> None:
    valid_old = _review(
        _body(_sign(_payload(), HMAC_KEY)),
        rid=1,
        submitted_at="2026-12-30T10:00:00Z",
    )
    forged_new = _review(
        _body(_sign(_payload(), "forged-attacker-key")),
        rid=2,
        submitted_at="2026-12-30T11:00:00Z",
    )
    ok, message = _verify([valid_old, forged_new])
    assert ok is False
    assert "HMAC" in message


def test_stale_head_sha_attestation_blocked() -> None:
    old_sha = "b" * 40
    old_review = _review(
        _body(_sign(_payload(head_sha=old_sha), HMAC_KEY)),
        commit_id=old_sha,
    )
    ok, message = _verify([old_review])
    assert ok is False
    assert "HEAD_SHA" in message
    mismatched_payload = _review(
        _body(_sign(_payload(head_sha=old_sha), HMAC_KEY)),
        commit_id=HEAD_SHA,
    )
    ok_mismatch, mismatch_message = _verify([mismatched_payload])
    assert ok_mismatch is False
    assert "head_sha" in mismatch_message


def test_same_vendor_self_review_blocked() -> None:
    signed = _sign(_payload(reviewer_vendor="DeepSeek", coder_vendor="deepseek"), HMAC_KEY)
    ok, message = _verify([_review(_body(signed))])
    assert ok is False
    assert "vendor" in message


def test_expired_attestation_blocked() -> None:
    expired_at = _iso(_now() - timedelta(seconds=1))
    signed = _sign(_payload(expires_at=expired_at), HMAC_KEY)
    ok, message = _verify([_review(_body(signed))])
    assert ok is False
    assert "expires_at" in message


def test_valid_cross_vendor_exact_sha_review_passes(tmp_path: Path) -> None:
    signed = _sign(_payload(), HMAC_KEY)
    reviews = [_review(_body(signed), submitted_at="2026-12-30T11:00:00Z")]
    ok, message = _verify(reviews)
    assert ok is True, message
    assert "reviewer_vendor=openai" in message
    assert "coder_vendor=anthropic" in message
    reviews_path = tmp_path / "reviews.json"
    reviews_path.write_text(json.dumps(reviews), encoding="utf-8")
    env = _clean_env()
    env["OWD_ATTEST_HMAC_KEY"] = HMAC_KEY
    proc = subprocess.run(
        [
            sys.executable,
            str(GUARD_PATH),
            "--verify-attestation",
            str(reviews_path),
            "--repo",
            REPO_FULL,
            "--pr-number",
            str(PR_NUMBER),
            "--head-sha",
            HEAD_SHA,
            "--now",
            _iso(_now()),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert '"passed": true' in proc.stdout


def test_clean_single_commit_non_tier1_revert_fast_pass(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    feature_sha = _commit_file(repo, "src/app.py", "value = 2\n", "feat: change app value")
    _git(repo, "checkout", "-b", "revert/app-value")
    _git(repo, "revert", "--no-edit", feature_sha)
    proc, report = _run_guard(repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["decision"] == "ONE_WAY_DOOR"
    assert report["is_clean_revert"] is True


def test_tier1_revert_stays_hard_blocked(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    workflow_path = ".github/workflows/ci.yml"
    (repo / ".github" / "workflows").mkdir(parents=True)
    feature_sha = _commit_file(repo, workflow_path, "name: ci\n", "ci: add workflow")
    _git(repo, "checkout", "-b", "revert/ci-workflow")
    _git(repo, "revert", "--no-edit", feature_sha)
    proc, report = _run_guard(repo)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert report["tier"] == "TIER1_IRREVERSIBLE"
    assert report["is_clean_revert"] is False


def test_diff_line_exclude_paths_excludes_tests_only(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/tests-only")
    content = "".join(f"assert {idx} == {idx}\n" for idx in range(450))
    _commit_file(repo, "tests/test_large.py", content, "test: large test suite")
    proc, report = _run_guard(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["tier"] == "TWO_WAY"
    assert report["total_diff_lines"] == 0
    assert report["excluded_diff_lines"] == 450


def test_diff_line_exclude_paths_does_not_match_root_file_with_prefix_name(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/root-tests-file")
    content = "".join(f"line_{idx} = {idx}\n" for idx in range(420))
    _commit_file(repo, "tests", content, "feat: root file named tests")
    proc, report = _run_guard(repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["total_diff_lines"] == 420
    assert report["excluded_diff_lines"] == 0


def test_diff_line_exclude_paths_conservative_on_cross_boundary_rename(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    content = "".join(f"value_{idx} = {idx}\n" for idx in range(420))
    _commit_file(repo, "src/moved.py", content, "init large src file")
    _git(repo, "checkout", "-b", "feature/move-to-tests")
    (repo / "tests").mkdir(exist_ok=True)
    _git(repo, "mv", "src/moved.py", "tests/moved.py")
    _git(repo, "commit", "-m", "refactor: move src file into tests")
    proc, report = _run_guard(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["total_diff_lines"] == 0
