#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_FILE = ROOT / ".arch_lint_baseline.json"
DIRECTIVE_RE = re.compile(r"(noqa|type:\s*ignore)", re.IGNORECASE)
TICKET_RE = re.compile(r"(ticket:\s*\S+|#\d+)", re.IGNORECASE)
WHY_RE = re.compile(r"^#\s*why:", re.IGNORECASE)
ENCODING_RE = re.compile(r"^#.*?coding[:=][ \t]*[-_.a-zA-Z0-9]+", re.IGNORECASE)
MAX_DOCSTRING_LINES = 2
MAX_DOCSTRING_CHARS = 120
MAX_CONSECUTIVE_WHY = 2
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


def _git(args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return None


def _ref_exists(ref: str) -> bool:
    proc = _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    return bool(proc and proc.returncode == 0)


def _current_branch() -> str:
    proc = _git(["rev-parse", "--abbrev-ref", "HEAD"])
    return proc.stdout.strip() if proc and proc.returncode == 0 else ""


def _resolve_base_ref(explicit_base: str | None) -> str | None:
    if explicit_base:
        for cand in (explicit_base, f"origin/{explicit_base}"):
            if _ref_exists(cand):
                return cand
        return None
    env_base = os.environ.get("GITHUB_BASE_REF", "").strip()
    if env_base:
        for cand in (f"origin/{env_base}", env_base, "origin/main", "main"):
            if _ref_exists(cand):
                return cand
    branch = _current_branch()
    if branch != "main":
        for cand in ("origin/main", "main"):
            if _ref_exists(cand):
                return cand
    return "HEAD"


def _merge_base(base_ref: str) -> str:
    proc = _git(["merge-base", base_ref, "HEAD"])
    if proc and proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return base_ref


def _parse_diff_added_lines(diff_text: str) -> dict[str, list[tuple[int, str]]]:
    result: dict[str, list[tuple[int, str]]] = {}
    current_file: str | None = None
    cur_line = 0
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current_file = None
        elif line.startswith("+++ b/"):
            current_file = line[6:].strip()
            result.setdefault(current_file, [])
        elif line.startswith("@@ "):
            m = re.search(r"\+(\d+)", line)
            cur_line = int(m.group(1)) if m else 1
        elif current_file and line.startswith("+") and not line.startswith("+++"):
            result[current_file].append((cur_line, line[1:]))
            cur_line += 1
    return result


def _untracked_py_files() -> list[str]:
    proc = _git(["ls-files", "--others", "--exclude-standard"])
    if not proc or proc.returncode != 0:
        return []
    found: list[str] = []
    for line in proc.stdout.splitlines():
        rel = line.strip().replace("\\", "/")
        if rel.endswith(".py") and rel.startswith(("src/", "tests/")):
            found.append(rel)
    return sorted(found)


def _git_added_lines_by_file(base_ref: str = "HEAD") -> dict[str, list[tuple[int, str]]]:
    target = "HEAD" if base_ref == "HEAD" else _merge_base(base_ref)
    proc = _git(["diff", "-U0", target])
    result = _parse_diff_added_lines(proc.stdout) if proc and proc.returncode == 0 else {}
    for rel in _untracked_py_files():
        path = ROOT / rel
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        result.setdefault(rel, [])
        result[rel] = [(idx, line) for idx, line in enumerate(lines, start=1)]
    return result


def _iter_comment_tokens(text: str) -> list[tokenize.TokenInfo]:
    tokens: list[tokenize.TokenInfo] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                tokens.append(tok)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return tokens


def _is_header_comment(comment: str, lineno: int) -> bool:
    stripped = comment.strip()
    if lineno == 1 and stripped.startswith("#!"):
        return True
    return lineno <= 2 and bool(ENCODING_RE.match(stripped))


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

    for tok in _iter_comment_tokens(text):
        comment = tok.string
        if DIRECTIVE_RE.search(comment) and not TICKET_RE.search(comment):
            lineno = tok.start[0]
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


def _docstring_node_ids(tree: ast.Module) -> set[int]:
    ids: set[int] = set()

    def mark(body: list[ast.stmt]) -> None:
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            ids.add(id(body[0]))

    mark(tree.body)
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            mark(node.body)
    return ids


def _check_string_statements(
    rel: str, text: str, added_set: set[int]
) -> list[Violation]:
    violations: list[Violation] = []
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError:
        return violations
    doc_ids = _docstring_node_ids(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Expr):
            continue
        value_node = node.value
        if not isinstance(value_node, ast.Constant) or not isinstance(value_node.value, str):
            continue
        start = node.lineno
        end = node.end_lineno or start
        span = set(range(start, end + 1))
        if not (span & added_set):
            continue
        if id(node) in doc_ids:
            line_count = end - start + 1
            if (
                line_count > MAX_DOCSTRING_LINES
                or len(value_node.value) > MAX_DOCSTRING_CHARS
            ):
                violations.append(
                    Violation(
                        file=rel,
                        line=start,
                        rule="DOCSTRING_TOO_LONG",
                        symbol=f"docstring:{start}",
                        message=(
                            f"新增 docstring 共 {line_count} 行 / {len(value_node.value)} 字符，"
                            "超过 2 行或 120 字符红线"
                        ),
                        fix_hint="删除废话说明，只保留一句话 docstring（不超过 2 行、120 字符）。",
                    )
                )
        else:
            violations.append(
                Violation(
                    file=rel,
                    line=start,
                    rule="BAN_FLOATING_STRING_COMMENT",
                    symbol=f"string:{start}",
                    message="禁止新增悬浮三引号/独立字符串说明（非 docstring）",
                    fix_hint="删除该独立字符串；必要背景改为单行 '# WHY: ...' 注释。",
                )
            )
    return violations


def _why_run_map(tokens: list[tokenize.TokenInfo]) -> dict[int, tuple[int, int]]:
    rows = sorted({tok.start[0] for tok in tokens if WHY_RE.match(tok.string.strip())})
    result: dict[int, tuple[int, int]] = {}
    idx = 0
    while idx < len(rows):
        start = rows[idx]
        end = start
        while idx + 1 < len(rows) and rows[idx + 1] == end + 1:
            idx += 1
            end = rows[idx]
        for row in range(start, end + 1):
            result[row] = (start, end)
        idx += 1
    return result


def check_diff_comments(base_ref: str = "HEAD") -> list[Violation]:
    violations: list[Violation] = []
    added_map = _git_added_lines_by_file(base_ref)
    for rel, added_lines in added_map.items():
        if not rel.endswith(".py") or not rel.startswith(("src/", "tests/")):
            continue
        path = ROOT / rel
        if not path.is_file():
            continue
        added_set = {lineno for lineno, _ in added_lines}
        text = path.read_text(encoding="utf-8", errors="replace")
        comments = _iter_comment_tokens(text)
        why_runs = _why_run_map(comments)
        reported_why: set[int] = set()

        for tok in comments:
            lineno = tok.start[0]
            if lineno not in added_set:
                continue
            comment = tok.string.strip()
            if _is_header_comment(comment, lineno):
                continue
            if WHY_RE.match(comment):
                run_start, run_end = why_runs.get(lineno, (lineno, lineno))
                if run_end - run_start + 1 > MAX_CONSECUTIVE_WHY and run_start not in reported_why:
                    reported_why.add(run_start)
                    violations.append(
                        Violation(
                            file=rel,
                            line=lineno,
                            rule="BAN_NEW_COMMENT",
                            symbol=f"why-block:{run_start}",
                            message="连续 '# WHY:' 注释不得超过 2 行",
                            fix_hint="压缩为不超过 2 行的 '# WHY: ...'，其余删除。",
                        )
                    )
                continue
            if DIRECTIVE_RE.search(comment):
                if TICKET_RE.search(comment):
                    continue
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
                continue
            violations.append(
                Violation(
                    file=rel,
                    line=lineno,
                    rule="BAN_NEW_COMMENT",
                    symbol=f"comment:{lineno}",
                    message="禁止新增普通 '#' 注释（仅放行 shebang/编码声明、单行 WHY、工单指令）",
                    fix_hint="删除注释；必要原因改为 '# WHY: ...' 或带工单号 noqa/type: ignore。",
                )
            )

        violations.extend(_check_string_statements(rel, text, added_set))
    return violations


def load_baseline() -> dict[str, dict[str, str]]:
    if not BASELINE_FILE.exists():
        return {}
    raw = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    return {item["fingerprint"]: item for item in raw}


def main() -> int:
    parser = argparse.ArgumentParser(description="L1/L2 AST Architecture & Comment Ratchet Linter")
    parser.add_argument("--prune-baseline", action="store_true", help="清理已修复的存量基线条目")
    parser.add_argument("--base", default=None, help="对比基准 ref（默认自动解析 PR base）")
    args = parser.parse_args()

    base_ref = _resolve_base_ref(args.base)
    if base_ref is None:
        print(f"[arch_lint] FAIL: 无法解析基准 ref: {args.base}")
        return 1

    violations: list[Violation] = []
    violations.extend(check_docs_sync())

    for folder in ("src", "tests"):
        base = ROOT / folder
        if base.exists():
            for py_file in sorted(base.rglob("*.py")):
                violations.extend(check_python_file(py_file))

    violations.extend(check_diff_comments(base_ref))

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

    unique: list[Violation] = []
    seen: set[tuple[str, int, str]] = set()
    for v in violations:
        key = (v.file, v.line, v.rule)
        if key not in seen:
            seen.add(key)
            unique.append(v)
    violations = unique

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
