#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_FILE = ROOT / ".arch_lint_baseline.json"
DIRECTIVE_RE = re.compile(r"(noqa|type:\s*ignore)", re.IGNORECASE)
TICKET_RE = re.compile(r"(ticket:\s*\S+|#\d+)", re.IGNORECASE)
RAW_SQL_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE)\b.*\b(FROM|INTO|SET)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Violation:
    file: str
    line: int
    rule: str
    symbol: str
    message: str
    fix_hint: str

    def fingerprint(self) -> str:
        raw = f"{self.file}|{self.rule}|{self.symbol}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def to_baseline_entry(self) -> dict[str, str]:
        return {
            "file": self.file,
            "rule": self.rule,
            "symbol": self.symbol,
            "fingerprint": self.fingerprint(),
        }


def _git_changed_files() -> set[str]:
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return set()
        out: set[str] = set()
        for line in proc.stdout.splitlines():
            if len(line) >= 4:
                path_part = line[3:].strip().split(" -> ")[-1]
                out.add(path_part.replace("\\", "/"))
        return out
    except FileNotFoundError:
        return set()


def _git_added_lines_by_file() -> dict[str, list[tuple[int, str]]]:
    try:
        proc = subprocess.run(
            ["git", "diff", "-U0", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return {}
    except FileNotFoundError:
        return {}

    result: dict[str, list[tuple[int, str]]] = {}
    current_file: str | None = None
    cur_line = 0
    for line in proc.stdout.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            result.setdefault(current_file, [])
        elif line.startswith("@@ "):
            m = re.search(r"\+(\d+)", line)
            cur_line = int(m.group(1)) if m else 1
        elif current_file and line.startswith("+") and not line.startswith("+++"):
            result[current_file].append((cur_line, line[1:]))
            cur_line += 1
    return result


def check_docs_sync() -> list[Violation]:
    violations: list[Violation] = []
    agents = ROOT / "AGENTS.md"
    claude = ROOT / "CLAUDE.md"
    for doc in (agents, claude):
        if not doc.exists():
            violations.append(
                Violation(
                    file=doc.name,
                    line=1,
                    rule="DOCS_MISSING",
                    symbol=doc.name,
                    message=f"缺少核心工程说明文件 {doc.name}",
                    fix_hint="从模板恢复 AGENTS.md 与 CLAUDE.md 并保持普通文件双份同步。",
                )
            )
            return violations
        if doc.is_symlink():
            violations.append(
                Violation(
                    file=doc.name,
                    line=1,
                    rule="DOCS_NO_SYMLINK",
                    symbol=doc.name,
                    message=f"{doc.name} 禁止使用符号链接（Windows 易失效）",
                    fix_hint="删除软链并复制为普通双份同步文件。",
                )
            )
        lines = doc.read_text(encoding="utf-8").splitlines()
        if len(lines) > 80:
            violations.append(
                Violation(
                    file=doc.name,
                    line=81,
                    rule="DOCS_TOO_LONG",
                    symbol=doc.name,
                    message=f"{doc.name} 共 {len(lines)} 行，超过 80 行红线",
                    fix_hint="精简说明，把死规矩下沉至 scripts/arch_lint.py。",
                )
            )
    if agents.read_bytes() != claude.read_bytes():
        violations.append(
            Violation(
                file="CLAUDE.md",
                line=1,
                rule="DOCS_SYNC_MISMATCH",
                symbol="AGENTS==CLAUDE",
                message="AGENTS.md 与 CLAUDE.md 字节内容不一致",
                fix_hint="将修改同步复制到另一份文件，保持两文件逐字节一致。",
            )
        )
    return violations


def check_python_file(path: Path) -> list[Violation]:
    rel = path.relative_to(ROOT).as_posix()
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    violations: list[Violation] = []

    if len(lines) > 500:
        violations.append(
            Violation(
                file=rel,
                line=501,
                rule="FILE_TOO_LARGE",
                symbol=rel,
                message=f"{rel} 共 {len(lines)} 行，超过 500 行硬红线",
                fix_hint="按业务职责拆分为独立模块文件（建议单文件 <= 400 行）。",
            )
        )

    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        violations.append(
            Violation(
                file=rel,
                line=exc.lineno or 1,
                rule="SYNTAX_ERROR",
                symbol="syntax",
                message=f"语法错误: {exc.msg}",
                fix_hint="修复 Python 语法错误后重试。",
            )
        )
        return violations

    is_core = rel.startswith("src/core/")
    is_webui = rel.startswith("src/webui/")

    for node in ast.walk(tree):
        if is_core and isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith(("src.webui", "webui", "cli")):
                    violations.append(
                        Violation(
                            file=rel,
                            line=node.lineno,
                            rule="CORE_NO_WEBUI_IMPORT",
                            symbol=alias.name,
                            message=f"src/core/ 严禁反向导入表现层模块 '{alias.name}'",
                            fix_hint="将共享数据结构下沉至 src/core/models.py，保持单向依赖。",
                        )
                    )
        if is_core and isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod.startswith(("src.webui", "webui", "cli")):
                violations.append(
                    Violation(
                        file=rel,
                        line=node.lineno,
                        rule="CORE_NO_WEBUI_IMPORT",
                        symbol=mod,
                        message=f"src/core/ 严禁反向导入表现层模块 '{mod}'",
                        fix_hint="移除对 webui/cli 的依赖，通过参数或接口注入。",
                    )
                )
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                violations.append(
                    Violation(
                        file=rel,
                        line=node.lineno,
                        rule="BAN_EVAL_EXEC",
                        symbol=node.func.id,
                        message=f"禁止调用危险函数 {node.func.id}()",
                        fix_hint="使用安全解析（如 json.loads / ast.literal_eval）或显式分支。",
                    )
                )
            for kw in node.keywords:
                if (
                    kw.arg == "shell"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True
                ):
                    violations.append(
                        Violation(
                            file=rel,
                            line=node.lineno,
                            rule="BAN_SHELL_TRUE",
                            symbol="shell=True",
                            message="禁止 subprocess 使用 shell=True（存在命令注入风险）",
                            fix_hint="改为传入 argv 列表，如 subprocess.run(['cmd', arg]).",
                        )
                    )

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if is_webui and not stripped.startswith("#") and RAW_SQL_RE.search(line):
            violations.append(
                Violation(
                    file=rel,
                    line=lineno,
                    rule="WEBUI_NO_RAW_SQL",
                    symbol=f"line:{lineno}",
                    message="src/webui/ 严禁直接拼接或执行裸 SQL",
                    fix_hint="改为调用 src.core.service.TaskService 提供的窄业务方法。",
                )
            )
        if "#" in line:
            comment = line.split("#", 1)[1]
            if DIRECTIVE_RE.search(comment) and not TICKET_RE.search(comment):
                violations.append(
                    Violation(
                        file=rel,
                        line=lineno,
                        rule="BAN_UNTICKETED_IGNORE",
                        symbol=f"line:{lineno}",
                        message="禁止无工单号的 noqa / type: ignore 绕过检查",
                        fix_hint="修复根因，或在确实无法避免时附加工单号如 '# ticket:123'。",
                    )
                )

    return violations


def check_diff_comments() -> list[Violation]:
    violations: list[Violation] = []
    added_map = _git_added_lines_by_file()
    for rel, added_lines in added_map.items():
        if not rel.endswith(".py") or not rel.startswith(("src/", "tests/")):
            continue
        consecutive = 0
        block_start = 0
        comment_count = 0
        code_count = 0
        for lineno, text in added_lines:
            stripped = text.strip()
            if not stripped:
                consecutive = 0
                continue
            if stripped.startswith("#"):
                upper = stripped.lstrip("#").strip().upper()
                is_why = upper.startswith("WHY:")
                is_directive = bool(DIRECTIVE_RE.search(stripped))
                if not is_why and not is_directive:
                    comment_count += 1
                    if consecutive == 0:
                        block_start = lineno
                    consecutive += 1
                    if consecutive == 4:
                        violations.append(
                            Violation(
                                file=rel,
                                line=block_start,
                                rule="COMMENT_BLOCK_TOO_LONG",
                                symbol=f"block:{block_start}",
                                message="新增代码出现超过 3 行的连续非 WHY 注释块（硬阻断）",
                                fix_hint="删除废话注释；必要背景仅保留单行 '# WHY: ...'。",
                            )
                        )
                else:
                    consecutive = 0
            else:
                consecutive = 0
                code_count += 1

        denom = max(code_count + comment_count, 1)
        if comment_count > 0 and (comment_count / denom) > 0.15:
            ratio = comment_count / denom
            violations.append(
                Violation(
                    file=rel,
                    line=1,
                    rule="COMMENT_DENSITY_EXCEEDED",
                    symbol=f"density:{rel}",
                    message=f"新增注释密度 {comment_count}/{denom} ({ratio:.0%}) 超过 15% 红线",
                    fix_hint="清理解释代码干了什么的注释，仅保留必要单行 '# WHY:' 说明。",
                )
            )
    return violations


def load_baseline() -> dict[str, dict[str, str]]:
    if not BASELINE_FILE.exists():
        return {}
    raw = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    return {item["fingerprint"]: item for item in raw}


def main() -> int:
    parser = argparse.ArgumentParser(description="L1/L2 AST Architecture & Comment Ratchet Linter")
    parser.add_argument("--prune-baseline", action="store_true", help="清理已修复的存量基线条目")
    args = parser.parse_args()

    violations: list[Violation] = []
    violations.extend(check_docs_sync())

    for folder in ("src", "tests"):
        base = ROOT / folder
        if base.exists():
            for py_file in sorted(base.rglob("*.py")):
                violations.extend(check_python_file(py_file))

    violations.extend(check_diff_comments())

    baseline = load_baseline()
    changed_files = _git_changed_files()

    if args.prune_baseline:
        active_fps = {v.fingerprint() for v in violations}
        kept = [entry for fp, entry in sorted(baseline.items()) if fp in active_fps]
        BASELINE_FILE.write_text(
            json.dumps(kept, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"[arch_lint] 已裁剪基线：剩余 {len(kept)} 条。")
        return 0

    blocking: list[Violation] = []
    for v in violations:
        in_baseline = v.fingerprint() in baseline
        if not in_baseline or v.file in changed_files:
            blocking.append(v)

    if blocking:
        print(f"[arch_lint] FAIL: 发现 {len(blocking)} 项架构/注释违规：")
        for v in blocking:
            print(f"  - {v.file}:{v.line} [{v.rule}] {v.message}")
            print(f"    整改指引: {v.fix_hint}")
        return 1

    print(f"[arch_lint] PASS (扫描通过，存量基线 {len(baseline)} 条)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
