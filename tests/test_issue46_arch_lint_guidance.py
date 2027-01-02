from __future__ import annotations

import hashlib
import json
import os
import re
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
    _git(repo, "checkout", "-b", "feature/arch-lint-guidance")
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
    return hashlib.sha256(f"{rel}|{rule}|{symbol}".encode()).hexdigest()[:16]


def _assert_guidance_block(
    stdout: str, rel: str, line: int, rule: str, hint_keywords: tuple[str, ...]
) -> None:
    pattern = re.compile(
        rf"{re.escape(rel)}:{line} \[{re.escape(rule)}\] [^\n]+\n[ \t]+整改指引: ([^\n]+)",
    )
    match = pattern.search(stdout)
    assert match, stdout
    hint = match.group(1)
    assert hint.strip()
    assert any(keyword in hint for keyword in hint_keywords), hint


def test_issue46_all_high_risk_rules_emit_actionable_guidance(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    app = (
        "value = 1\n"
        "# 刚才按用户要求改成这样\n"
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except Exception:\n"
        "        pass\n"
    )
    (repo / "src" / "app.py").write_text(app, encoding="utf-8")
    (repo / "src" / "big.py").write_text(_lines(651), encoding="utf-8")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0, proc.stdout
    _assert_guidance_block(proc.stdout, "src/app.py", 2, "BAN_NEW_COMMENT", ("删", "WHY"))
    _assert_guidance_block(
        proc.stdout, "src/app.py", 6, "BAN_SILENT_EXCEPT", ("raise", "logger")
    )
    _assert_guidance_block(proc.stdout, "src/big.py", 651, "FILE_TOO_LARGE", ("拆分", "650"))


def test_issue46_legacy_baseline_entries_do_not_false_positive(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _git(repo, "checkout", "main")
    legacy = (
        "def f():\n"
        "    try:\n"
        "        return 1\n"
        "    except Exception:\n"
        "        pass\n"
        "value = 1  # noqa: E501\n"
    )
    (repo / "src" / "legacy.py").write_text(legacy, encoding="utf-8")
    (repo / "src" / "legacy_big.py").write_text(_lines(660), encoding="utf-8")
    baseline = [
        {
            "file": "src/legacy.py",
            "rule": "BAN_SILENT_EXCEPT",
            "symbol": "except:4",
            "fingerprint": _fingerprint("src/legacy.py", "BAN_SILENT_EXCEPT", "except:4"),
        },
        {
            "file": "src/legacy.py",
            "rule": "BAN_SILENT_4XX",
            "symbol": "http4xx:4",
            "fingerprint": _fingerprint("src/legacy.py", "BAN_SILENT_4XX", "http4xx:4"),
        },
        {
            "file": "src/legacy.py",
            "rule": "BAN_UNTICKETED_IGNORE",
            "symbol": "line:6",
            "fingerprint": _fingerprint("src/legacy.py", "BAN_UNTICKETED_IGNORE", "line:6"),
        },
        {
            "file": "src/legacy_big.py",
            "rule": "FILE_TOO_LARGE",
            "symbol": "src/legacy_big.py",
            "fingerprint": _fingerprint("src/legacy_big.py", "FILE_TOO_LARGE", "src/legacy_big.py"),
        },
    ]
    (repo / ".arch_lint_baseline.json").write_text(
        json.dumps(baseline) + "\n", encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "legacy baseline debt")
    _git(repo, "checkout", "feature/arch-lint-guidance")
    _git(repo, "reset", "--hard", "main")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "BAN_SILENT_EXCEPT" not in proc.stdout
    assert "BAN_UNTICKETED_IGNORE" not in proc.stdout
    assert "FILE_TOO_LARGE" not in proc.stdout


def test_issue46_arch_lint_script_stays_within_400_lines() -> None:
    line_count = len(ARCH_LINT.read_text(encoding="utf-8").splitlines())
    assert line_count <= 400, f"scripts/arch_lint.py has {line_count} lines (>400)"
