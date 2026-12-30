from __future__ import annotations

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
    _git(repo, "checkout", "-b", "feature/comment-lint")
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


def _write_src(repo: Path, content: str, name: str = "app.py") -> None:
    (repo / "src" / name).write_text(content, encoding="utf-8")


def test_blocks_plain_standalone_comment(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "value = 1\n# 说明\nvalue = 2\n")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:2 [BAN_NEW_COMMENT]" in proc.stdout
    assert "整改指引:" in proc.stdout
    assert "2" in proc.stdout


def test_blocks_plain_trailing_comment(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "value = 1  # 说明\n")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:1 [BAN_NEW_COMMENT]" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_allows_hash_inside_string_literals(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(
        repo,
        'COLOR = "#ff0000"\nLINK = "https://example.com#sec"\n',
    )

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_allows_why_and_ticketed_directive(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(
        repo,
        "# WHY: 避免 SQLite 锁表\nvalue = 1\nvalue = 2  # noqa: E402 ticket:123\n",
    )

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_blocks_floating_string_comment(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, 'value = 1\n"""废话"""\n')

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:2 [BAN_FLOATING_STRING_COMMENT]" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_blocks_long_docstring(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, '"""line1\nline2\nline3\nline4\n"""\nvalue = 1\n')

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:1 [DOCSTRING_TOO_LONG]" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_allows_html_template_assignment(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(
        repo,
        'HTML = """<div style="color: #fff">\n  <span>hello</span>\n</div>\n"""\n',
    )

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_blocks_committed_violation_in_clean_worktree(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "value = 1\n# 云端漏检测试\nvalue = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "add violation")
    status = _git(repo, "status", "--porcelain").stdout
    assert status == ""

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "BAN_NEW_COMMENT" in proc.stdout


def test_blocks_violation_in_untracked_new_file(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "tests" / "test_new_feature.py").write_text(
        "# 新增文件里的废话注释\nvalue = 1\n",
        encoding="utf-8",
    )

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "tests/test_new_feature.py:1 [BAN_NEW_COMMENT]" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_blocks_chat_history_comment_including_why(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "value = 1\n# WHY: 按用户要求改成这样\nvalue = 2\n")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:2 [BAN_NEW_COMMENT]" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_blocks_long_why_block(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "# WHY: 原因1\n# WHY: 原因2\n# WHY: 原因3\nvalue = 1\n")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:1 [BAN_NEW_COMMENT]" in proc.stdout
    assert "1-3" in proc.stdout
    assert "整改指引:" in proc.stdout


def test_blocks_unticketed_ignore_directive(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    _write_src(repo, "value = 1  # noqa: E501\n")

    proc = _run_lint(repo, "--base", "main")

    assert proc.returncode != 0
    assert "src/app.py:1 [BAN_UNTICKETED_IGNORE]" in proc.stdout
    assert "ticket:123" in proc.stdout
    assert "整改指引:" in proc.stdout
