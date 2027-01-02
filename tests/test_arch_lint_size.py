from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCH_LINT = REPO_ROOT / "scripts" / "arch_lint.py"
SYNC_DOCS = ("AGENTS.md", "CLAUDE.md")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("GITHUB_BASE_REF", "GITHUB_HEAD_REF", "GITHUB_ACTIONS"):
        env.pop(key, None)
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "src").mkdir()
    (repo / "tests").mkdir()
    shutil.copy2(ARCH_LINT, repo / "scripts" / "arch_lint.py")
    for name in SYNC_DOCS:
        shutil.copy2(REPO_ROOT / name, repo / name)
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    _git(repo, "checkout", "-b", "feature/size-lint")
    return repo


def _run_lint(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in ("GITHUB_BASE_REF", "GITHUB_HEAD_REF", "GITHUB_ACTIONS"):
        env.pop(key, None)
    return subprocess.run(
        [sys.executable, str(repo / "scripts" / "arch_lint.py"), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _lines(count: int) -> str:
    return "".join(f"x_{index} = {index}\n" for index in range(count))


def _fingerprint(rel: str, rule: str, symbol: str) -> str:
    raw = f"{rel}|{rule}|{symbol}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def test_400_line_limit_blocks_and_allows(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "src" / "big.py").write_text(_lines(400), encoding="utf-8")
    allowed = _run_lint(repo, "--base", "main")
    assert allowed.returncode == 0, allowed.stdout + allowed.stderr
    assert "黄灯预警" not in allowed.stdout

    (repo / "src" / "big.py").write_text(_lines(401), encoding="utf-8")
    warn_low = _run_lint(repo, "--base", "main")
    assert warn_low.returncode == 0, warn_low.stdout + warn_low.stderr
    assert "黄灯预警" in warn_low.stdout
    assert "src/big.py: 401 / 650" in warn_low.stdout

    (repo / "src" / "big.py").write_text(_lines(650), encoding="utf-8")
    warn_high = _run_lint(repo, "--base", "main")
    assert warn_high.returncode == 0, warn_high.stdout + warn_high.stderr
    assert "黄灯预警" in warn_high.stdout
    assert "src/big.py: 650 / 650" in warn_high.stdout

    (repo / "src" / "big.py").write_text(_lines(651), encoding="utf-8")
    blocked = _run_lint(repo, "--base", "main")
    assert blocked.returncode != 0
    assert "src/big.py:651 [FILE_TOO_LARGE]" in blocked.stdout
    assert "整改指引:" in blocked.stdout
    assert "src/big.py" in blocked.stdout
    assert "1" in blocked.stdout


def test_size_limit_exempts_tests_and_generated_files(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "tests" / "test_huge.py").write_text(_lines(700), encoding="utf-8")
    (repo / "src" / "schema_pb2.py").write_text(_lines(700), encoding="utf-8")
    gen_dir = repo / "src" / "generated"
    gen_dir.mkdir()
    (gen_dir / "client.py").write_text(_lines(700), encoding="utf-8")
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "黄灯预警" not in proc.stdout


def test_arch_lint_itself_within_400_lines() -> None:
    line_count = len(ARCH_LINT.read_text(encoding="utf-8").splitlines())
    assert line_count <= 400, f"scripts/arch_lint.py has {line_count} lines (>400)"


def test_committed_growth_of_baseline_file_is_blocked(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    rel = "src/legacy.py"
    fingerprint = _fingerprint(rel, "FILE_TOO_LARGE", rel)
    baseline = [{"file": rel, "rule": "FILE_TOO_LARGE", "symbol": rel, "fingerprint": fingerprint}]
    (repo / ".arch_lint_baseline.json").write_text(
        json.dumps(baseline) + "\n", encoding="utf-8"
    )
    (repo / rel).write_text(_lines(660), encoding="utf-8")
    _git(repo, "checkout", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base with legacy baseline")
    _git(repo, "checkout", "feature/size-lint")
    _git(repo, "reset", "--hard", "main")
    (repo / rel).write_text(_lines(700), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "grow legacy file")
    assert _git(repo, "status", "--porcelain").stdout == ""
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode != 0, proc.stdout
    assert "FILE_TOO_LARGE" in proc.stdout


def test_unmodified_baseline_file_stays_exempt(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    rel = "src/legacy.py"
    fingerprint = _fingerprint(rel, "FILE_TOO_LARGE", rel)
    baseline = [{"file": rel, "rule": "FILE_TOO_LARGE", "symbol": rel, "fingerprint": fingerprint}]
    (repo / ".arch_lint_baseline.json").write_text(
        json.dumps(baseline) + "\n", encoding="utf-8"
    )
    (repo / rel).write_text(_lines(660), encoding="utf-8")
    _git(repo, "checkout", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base with legacy baseline")
    _git(repo, "checkout", "feature/size-lint")
    _git(repo, "reset", "--hard", "main")
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_new_baseline_entry_is_blocked(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    rel = "src/legacy.py"
    fingerprint = _fingerprint(rel, "FILE_TOO_LARGE", rel)
    baseline = [{"file": rel, "rule": "FILE_TOO_LARGE", "symbol": rel, "fingerprint": fingerprint}]
    (repo / rel).write_text(_lines(660), encoding="utf-8")
    (repo / ".arch_lint_baseline.json").write_text(
        json.dumps(baseline) + "\n", encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add baseline entry")
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode != 0
    assert ".arch_lint_baseline.json:1 [BASELINE_NEW_ENTRY]" in proc.stdout
    assert "整改指引:" in proc.stdout
    assert fingerprint in proc.stdout


def test_cli_reports_silent_except_with_fix_hint(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "src" / "app.py").write_text(
        "def f():\n    try:\n        return 1\n    except Exception:\n        pass\n",
        encoding="utf-8",
    )
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode != 0
    assert "src/app.py:4 [BAN_SILENT_EXCEPT]" in proc.stdout
    assert "整改指引:" in proc.stdout
    assert "raise" in proc.stdout


def test_cli_reports_silent_4xx(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "src" / "app.py").write_text(
        "def f(resp):\n    if resp.status_code == 404:\n        pass\n",
        encoding="utf-8",
    )
    proc = _run_lint(repo, "--base", "main")
    assert proc.returncode != 0
    assert "src/app.py:2 [BAN_SILENT_4XX]" in proc.stdout
    assert "整改指引:" in proc.stdout
    assert "raise_for_status" in proc.stdout
