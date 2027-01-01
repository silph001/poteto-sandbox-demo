from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD_PATH = REPO_ROOT / "scripts" / "one_way_door_guard.py"
CONFIG_PATH = REPO_ROOT / ".one_way_door.json"
SPEC = importlib.util.spec_from_file_location("one_way_door_guard_exclude", GUARD_PATH)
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


def _init_repo(tmp_path: Path, config_override: dict[str, Any] | None = None) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "user.name", "tester")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "core.quotepath", "true")
    _git(repo, "config", "commit.gpgsign", "false")
    if config_override is None:
        shutil.copy2(CONFIG_PATH, repo / ".one_way_door.json")
    else:
        (repo / ".one_way_door.json").write_text(
            json.dumps(config_override, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("value = 1\n", encoding="utf-8")
    (repo / ".arch_lint_baseline.json").write_text("[]\n", encoding="utf-8")
    (repo / "FEATURE_MAP.md").write_text(
        "## /tasks\n- **红线不变量**：\n  - 列表页必须返回 200\n",
        encoding="utf-8",
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


def _commit_file(repo: Path, rel_path: str, content: str, message: str) -> None:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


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


def _lines(prefix: str, count: int) -> str:
    return "".join(f"{prefix}_{idx} = {idx}\n" for idx in range(count))


def _edited_lines(prefix: str, total: int, changed: int) -> str:
    return "".join(
        f"{prefix}_changed_{idx} = {idx}\n" if idx < changed else f"{prefix}_{idx} = {idx}\n"
        for idx in range(total)
    )


def test_default_config_and_missing_field_backward_compat(tmp_path: Path) -> None:
    assert "diff_line_exclude_paths" in MOD.DEFAULT_CONFIG
    assert MOD.DEFAULT_CONFIG["diff_line_exclude_paths"] == []

    legacy_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    legacy_cfg.pop("diff_line_exclude_paths", None)
    repo = _init_repo(tmp_path, config_override=legacy_cfg)
    _git(repo, "checkout", "-b", "feature/legacy-cfg")
    _commit_file(repo, "tests/test_legacy.py", _lines("row", 450), "test: large legacy file")

    proc, report = _run_guard(repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["total_diff_lines"] == 450
    assert report["excluded_diff_lines"] == 0
    assert report["diff_line_exclude_paths"] == []


def test_exclude_normal_and_non_ascii_paths_with_mixed_diff(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _git(repo, "checkout", "-b", "feature/mixed-exclude")
    _commit_file(repo, "tests/test_huge.py", _lines("t", 450), "test: add huge test")
    _commit_file(repo, "tests/sub dir/中文用例.py", _lines("u", 450), "test: add unicode test")
    _commit_file(repo, "progress.d/issue-50.md", _lines("p", 450), "docs: add progress note")
    _commit_file(repo, "src/app.py", "value = 1\n" + _lines("s", 10), "feat: small src edit")

    proc, report = _run_guard(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["tier"] == "TWO_WAY"
    assert report["total_diff_lines"] == 10
    assert report["excluded_diff_lines"] == 1350


def test_exclude_rename_both_sides_excluded(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _commit_file(repo, "tests/旧 用例.py", _lines("row", 1000), "init excluded file")
    _git(repo, "checkout", "-b", "feature/rename-within-tests")
    _git(repo, "mv", "tests/旧 用例.py", "tests/新 用例.py")
    (repo / "tests" / "新 用例.py").write_text(
        _edited_lines("row", 1000, 250), encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "test: rename and edit within tests")

    proc, report = _run_guard(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert report["tier"] == "TWO_WAY"
    assert report["total_diff_lines"] == 0
    assert report["excluded_diff_lines"] == 500


@pytest.mark.parametrize(
    ("old_path", "new_path"),
    [
        ("src/module.py", "tests/module.py"),
        ("tests/module.py", "src/module.py"),
    ],
)
def test_exclude_rename_cross_boundary_counted(
    tmp_path: Path, old_path: str, new_path: str
) -> None:
    repo = _init_repo(tmp_path)
    _commit_file(repo, old_path, _lines("row", 1000), "init module")
    _git(repo, "checkout", "-b", "feature/cross-boundary-rename")
    (repo / new_path).parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", old_path, new_path)
    (repo / new_path).write_text(_edited_lines("row", 1000, 250), encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "refactor: cross boundary rename with edits")

    proc, report = _run_guard(repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["total_diff_lines"] == 500
    assert report["excluded_diff_lines"] == 0


def test_security_redlines_not_relaxed(tmp_path: Path) -> None:
    required_tier1 = {
        ".github/workflows/**",
        ".one_way_door.json",
        "scripts/one_way_door_guard.py",
        "config/governance.lock.json",
        "auth.py",
        "auth/**",
        "**/auth/**",
        "**/secrets/**",
        "migrations/**",
        "*.sql",
        "infra/**",
        "**/billing/**",
        "**/payment/**",
    }
    required_high_risk = {
        "migrations/**",
        "**/auth/**",
        "**/billing/**",
        "**/payment/**",
        "infra/**",
        "*.sql",
    }
    required_self_protected = {
        "scripts/**",
        ".agents/**",
        ".claude/**",
        ".github/**",
        "AGENTS.md",
        "CLAUDE.md",
        ".one_way_door.json",
        "pyproject.toml",
        "uv.lock",
        "conftest.py",
    }
    assert required_tier1.issubset(set(MOD.TIER1_IRREVERSIBLE_PATTERNS))
    assert required_high_risk.issubset(set(MOD.DEFAULT_CONFIG["high_risk_paths"]))
    assert required_self_protected.issubset(set(MOD.SELF_PROTECTED_PATTERNS))
    assert MOD.DEFAULT_CONFIG["max_diff_files"] == 12
    assert MOD.DEFAULT_CONFIG["max_diff_lines"] == 400

    tier1_repo = _init_repo(tmp_path / "tier1")
    _git(tier1_repo, "checkout", "-b", "feature/tests-auth")
    _commit_file(tier1_repo, "tests/auth/helper.py", "TOKEN = 'x'\n", "test: touch auth")
    proc, report = _run_guard(tier1_repo)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert report["tier"] == "TIER1_IRREVERSIBLE"
    assert report["total_diff_lines"] == 0
    assert report["excluded_diff_lines"] == 1

    files_repo = _init_repo(tmp_path / "files")
    _git(files_repo, "checkout", "-b", "feature/many-tests")
    for idx in range(13):
        target = files_repo / "tests" / f"test_f{idx:02d}.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("assert True\n", encoding="utf-8")
    _git(files_repo, "add", "-A")
    _git(files_repo, "commit", "-m", "test: exceed max diff files")
    proc, report = _run_guard(files_repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert report["total_diff_lines"] == 0
    assert report["excluded_diff_lines"] == 13

    baseline_repo = _init_repo(tmp_path / "baseline")
    _git(baseline_repo, "checkout", "-b", "feature/tamper-baseline")
    _commit_file(
        baseline_repo,
        ".arch_lint_baseline.json",
        '[{"fingerprint": "deadbeef12345678"}]\n',
        "chore: tamper baseline",
    )
    proc, report = _run_guard(baseline_repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert any(".arch_lint_baseline.json" in reason for reason in report["reasons"])

    feature_repo = _init_repo(tmp_path / "feature_map")
    _git(feature_repo, "checkout", "-b", "feature/tamper-map")
    _commit_file(
        feature_repo,
        "FEATURE_MAP.md",
        "## /tasks\n- **红线不变量**：\n",
        "docs: drop invariant",
    )
    proc, report = _run_guard(feature_repo)
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert report["tier"] == "TIER2_REVERSIBLE"
    assert any("FEATURE_MAP.md" in reason for reason in report["reasons"])
