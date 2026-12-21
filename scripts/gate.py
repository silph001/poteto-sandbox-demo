#!/usr/bin/env python3
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run_step(name: str, argv: list[str]) -> int:
    print(f"=== [gate] Running: {name} ===")
    proc = subprocess.run(argv, cwd=ROOT, check=False)
    if proc.returncode != 0:
        print(f"[gate] FAILED at step '{name}' (exit={proc.returncode})")
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Unified Gate Runner (V2.44)")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--fast", action="store_true", help="快速门禁（≤10s）：arch_lint + ruff")
    group.add_argument("--all", action="store_true", help="全量门禁：arch_lint + ruff + pytest")
    args = parser.parse_args()

    rc = _run_step("arch_lint", [sys.executable, "scripts/arch_lint.py"])
    if rc != 0:
        return rc

    ruff_bin = shutil.which("ruff")
    if ruff_bin:
        rc = _run_step("ruff", [ruff_bin, "check", "src", "tests", "scripts"])
        if rc != 0:
            return rc
    else:
        print("[gate] WARN: 未检测到 ruff，跳过 ruff 静态检查（请使用 uv run 运行）")

    if args.all:
        rc = _run_step("pytest", [sys.executable, "-m", "pytest", "-q"])
        if rc != 0:
            return rc

        formal_dir = ROOT / "tests" / "formal"
        if formal_dir.exists() and any(formal_dir.glob("test_*.py")):
            rc = _run_step(
                "formal_tests", [sys.executable, "-m", "pytest", "tests/formal", "-q"]
            )
            if rc != 0:
                return rc

    print("[gate] ALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
