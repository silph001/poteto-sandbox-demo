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
from http import HTTPStatus
from pathlib import Path
from typing import Any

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


def _git_changed_files(base_ref: str = "HEAD") -> set[str]:
    out: set[str] = set()
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if len(line) >= 4:
                    path_part = line[3:].strip().split(" -> ")[-1]
                    out.add(path_part.replace("\\", "/"))
    except FileNotFoundError:
        pass
    target = "HEAD" if base_ref == "HEAD" else _merge_base(base_ref)
    proc = _git(["diff", "--name-only", target])
    if proc and proc.returncode == 0:
        for line in proc.stdout.splitlines():
            rel = line.strip().replace("\\", "/")
            if rel:
                out.add(rel)
    for rel in _untracked_py_files():
        out.add(rel)
    return out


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


_STATUS_DOMAIN = frozenset(range(100, 600))
_ALL_4XX = frozenset(range(400, 500))
_HTTP_STATUS_INT = {member.name: int(member.value) for member in HTTPStatus}
_STATUS_ATTRS = {"status_code", "status", "code"}
_STATUS_NAMES = {"status_code", "code"}
_EXEMPT_EXCEPTIONS = {"KeyboardInterrupt", "SystemExit", "GeneratorExit"}
_LOGGER_METHODS = {
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "exception",
    "critical",
    "fatal",
    "log",
}


def _http_status_int(node: ast.AST) -> int | None:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, int):
            return None
        return int(node.value)
    if isinstance(node, ast.Attribute):
        if node.attr == "value":
            return _http_status_int(node.value)
        if node.attr in _HTTP_STATUS_INT:
            return _HTTP_STATUS_INT[node.attr]
    return None


def _is_status_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in _STATUS_ATTRS
    if isinstance(node, ast.Name):
        return node.id in _STATUS_NAMES
    return False


def _contains_status_expr(node: ast.AST) -> bool:
    return any(
        isinstance(sub, (ast.Attribute, ast.Name)) and _is_status_expr(sub)
        for sub in ast.walk(node)
    )


def _eval_status_int_expr(node: ast.AST, code: int) -> int | None:
    literal = _http_status_int(node)
    if literal is not None:
        return literal
    if _is_status_expr(node):
        return code
    if isinstance(node, ast.BinOp):
        left = _eval_status_int_expr(node.left, code)
        right = _eval_status_int_expr(node.right, code)
        if left is None or right is None:
            return None
        if isinstance(node.op, ast.FloorDiv):
            return left // right if right else None
        if isinstance(node.op, ast.Mod):
            return left % right if right else None
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
    return None


def _code_container(node: ast.AST) -> frozenset[int] | None:
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Name) and func.id == "range":
            values: list[int] = []
            for arg in node.args:
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, int)
                    and not isinstance(arg.value, bool)
                ):
                    values.append(int(arg.value))
                else:
                    return None
            if 1 <= len(values) <= 3:
                return frozenset(range(*values))
            return None
        return None
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out: set[int] = set()
        for elt in node.elts:
            if (
                isinstance(elt, ast.Constant)
                and isinstance(elt.value, int)
                and not isinstance(elt.value, bool)
            ):
                out.add(int(elt.value))
            else:
                return None
        return frozenset(out)
    return None


def _compare_sets(
    left_node: ast.AST, op: ast.cmpop, right_node: ast.AST
) -> tuple[frozenset[int], frozenset[int]]:
    horizon = (frozenset(_STATUS_DOMAIN), frozenset(_STATUS_DOMAIN))
    if not (_contains_status_expr(left_node) or _contains_status_expr(right_node)):
        return horizon
    if isinstance(op, (ast.Is, ast.IsNot)):
        if isinstance(left_node, ast.Constant) and left_node.value is None:
            other = right_node
        elif isinstance(right_node, ast.Constant) and right_node.value is None:
            other = left_node
        else:
            return horizon
        if not _contains_status_expr(other):
            return horizon
        if isinstance(op, ast.Is):
            return (frozenset(), frozenset(_STATUS_DOMAIN))
        return (frozenset(_STATUS_DOMAIN), frozenset())
    if isinstance(op, (ast.In, ast.NotIn)):
        if not (_contains_status_expr(left_node) and not _contains_status_expr(right_node)):
            return horizon
        container = _code_container(right_node)
        if container is None:
            return horizon
        true_set: set[int] = set()
        false_set: set[int] = set()
        for code in _STATUS_DOMAIN:
            value = _eval_status_int_expr(left_node, code)
            if value is None:
                return horizon
            hit = value in container
            if isinstance(op, ast.NotIn):
                hit = not hit
            (true_set if hit else false_set).add(code)
        return (frozenset(true_set), frozenset(false_set))
    true_set = set()
    false_set = set()
    for code in _STATUS_DOMAIN:
        left = _eval_status_int_expr(left_node, code)
        right = _eval_status_int_expr(right_node, code)
        if left is None or right is None:
            return horizon
        if isinstance(op, ast.Eq):
            hit = left == right
        elif isinstance(op, ast.NotEq):
            hit = left != right
        elif isinstance(op, ast.Lt):
            hit = left < right
        elif isinstance(op, ast.LtE):
            hit = left <= right
        elif isinstance(op, ast.Gt):
            hit = left > right
        elif isinstance(op, ast.GtE):
            hit = left >= right
        else:
            return horizon
        (true_set if hit else false_set).add(code)
    return (frozenset(true_set), frozenset(false_set))


def _eval_cond(node: ast.AST) -> tuple[frozenset[int], frozenset[int]]:
    horizon = frozenset(_STATUS_DOMAIN)
    if isinstance(node, ast.BoolOp):
        parts = [_eval_cond(value) for value in node.values]
        if isinstance(node.op, ast.And):
            true_set = horizon
            false_set: frozenset[int] = frozenset()
            for part_true, part_false in parts:
                true_set = true_set & part_true
                false_set = false_set | part_false
            return (frozenset(true_set), frozenset(false_set))
        true_set = frozenset()
        false_set = horizon
        for part_true, part_false in parts:
            true_set = true_set | part_true
            false_set = false_set & part_false
        return (frozenset(true_set), frozenset(false_set))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        true_set, false_set = _eval_cond(node.operand)
        return (false_set, true_set)
    if isinstance(node, ast.Compare):
        parts = []
        current = node.left
        for op, comparator in zip(node.ops, node.comparators):
            parts.append(_compare_sets(current, op, comparator))
            current = comparator
        true_set = horizon
        false_set = frozenset()
        for part_true, part_false in parts:
            true_set = true_set & part_true
            false_set = false_set | part_false
        return (frozenset(true_set), frozenset(false_set))
    return (horizon, horizon)


def _cond_sets(node: ast.AST) -> tuple[frozenset[int], frozenset[int]] | None:
    if not _contains_status_expr(node):
        return None
    return _eval_cond(node)


def _is_empty_value(node: ast.AST | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or value is False or value == "" or value == b"":
            return True
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
            return True
        return False
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)) and not node.elts:
        return True
    if isinstance(node, ast.Dict) and not node.keys:
        return True
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id
        in {"list", "dict", "set", "tuple", "str", "bytes", "bytearray", "frozenset"}
        and not node.args
        and not node.keywords
    ):
        return True
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.Or):
            return all(_is_empty_value(value) for value in node.values)
        if isinstance(node.op, ast.And):
            return any(_is_empty_value(value) for value in node.values)
    if isinstance(node, ast.IfExp):
        return _is_empty_value(node.body) and _is_empty_value(node.orelse)
    return False


def _is_empty_return(node: ast.AST) -> bool:
    if isinstance(node, ast.Return):
        return _is_empty_value(node.value)
    return _is_empty_value(node)


def _is_trivial_assert(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and bool(node.value)


def _receiver_text(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id.lower()
    if isinstance(node, ast.Attribute):
        return f"{_receiver_text(node.value)}.{node.attr}".lower()
    if isinstance(node, ast.Call):
        return _receiver_text(node.func)
    return ""


def _is_handling_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id.lower() in {"print", "warn", "exit", "quit"}
    if not isinstance(func, ast.Attribute):
        return False
    attr = func.attr.lower()
    receiver = _receiver_text(func.value)
    if attr == "raise_for_status":
        return True
    if attr in _LOGGER_METHODS and "log" in receiver:
        return True
    if attr in {"exit", "_exit"} and ("sys" in receiver or "os" in receiver):
        return True
    if attr in {"warn", "print_exc", "print"}:
        return True
    if attr in {
        "write",
        "writelines",
        "respond",
        "notify",
        "alert",
        "emit",
        "report",
        "record",
    }:
        return True
    return "send" in attr


def _is_handler_call(node: ast.Call) -> bool:
    return _is_handling_call(node)


def _is_suppress_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr == "suppress"
    if isinstance(func, ast.Name):
        return func.id == "suppress"
    return False


def _handler_type_names(handler: ast.ExceptHandler) -> list[str]:
    node = handler.type
    if node is None:
        return []
    names: list[str] = []

    def collect(current: ast.AST) -> None:
        if isinstance(current, ast.Tuple):
            for elt in current.elts:
                collect(elt)
        elif isinstance(current, ast.Name):
            names.append(current.id)
        elif isinstance(current, ast.Attribute):
            names.append(current.attr)
        else:
            names.append("")

    collect(node)
    return names


def _handler_exempt(handler: ast.ExceptHandler) -> bool:
    names = _handler_type_names(handler)
    return bool(names) and all(name in _EXEMPT_EXCEPTIONS for name in names)


def _catches_http(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names = _handler_type_names(handler)
    return any(name in {"HTTPError", "Exception", "BaseException"} for name in names)


def _pattern_irrefutable(pattern: ast.AST) -> bool:
    if isinstance(pattern, ast.MatchAs) and pattern.pattern is None:
        return True
    if isinstance(pattern, ast.MatchOr):
        return any(_pattern_irrefutable(item) for item in pattern.patterns)
    return False


def _pattern_codes(pattern: ast.AST) -> frozenset[int]:
    if isinstance(pattern, ast.MatchValue):
        value = _http_status_int(pattern.value)
        if value is not None:
            return frozenset({value}) if value in _STATUS_DOMAIN else frozenset()
        if isinstance(pattern.value, ast.Constant):
            return frozenset()
        return frozenset(_STATUS_DOMAIN)
    if isinstance(pattern, ast.MatchSingleton):
        return frozenset()
    if isinstance(pattern, ast.MatchAs):
        if pattern.pattern is None:
            return frozenset(_STATUS_DOMAIN)
        return _pattern_codes(pattern.pattern)
    if isinstance(pattern, ast.MatchOr):
        out: frozenset[int] = frozenset()
        for item in pattern.patterns:
            out |= _pattern_codes(item)
        return out
    return frozenset(_STATUS_DOMAIN)


def _flow_stmts(
    stmts: list[ast.stmt],
    initial_handled: bool = False,
    in_loop: bool = False,
) -> set[tuple[str, bool]]:
    outcomes: set[tuple[str, bool]] = {("fall", initial_handled)}
    for stmt in stmts:
        next_out: set[tuple[str, bool]] = set()
        for kind, handled in outcomes:
            if kind != "fall":
                next_out.add((kind, handled))
            else:
                next_out.update(_flow_stmt(stmt, handled, in_loop))
        outcomes = next_out
    return outcomes


def _flow_finally_generic(
    base: set[tuple[str, bool]],
    finalbody: list[ast.stmt],
    in_loop: bool,
) -> set[tuple[str, bool]]:
    combined: set[tuple[str, bool]] = set()
    for kind, handled in base:
        fin_out = _flow_stmts(finalbody, False, in_loop)
        fin_falls = [fh for fk, fh in fin_out if fk == "fall"]
        fin_terms = {(fk, fh) for fk, fh in fin_out if fk != "fall"}
        for fh in fin_falls:
            combined.add((kind, handled or fh))
        combined |= fin_terms
    return combined


def _flow_stmt(stmt: ast.stmt, handled: bool, in_loop: bool) -> set[tuple[str, bool]]:
    if isinstance(stmt, ast.Expr):
        if isinstance(stmt.value, ast.Call) and _is_handling_call(stmt.value):
            return {("fall", True)}
        return {("fall", handled)}
    if isinstance(stmt, ast.Raise):
        return {("raise", handled)}
    if isinstance(stmt, ast.Assert):
        if _is_trivial_assert(stmt.test):
            return {("fall", handled)}
        return {("fall", True)}
    if isinstance(stmt, ast.Return):
        if _is_empty_value(stmt.value):
            return {("ret_empty", handled)}
        return {("ret_value", True)}
    if isinstance(stmt, ast.Break):
        return {("break", handled)}
    if isinstance(stmt, ast.Continue):
        return {("continue", handled)}
    if isinstance(stmt, ast.If):
        body_out = _flow_stmts(stmt.body, handled, in_loop)
        if stmt.orelse:
            else_out = _flow_stmts(stmt.orelse, handled, in_loop)
        else:
            else_out = {("fall", handled)}
        return body_out | else_out
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        body_out = _flow_stmts(stmt.body, handled, in_loop)
        if any(_is_suppress_call(item.context_expr) for item in stmt.items):
            return {
                ("fall", h) if kind == "raise" else (kind, h)
                for kind, h in body_out
            }
        return body_out
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        body_out = _flow_stmts(stmt.body, handled, in_loop)
        result = {item for item in body_out if item[0] != "fall"}
        falls = [item[1] for item in body_out if item[0] == "fall"]
        if stmt.orelse:
            for fall_handled in falls:
                result |= _flow_stmts(stmt.orelse, fall_handled, in_loop)
        else:
            result |= {("fall", fall_handled) for fall_handled in falls}
        for handler in stmt.handlers:
            result |= _flow_stmts(handler.body, handled, in_loop)
        if stmt.finalbody:
            result = _flow_finally_generic(result, stmt.finalbody, in_loop)
        return result
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        body_out = _flow_stmts(stmt.body, handled, True)
        result: set[tuple[str, bool]] = set()
        for kind, item_handled in body_out:
            if kind in {"break", "continue"}:
                result.add(("fall", item_handled))
            else:
                result.add((kind, item_handled))
        result.add(("fall", handled))
        if stmt.orelse:
            result |= _flow_stmts(stmt.orelse, handled, in_loop)
        return result
    if isinstance(stmt, ast.Match):
        result = set()
        irrefutable = False
        for case in stmt.cases:
            result |= _flow_stmts(case.body, handled, in_loop)
            if case.guard is None and _pattern_irrefutable(case.pattern):
                irrefutable = True
        if not irrefutable:
            result.add(("fall", handled))
        return result
    return {("fall", handled)}


def _is_silent_outcomes(outcomes: set[tuple[str, bool]]) -> bool:
    for kind, handled in outcomes:
        if kind in {"raise", "ret_value"} or handled:
            continue
        return True
    return False


def _body_has_handling(body: list[ast.stmt]) -> bool:
    return not _is_silent_outcomes(_flow_stmts(body))


def _emit4_branch_silent(
    outcomes: set[tuple[str, frozenset[int], bool]],
    lineno: int,
    emit: Any,
) -> set[tuple[str, frozenset[int], bool]]:
    cleaned: set[tuple[str, frozenset[int], bool]] = set()
    for kind, statuses, handled in outcomes:
        if kind in {"fall", "break", "continue"} and statuses and not handled:
            emit(statuses, lineno)
            cleaned.add((kind, frozenset(), handled))
        else:
            cleaned.add((kind, statuses, handled))
    return cleaned


def _flow4_stmts(
    stmts: list[ast.stmt],
    incoming: frozenset[int],
    emit: Any,
    initial_handled: bool = False,
) -> set[tuple[str, frozenset[int], bool]]:
    states: set[tuple[frozenset[int], bool]] = {(incoming, initial_handled)}
    terminals: set[tuple[str, frozenset[int], bool]] = set()
    for stmt in stmts:
        next_states: set[tuple[frozenset[int], bool]] = set()
        for active, handled in states:
            for kind, statuses, item_handled in _flow4_stmt(stmt, active, handled, emit):
                if kind == "fall":
                    next_states.add((statuses, item_handled))
                else:
                    terminals.add((kind, statuses, item_handled))
        states = next_states
        if not states:
            break
    outcomes = set(terminals)
    for active, handled in states:
        outcomes.add(("fall", active, handled))
    return outcomes


def _flow4_match(
    stmt: ast.Match,
    active: frozenset[int],
    handled: bool,
    emit: Any,
) -> set[tuple[str, frozenset[int], bool]]:
    if _is_status_expr(stmt.subject):
        base = active if active else _ALL_4XX
        remaining = frozenset(base)
        outcomes: set[tuple[str, frozenset[int], bool]] = set()
        for case in stmt.cases:
            codes = _pattern_codes(case.pattern)
            matched = frozenset(codes & remaining)
            body_out = _flow4_stmts(case.body, matched, emit, initial_handled=handled)
            if matched:
                body_out = _emit4_branch_silent(body_out, stmt.lineno, emit)
            outcomes |= body_out
            if case.guard is None:
                remaining = remaining - matched
            else:
                outcomes.add(("fall", matched, handled))
        if remaining:
            outcomes.add(("fall", remaining, False))
        return outcomes
    outcomes = set()
    irrefutable = False
    for case in stmt.cases:
        outcomes |= _flow4_stmts(case.body, active, emit, initial_handled=handled)
        if case.guard is None and _pattern_irrefutable(case.pattern):
            irrefutable = True
    if not irrefutable:
        outcomes.add(("fall", active, handled))
    return outcomes


def _flow4_try(
    stmt: ast.Try | ast.TryStar,
    active: frozenset[int],
    handled: bool,
    emit: Any,
) -> set[tuple[str, frozenset[int], bool]]:
    body_out = _flow4_stmts(stmt.body, active, emit, initial_handled=handled)
    result = {item for item in body_out if item[0] != "fall"}
    falls = [
        (statuses, item_handled)
        for kind, statuses, item_handled in body_out
        if kind == "fall"
    ]
    if stmt.orelse:
        for statuses, item_handled in falls:
            result |= _flow4_stmts(
                stmt.orelse, statuses, emit, initial_handled=item_handled
            )
    else:
        result |= {("fall", statuses, item_handled) for statuses, item_handled in falls}
    for handler in stmt.handlers:
        if _catches_http(handler):
            handler_out = _flow4_stmts(
                handler.body, _ALL_4XX, emit, initial_handled=False
            )
            cleaned: set[tuple[str, frozenset[int], bool]] = set()
            for kind, statuses, item_handled in handler_out:
                if (
                    kind in {"fall", "break", "continue"}
                    and statuses
                    and not item_handled
                ):
                    emit(statuses, handler.lineno)
                    cleaned.add((kind, frozenset(), item_handled))
                else:
                    cleaned.add((kind, statuses, item_handled))
            result |= cleaned
        else:
            result |= _flow4_stmts(handler.body, active, emit, initial_handled=handled)
    if stmt.finalbody:
        combined: set[tuple[str, frozenset[int], bool]] = set()
        for kind, statuses, item_handled in result:
            fin_out = _flow4_stmts(stmt.finalbody, statuses, emit, initial_handled=False)
            fin_falls = [
                (f_statuses, f_handled)
                for f_kind, f_statuses, f_handled in fin_out
                if f_kind == "fall"
            ]
            fin_terms = {item for item in fin_out if item[0] != "fall"}
            for f_statuses, f_handled in fin_falls:
                merged_statuses = (statuses | f_statuses) if f_statuses else statuses
                combined.add((kind, merged_statuses, item_handled or f_handled))
            combined |= fin_terms
        result = combined
    return result


def _flow4_stmt(
    stmt: ast.stmt,
    active: frozenset[int],
    handled: bool,
    emit: Any,
) -> set[tuple[str, frozenset[int], bool]]:
    if isinstance(stmt, ast.Expr):
        if isinstance(stmt.value, ast.Call) and _is_handling_call(stmt.value):
            return {("fall", frozenset(), False)}
        return {("fall", active, handled)}
    if isinstance(stmt, ast.Raise):
        return {("raise", active, handled)}
    if isinstance(stmt, ast.Assert):
        if _is_trivial_assert(stmt.test):
            return {("fall", active, handled)}
        return {("fall", frozenset(), handled)}
    if isinstance(stmt, ast.Return):
        if _is_empty_value(stmt.value):
            if active and not handled:
                emit(active, stmt.lineno)
            return {("ret_empty", active, handled)}
        return {("ret_value", frozenset(), True)}
    if isinstance(stmt, ast.Break):
        return {("break", active, handled)}
    if isinstance(stmt, ast.Continue):
        return {("continue", active, handled)}
    if isinstance(stmt, ast.If):
        sets = _cond_sets(stmt.test)
        if sets is not None:
            base = active if active else _ALL_4XX
            true_set = frozenset(sets[0] & base)
            false_set = frozenset(sets[1] & base)
            true_out = _flow4_stmts(
                stmt.body, true_set, emit, initial_handled=handled
            )
            if true_set:
                true_out = _emit4_branch_silent(true_out, stmt.lineno, emit)
            if stmt.orelse:
                false_out = _flow4_stmts(
                    stmt.orelse, false_set, emit, initial_handled=handled
                )
                if false_set:
                    false_out = _emit4_branch_silent(false_out, stmt.lineno, emit)
            else:
                false_out = {("fall", false_set, handled)}
            return true_out | false_out
        true_out = _flow4_stmts(stmt.body, active, emit, initial_handled=handled)
        if stmt.orelse:
            false_out = _flow4_stmts(
                stmt.orelse, active, emit, initial_handled=handled
            )
        else:
            false_out = {("fall", active, handled)}
        return true_out | false_out
    if isinstance(stmt, ast.Match):
        return _flow4_match(stmt, active, handled, emit)
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        body_out = _flow4_stmts(stmt.body, active, emit, initial_handled=handled)
        if any(_is_suppress_call(item.context_expr) for item in stmt.items):
            return {
                ("fall", statuses, item_handled)
                if kind == "raise"
                else (kind, statuses, item_handled)
                for kind, statuses, item_handled in body_out
            }
        return body_out
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        return _flow4_try(stmt, active, handled, emit)
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        body_out = _flow4_stmts(stmt.body, active, emit, initial_handled=handled)
        result: set[tuple[str, frozenset[int], bool]] = set()
        for kind, statuses, item_handled in body_out:
            if kind in {"break", "continue"}:
                result.add(("fall", statuses, item_handled))
            else:
                result.add((kind, statuses, item_handled))
        result.add(("fall", active, handled))
        if stmt.orelse:
            result |= _flow4_stmts(
                stmt.orelse, active, emit, initial_handled=handled
            )
        return result
    return {("fall", active, handled)}


def _check_4xx(rel: str, tree: ast.AST) -> list[Violation]:
    violations: list[Violation] = []

    def emit(statuses: frozenset[int], lineno: int) -> None:
        in_4xx = sorted(code for code in statuses if 400 <= code <= 499)
        if not in_4xx:
            return
        violations.append(
            Violation(
                file=rel,
                line=lineno,
                rule="BAN_SILENT_4XX",
                symbol=f"http4xx:{lineno}",
                message=f"禁止静默吞掉 HTTP 4xx 状态分支（涉及状态码示例: {in_4xx[:4]}）",
                fix_hint="显式 raise、记录告警日志或返回明确的错误响应，不要静默 pass 或返回空值。",
            )
        )

    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _flow4_stmts(node.body, frozenset(), emit)
    return violations


def _check_silent_errors(
    rel: str,
    tree: ast.AST,
    is_test: bool = False,
) -> list[Violation]:
    violations: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and not _handler_exempt(node):
            if not _body_has_handling(node.body):
                violations.append(
                    Violation(
                        file=rel,
                        line=node.lineno,
                        rule="BAN_SILENT_EXCEPT",
                        symbol=f"except:{node.lineno}",
                        message="检测到静默吞错的 except 处理器（无 raise、日志或明确错误响应）",
                        fix_hint=(
                            "显式 raise、记录日志或返回明确的错误响应，"
                            "禁止空 pass 或空值返回。"
                        ),
                    )
                )
    violations.extend(_check_4xx(rel, tree))
    return violations


def check_baseline_tamper(base_ref: str) -> list[Violation]:
    if not base_ref or base_ref == "HEAD" or not _ref_exists(base_ref):
        return []
    target = _merge_base(base_ref)
    proc = _git(["show", f"{target}:.arch_lint_baseline.json"])
    base_raw = proc.stdout if proc and proc.returncode == 0 else ""
    try:
        base_items = json.loads(base_raw) if base_raw.strip() else []
    except json.JSONDecodeError:
        base_items = []
    if not isinstance(base_items, list):
        base_items = []
    base_fps = {
        item.get("fingerprint") for item in base_items if isinstance(item, dict)
    }
    head_items: Any = []
    if BASELINE_FILE.exists():
        try:
            head_items = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            head_items = []
    if not isinstance(head_items, list):
        head_items = []
    violations: list[Violation] = []
    for item in head_items:
        if not isinstance(item, dict):
            continue
        fingerprint = item.get("fingerprint")
        if fingerprint and fingerprint not in base_fps:
            violations.append(
                Violation(
                    file=".arch_lint_baseline.json",
                    line=1,
                    rule="BASELINE_NEW_ENTRY",
                    symbol=str(fingerprint),
                    message="禁止通过新增 .arch_lint_baseline.json 存量豁免绕过架构门禁",
                    fix_hint="移除新增基线条目并修复对应违规，不得扩大存量基线。",
                )
            )
    return violations


def check_python_file(path: Path) -> list[Violation]:
    rel = path.relative_to(ROOT).as_posix()
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    violations: list[Violation] = []

    if len(lines) > 400:
        violations.append(
            Violation(
                file=rel,
                line=401,
                rule="FILE_TOO_LARGE",
                symbol=rel,
                message=f"{rel} 共 {len(lines)} 行，超过 400 行硬红线",
                fix_hint="按业务职责拆分为独立模块文件（单文件 <= 400 行）。",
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

    violations.extend(_check_silent_errors(rel, tree))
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
    violations.extend(check_baseline_tamper(base_ref))

    baseline = load_baseline()
    changed_files = _git_changed_files(base_ref)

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
