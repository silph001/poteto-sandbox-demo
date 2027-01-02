#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import operator
import os
import re
import subprocess
import sys
import tokenize
from http import HTTPStatus
from pathlib import Path
from typing import Any, NamedTuple

BASELINE_FILE = (ROOT := Path(__file__).resolve().parent.parent) / ".arch_lint_baseline.json"
DIR_RE, TKT_RE = re.compile(r"noqa|type:\s*ignore", re.I), re.compile(r"ticket:\s*\S+|#\d+", re.I)
WHY_RE, ENC_RE = re.compile(r"^#\s*why:", re.I), re.compile(r"^#.*?coding[:=][ \t]*[-\w.]+", re.I)
SQL_RE = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE)\b.*\b(FROM|INTO|SET)\b", re.I)
CHAT_RE = re.compile(
    r"刚才|上次|根据(讨论|对话|反馈|要求)|按(用户|评审|上轮)要求|如前所述|本轮|本次(修改|改动|修复)"
    r"|\b(as requested|per (our )?(discussion|chat|review)|in the previous turn"
    r"|chat history|as discussed|changed from .* to)\b", re.I)
WARN_LINES, MAX_LINES, MAX_DOC_L, MAX_DOC_C, MAX_WHY = 400, 650, 2, 120, 2
_SZ_PFX, _SZ_SFX = ("tests/",), ("_pb2.py", "_pb2_grpc.py", "_generated.py", ".generated.py")
_EFS, _DOM, _4XX = frozenset(), frozenset(range(100, 600)), frozenset(range(400, 500))
_EXEMPT = {"KeyboardInterrupt", "SystemExit", "GeneratorExit"}
_HTTP = {m.name: int(m.value) for m in HTTPStatus}
_ST_A, _ST_N = {"status_code", "status", "code"}, {"status_code", "code"}
_LOG_M = "debug info warning warn error exception critical fatal log".split()
_HDL_A = "warn print_exc print write writelines respond notify alert emit report record".split()
_EMPTY_C = "list dict set tuple str bytes bytearray frozenset".split()
_BOPS: dict[type[ast.operator], Any] = {
    ast.FloorDiv: lambda a, b: a // b if b else None, ast.Mod: lambda a, b: a % b if b else None,
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul}
_COPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
    ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}
_R = {
    "D_MISS": ("DOCS_MISSING", "缺少 {sym}", "恢复 {sym} 并保持双份一致。"),
    "D_LINK": ("DOCS_NO_SYMLINK", "{sym} 禁软链", "删除软链改为普通文件。"),
    "D_LONG": ("DOCS_TOO_LONG", "{sym} 共{n}行(>80)", "精简至<=80行，规矩下沉 lint。"),
    "D_SYNC": ("DOCS_SYNC_MISMATCH", "文档不一致", "执行 cp AGENTS.md CLAUDE.md。"),
    "S_EXC": ("BAN_SILENT_EXCEPT", "静默吞错 except", "第{ln}行改为 raise 或 logger.exception。"),
    "S_4XX": ("BAN_SILENT_4XX", "静默吞 4xx({ex})", "第{ln}行调 raise_for_status/logger。"),
    "B_NEW": ("BASELINE_NEW_ENTRY", "禁增基线豁免", "删除新增指纹 {sym} 并修复违规。"),
    "BIG": ("FILE_TOO_LARGE", "{sym} 共{n}行(>650)", "拆分 {sym}(超{over}行)至<=650行。"),
    "SYN": ("SYNTAX_ERROR", "语法错误: {msg}", "修复第{ln}行语法错误后重跑 lint。"),
    "C_IMP": ("CORE_NO_WEBUI_IMPORT", "反向导入 '{sym}'", "第{ln}行移除 '{sym}' 导入。"),
    "EVAL": ("BAN_EVAL_EXEC", "禁调 {sym}()", "第{ln}行删除 {sym}() 改 json.loads。"),
    "SH": ("BAN_SHELL_TRUE", "禁 shell=True", "第{ln}行移除 shell=True 改 argv 列表。"),
    "SQL": ("WEBUI_NO_RAW_SQL", "webui 禁写裸 SQL", "第{ln}行改调用 TaskService。"),
    "IGN": ("BAN_UNTICKETED_IGNORE", "禁无工单忽略", "修复第{ln}行根因或追加 ticket:123。"),
    "CHAT": ("BAN_NEW_COMMENT", "禁对话历史注释", "删第{ln}行，仅留 '# WHY: 技术原因'。"),
    "WHY": ("BAN_NEW_COMMENT", "连续 '# WHY:' 超2行", "第{rs}-{re}行合并压至<=2行。"),
    "CMT": ("BAN_NEW_COMMENT", "禁新增 '#' 注释", "删第{ln}行或改为 '# WHY: 技术原因'。"),
    "DOC": ("DOCSTRING_TOO_LONG", "docstring {nl}行/{nc}字", "精简第{ln}行<=2行且<=120字。"),
    "FSTR": ("BAN_FLOATING_STRING_COMMENT", "禁悬浮字符串", "删第{ln}行或改 '# WHY: 原因'。")}
FS, Out = frozenset[int], set[tuple[str, frozenset[int], bool]]
class Violation(NamedTuple("V", [("file", str), ("line", int), ("rule", str), ("symbol", str),
                                 ("message", str), ("fix_hint", str)])):
    def fingerprint(self) -> str:
        return hashlib.sha256(f"{self[0]}|{self[2]}|{self[3]}".encode()).hexdigest()[:16]
    def to_baseline_entry(self) -> dict[str, str]:
        return dict(file=self[0], rule=self[2], symbol=self[3], fingerprint=self.fingerprint())
def _mk(f: str, ln: int, k: str, sym: str, **kw: Any) -> Violation:
    return Violation(f, ln, _R[k][0], sym, _R[k][1].format(ln=ln, sym=sym, **kw),
                     _R[k][2].format(ln=ln, sym=sym, **kw))
def _gl(args: list[str]) -> tuple[int, str]:
    try:
        return ((p := subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
                 ).returncode, p.stdout)
    except FileNotFoundError:
        return (1, "")
def _target(ref: str) -> str:
    rc, o = (1, "") if ref == "HEAD" else _gl(["merge-base", ref, "HEAD"])
    return o.strip() if not rc and o.strip() else ref
def _eval_int(n: ast.AST, c: int) -> int | None:
    if (lit := _st_int(n)) is not None or _is_st(n):
        return c if lit is None else lit
    fn = _BOPS.get(type(n.op)) if isinstance(n, ast.BinOp) else None
    a, b = (_eval_int(n.left, c), _eval_int(n.right, c)) if fn else (None, None)
    return fn(a, b) if fn and a is not None and b is not None else None
def _resolve_base(exp: str | None) -> str | None:
    def ok(r: str) -> bool:
        return _gl(["rev-parse", "--verify", "-q", f"{r}^{{commit}}"])[0] == 0
    if exp:
        return next((c for c in (exp, f"origin/{exp}") if ok(c)), None)
    eb, br = os.environ.get("GITHUB_BASE_REF", "").strip(), _gl(
        ["rev-parse", "--abbrev-ref", "HEAD"])[1].strip()
    cs = (f"origin/{eb}", eb, "origin/main", "main") if eb else (
        ("origin/main", "main") if br != "main" else ())
    return next((c for c in cs if ok(c)), "HEAD")
def _untracked() -> list[str]:
    rc, o = _gl(["ls-files", "--others", "--exclude-standard"])
    return sorted(r for x in ([] if rc else o.splitlines()) if (
        r := x.strip().replace("\\", "/")).endswith(".py") and r.startswith(("src/", "tests/")))
def _changed(br: str) -> set[str]:
    return set(_untracked()) | {
        (ln[3:].strip().split(" -> ")[-1] if st else ln.strip()).replace("\\", "/")
        for st, cmd in ((1, ["status", "--porcelain"]), (0, ["diff", "--name-only", _target(br)]))
        for rc, txt in [_gl(cmd)] if not rc for ln in txt.splitlines() if (st < 1 or len(ln) >= 4)}
def _added(base_ref: str) -> dict[str, list[tuple[int, str]]]:
    res, cur, n = {}, None, 0
    for ln in _gl(["diff", "-U0", _target(base_ref)])[1].splitlines():
        if ln.startswith("+++ b/"):
            res.setdefault(cur := ln[6:].strip(), [])
        elif ln.startswith("@@ "):
            n = int(m.group(1)) if (m := re.search(r"\+(\d+)", ln)) else 1
        elif ln.startswith("diff --git "):
            cur = None
        elif cur and ln.startswith("+") and not ln.startswith("+++"):
            res[cur].append((n, ln[1:]))
            n += 1
    return {**res, **{r: list(enumerate((ROOT / r).read_text("utf-8", "replace").splitlines(), 1))
                      for r in _untracked() if (ROOT / r).is_file()}}
def _comments(text: str) -> list[tokenize.TokenInfo]:
    try:
        return [t for t in tokenize.generate_tokens(io.StringIO(text).readline)
                if t.type == tokenize.COMMENT]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return []
def check_docs_sync() -> list[Violation]:
    a, c = ROOT / "AGENTS.md", ROOT / "CLAUDE.md"
    if (m := next((d.name for d in (a, c) if not d.exists()), None)):
        return [_mk(m, 1, "D_MISS", m)]
    out = [_mk(d.name, 1, "D_LINK", d.name) for d in (a, c) if d.is_symlink()] + [
        _mk(d.name, 81, "D_LONG", d.name, n=n) for d in (a, c)
        if (n := len(d.read_text("utf-8").splitlines())) > 80]
    return out + ([] if a.read_bytes() == c.read_bytes() else [
        _mk("CLAUDE.md", 1, "D_SYNC", "AGENTS==CLAUDE")])
def _is_st(n: ast.AST) -> bool:
    return (n.attr in _ST_A if isinstance(n, ast.Attribute) else
            isinstance(n, ast.Name) and n.id in _ST_N)
def _st_int(n: ast.AST, http: bool = True) -> int | None:
    return int(n.value) if isinstance(n, ast.Constant) and type(n.value) is int else (
        (_st_int(n.value) if n.attr == "value" else _HTTP.get(n.attr))
        if http and isinstance(n, ast.Attribute) else None)
def _box(n: ast.AST) -> FS | None:
    r = isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "range"
    raw = n.args if r else (n.elts if isinstance(n, (ast.List, ast.Tuple, ast.Set)) else None)
    vs = [_st_int(a, False) for a in raw] if raw and (not r or 0 < len(raw) < 4) else (
        [] if raw is not None and not r else [None])
    return frozenset(range(*vs) if r else vs) if None not in vs else None
def _cmp_sets(lv: ast.AST, op: ast.cmpop, rv: ast.AST) -> tuple[FS, FS]:
    hl, hr = any(_is_st(s) for s in ast.walk(lv)), any(_is_st(s) for s in ast.walk(rv))
    if not (hl or hr):
        return (_DOM, _DOM)
    if isinstance(op, (ast.Is, ast.IsNot)):
        o = rv if isinstance(lv, ast.Constant) and lv.value is None else (
            lv if isinstance(rv, ast.Constant) and rv.value is None else None)
        ok = o is not None and any(_is_st(s) for s in ast.walk(o))
        return ((_EFS, _DOM) if isinstance(op, ast.Is) else (_DOM, _EFS)) if ok else (_DOM, _DOM)
    if isinstance(op, (ast.In, ast.NotIn)):
        b, neg = (_box(rv) if hl and not hr else None), isinstance(op, ast.NotIn)
        ps = [(c, _eval_int(lv, c)) for c in _DOM] if b is not None else []
        ok = bool(ps) and all(v is not None for _, v in ps)
        ts = frozenset(c for c, v in ps if (v not in b if neg else v in b)) if ok else _EFS
        return (ts, _DOM - ts) if ok else (_DOM, _DOM)
    fn, ps3 = _COPS.get(type(op)), [(c, _eval_int(lv, c), _eval_int(rv, c)) for c in _DOM]
    ok = fn is not None and all(a is not None and b is not None for _, a, b in ps3)
    return (ts := frozenset(c for c, a, b in ps3 if fn(a, b)), _DOM - ts) if ok else (_DOM, _DOM)
def _eval_cond(n: ast.AST) -> tuple[FS, FS]:
    if isinstance(n, ast.BoolOp):
        ts, fs = zip(*(_eval_cond(v) for v in n.values))
        return (_DOM.intersection(*ts), _EFS.union(*fs)) if isinstance(n.op, ast.And) else (
            _EFS.union(*ts), _DOM.intersection(*fs))
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
        return _eval_cond(n.operand)[::-1]
    ps = [_cmp_sets(a, o, b) for a, o, b in zip(
        [n.left, *n.comparators], n.ops, n.comparators)] if isinstance(n, ast.Compare) else ()
    return (_DOM.intersection(*(p[0] for p in ps)), _EFS.union(*(p[1] for p in ps))) if ps else (
        _DOM, _DOM)
def _is_empty(n: ast.AST | None) -> bool:
    if n is None or (isinstance(n, (ast.List, ast.Tuple, ast.Set, ast.Dict))
                     and not (n.keys if isinstance(n, ast.Dict) else n.elts)):
        return True
    if isinstance(n, ast.Constant):
        return n.value in (None, False, "", b"") or (type(n.value) in (int, float) and n.value == 0)
    if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
        return n.func.id in _EMPTY_C and not n.args and not n.keywords
    return ((all if isinstance(n.op, ast.Or) else any)(_is_empty(v) for v in n.values)
            if isinstance(n, ast.BoolOp) else isinstance(n, ast.IfExp)
            and _is_empty(n.body) and _is_empty(n.orelse))
def _recv(n: ast.AST) -> str:
    return (f"{_recv(n.value)}.{n.attr}".lower() if isinstance(n, ast.Attribute) else
            n.id.lower() if isinstance(n, ast.Name) else
            _recv(n.func) if isinstance(n, ast.Call) else "")
def _is_hdl_call(n: ast.Call) -> bool:
    if isinstance(fn := n.func, ast.Name):
        return fn.id.lower() in {"print", "warn", "exit", "quit"}
    a, r = (fn.attr.lower(), _recv(fn.value)) if isinstance(fn, ast.Attribute) else ("", "")
    return bool(a) and (a == "raise_for_status" or a in _HDL_A or "send" in a or (
        a in _LOG_M and "log" in r) or (a in {"exit", "_exit"} and ("sys" in r or "os" in r)))
def _hnames(n: ast.AST | None) -> list[str]:
    return [x for e in n.elts for x in _hnames(e)] if isinstance(n, ast.Tuple) else (
        [n.id if isinstance(n, ast.Name) else getattr(n, "attr", "")] if n else [])
def _pat_codes(p: ast.AST) -> FS:
    if isinstance(p, ast.MatchValue):
        v = _st_int(p.value)
        return (frozenset({v}) if v in _DOM else _EFS) if v is not None else (
            _EFS if isinstance(p.value, ast.Constant) else _DOM)
    return ((_DOM if p.pattern is None else _pat_codes(p.pattern)) if isinstance(p, ast.MatchAs)
            else _EFS.union(*(_pat_codes(i) for i in p.patterns)) if isinstance(p, ast.MatchOr)
            else (_EFS if isinstance(p, ast.MatchSingleton) else _DOM))
def _em(out: Out, ln: int, emit: Any) -> Out:
    return {(k, _EFS, hd) if emit and k in {"fall", "break", "continue"} and st and not hd
            and not emit(st, ln) else (k, st, hd) for k, st, hd in out}
def _flow(stmts: list[ast.stmt], act: FS, h: bool, emit: Any) -> Out:
    states, terms = {(act, h)}, set()
    for s in stmts:
        states = {(st, ih) for a, hd in states for k, st, ih in _flow_s(s, a, hd, emit)
                  if k == "fall" or (terms.add((k, st, ih)) and False)}
        if not states:
            break
    return terms | {("fall", a, hd) for a, hd in states}
def _flow_s(s: ast.stmt, act: FS, h: bool, emit: Any) -> Out:
    t = type(s)
    if t is ast.Expr:
        return {("fall", _EFS, emit is None) if isinstance(s.value, ast.Call)
                and _is_hdl_call(s.value) else ("fall", act, h)}
    if t in (ast.Raise, ast.Break, ast.Continue):
        return {(t.__name__.lower(), act, h)}
    if t is ast.Assert:
        return {("fall", act, h) if isinstance(s.test, ast.Constant) and bool(s.test.value)
                else ("fall", _EFS, emit is None or h)}
    if t is ast.Return:
        return {("ret_value", _EFS, True)} if not _is_empty(s.value) else (
            (emit(act, s.lineno) if emit and act and not h else None) or {("ret_empty", act, h)})
    if t is ast.If:
        if emit and any(_is_st(x) for x in ast.walk(s.test)):
            ts, fs = (m & (act or _4XX) for m in _eval_cond(s.test))
            return _em(_flow(s.body, ts, h, emit), s.lineno, emit) | (
                _em(_flow(s.orelse, fs, h, emit), s.lineno, emit)
                if s.orelse else {("fall", fs, h)})
        return _flow(s.body, act, h, emit) | (
            _flow(s.orelse, act, h, emit) if s.orelse else {("fall", act, h)})
    if t is ast.Match:
        if emit and _is_st(s.subject):
            rem, out = act or _4XX, set()
            for c in s.cases:
                mt = _pat_codes(c.pattern) & rem
                out |= _em(_flow(c.body, mt, h, emit), s.lineno, emit)
                rem = rem - mt if c.guard is None else rem
                out.add(("fall", mt, h)) if c.guard is not None else None
            return out | ({("fall", rem, False)} if rem else set())
        out = set().union(*(_flow(c.body, act, h, emit) for c in s.cases)) if s.cases else set()
        ir = any(c.guard is None and (
            isinstance(c.pattern, ast.MatchAs) and c.pattern.pattern is None
            or isinstance(c.pattern, ast.MatchOr)
            and any(isinstance(i, ast.MatchAs) and i.pattern is None for i in c.pattern.patterns))
            for c in s.cases)
        return out if ir else out | {("fall", act, h)}
    if t in (ast.With, ast.AsyncWith):
        sup = any(isinstance(i.context_expr, ast.Call) and getattr(
            i.context_expr.func, "attr", getattr(i.context_expr.func, "id", "")) == "suppress"
            for i in s.items)
        return {("fall", st, ih) if sup and k == "raise" else (k, st, ih)
                for k, st, ih in _flow(s.body, act, h, emit)}
    if t in (ast.Try, ast.TryStar):
        bo = _flow(s.body, act, h, emit)
        res = {x for x in bo if x[0] != "fall"} | {
            o for k, st, ih in bo if k == "fall"
            for o in (_flow(s.orelse, st, ih, emit) if s.orelse else {("fall", st, ih)})}
        for hd in s.handlers:
            ht = emit and (hd.type is None or any(
                n in {"HTTPError", "Exception", "BaseException"} for n in _hnames(hd.type)))
            sub = _flow(hd.body, _4XX if ht else act, False if ht else h, emit)
            res |= _em(sub, hd.lineno, emit) if ht else sub
        return res if not s.finalbody else {
            o for k, st, ih in res for fo in (_flow(s.finalbody, st, False, emit),)
            for o in ({(k, st | fs if fs else st, ih or fh) for fk, fs, fh in fo if fk == "fall"}
                      | {x for x in fo if x[0] != "fall"})}
    return {("fall", st, ih) if k in {"break", "continue"} else (k, st, ih)
            for k, st, ih in _flow(s.body, act, h, emit)} | {("fall", act, h)} | (
                _flow(s.orelse, act, h, emit) if s.orelse else set()) if t in (
                    ast.For, ast.AsyncFor, ast.While) else {("fall", act, h)}
def _body_has_handling(body: list[ast.stmt]) -> bool:
    return all(k in {"raise", "ret_value"} or hd for k, _, hd in _flow(body, _EFS, False, None))
def _check_silent_errors(rel: str, tree: ast.AST, is_test: bool = False) -> list[Violation]:
    out: list[Violation] = []
    def emit(statuses: FS, ln: int) -> None:
        if (bad := sorted(c for c in statuses if 400 <= c <= 499)):
            out.append(_mk(rel, ln, "S_4XX", f"http4xx:{ln}", ex=bad[:4]))
    for n in ast.walk(tree):
        if isinstance(n, ast.ExceptHandler):
            ns = _hnames(n.type)
            out += [] if (ns and all(x in _EXEMPT for x in ns)) or _body_has_handling(n.body) else [
                _mk(rel, n.lineno, "S_EXC", f"except:{n.lineno}")]
        elif isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _flow(n.body, _EFS, False, emit)
    return out
def _json_list(raw: str) -> list[Any]:
    try:
        return d if isinstance(d := json.loads(raw) if raw.strip() else [], list) else []
    except json.JSONDecodeError:
        return []
def check_baseline_tamper(base_ref: str) -> list[Violation]:
    if not base_ref or base_ref == "HEAD" or _gl(["rev-parse", "--verify", "-q", base_ref])[0]:
        return []
    rc, raw = _gl(["show", f"{_target(base_ref)}:.arch_lint_baseline.json"])
    bfps = {i.get("fingerprint") for i in _json_list("" if rc else raw) if isinstance(i, dict)}
    return [_mk(".arch_lint_baseline.json", 1, "B_NEW", str(fp))
            for i in _json_list(BASELINE_FILE.read_text("utf-8") if BASELINE_FILE.exists() else "")
            if isinstance(i, dict) and (fp := i.get("fingerprint")) and fp not in bfps]
def check_python_file(path: Path, warns: list[tuple[str, int]] | None = None) -> list[Violation]:
    rel, lines = path.relative_to(ROOT).as_posix(), (text := path.read_text("utf-8")).splitlines()
    ex = rel.startswith(_SZ_PFX) or rel.endswith(_SZ_SFX) or "/generated/" in f"/{rel}"
    out = [] if ex or (n := len(lines)) <= MAX_LINES else [
        _mk(rel, MAX_LINES + 1, "BIG", rel, n=n, over=n - MAX_LINES)]
    warns.append((rel, n)) if warns is not None and not ex and WARN_LINES < n <= MAX_LINES else None
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        return out + [_mk(rel, exc.lineno or 1, "SYN", "syntax", msg=exc.msg)]
    ic, iw = rel.startswith("src/core/"), rel.startswith("src/webui/")
    for n in ast.walk(tree):
        if ic and isinstance(n, (ast.Import, ast.ImportFrom)):
            ms = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            out += [_mk(rel, n.lineno, "C_IMP", m) for m in ms
                    if m.startswith(("src.webui", "webui", "cli"))]
        elif isinstance(n, ast.Call):
            if isinstance(n.func, ast.Name) and n.func.id in ("eval", "exec"):
                out.append(_mk(rel, n.lineno, "EVAL", n.func.id))
            out += [_mk(rel, n.lineno, "SH", "shell=True")] if any(
                k.arg == "shell" and isinstance(k.value, ast.Constant)
                and k.value.value is True for k in n.keywords) else []
    return out + [_mk(rel, ln, "SQL", f"line:{ln}") for ln, s in enumerate(lines, 1)
                  if iw and s.strip()[:1] != "#" and SQL_RE.search(s)] + _check_silent_errors(
        rel, tree) + [_mk(rel, t.start[0], "IGN", f"line:{t.start[0]}") for t in _comments(text)
                      if DIR_RE.search(t.string) and not TKT_RE.search(t.string)]
def check_diff_comments(base_ref: str) -> list[Violation]:
    out: list[Violation] = []
    for rel, added in _added(base_ref).items():
        if not rel.endswith(".py") or not rel.startswith(("src/", "tests/")) or not (
                fp := ROOT / rel).is_file():
            continue
        aset, text = {ln for ln, _ in added}, fp.read_text("utf-8", "replace")
        toks, runs, seen_w = _comments(text), {}, set()
        for r in sorted({t.start[0] for t in toks if WHY_RE.match(t.string.strip())}):
            runs.setdefault(r, runs.get(r - 1, [r, r]))[1] = r
        for t in toks:
            ln, c = t.start[0], t.string.strip()
            if ln not in aset or (ln == 1 and c.startswith("#!")) or (ln <= 2 and ENC_RE.match(c)):
                continue
            if WHY_RE.match(c):
                rs, re_ = runs[ln]
                out += ([_mk(rel, ln, "CHAT", f"chat:{ln}")] if CHAT_RE.search(c) else []) + (
                    [_mk(rel, ln, "WHY", f"why-block:{rs}", rs=rs, re=re_)]
                    if re_ - rs + 1 > MAX_WHY and rs not in seen_w and not seen_w.add(rs) else [])
            elif DIR_RE.search(c):
                out += [] if TKT_RE.search(c) else [_mk(rel, ln, "IGN", f"line:{ln}")]
            else:
                k, p = ("CHAT", "chat") if CHAT_RE.search(c) else ("CMT", "comment")
                out.append(_mk(rel, ln, k, f"{p}:{ln}"))
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError:
            continue
        dids = {id(b[0]) for b in ([tree.body] + [n.body for n in ast.walk(tree) if isinstance(
            n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]) if b}
        for n in (x for x in ast.walk(tree) if isinstance(x, ast.Expr)
                  and isinstance(x.value, ast.Constant) and isinstance(x.value.value, str)):
            if set(range(st := n.lineno, (en := n.end_lineno or st) + 1)) & aset:
                nl, nc = en - st + 1, len(n.value.value)
                out += ([_mk(rel, st, "DOC", f"docstring:{st}", nl=nl, nc=nc)]
                        if nl > MAX_DOC_L or nc > MAX_DOC_C else []) if id(n) in dids else [
                            _mk(rel, st, "FSTR", f"string:{st}")]
    return out
def load_baseline() -> dict[str, dict[str, str]]:
    items = _json_list(BASELINE_FILE.read_text("utf-8") if BASELINE_FILE.exists() else "")
    return {i["fingerprint"]: i for i in items if isinstance(i, dict) and i.get("fingerprint")}
def main() -> int:
    ap = argparse.ArgumentParser(description="L1/L2 AST Architecture & Comment Ratchet Linter")
    for fl, kw in (("--prune-baseline", {"action": "store_true"}), ("--base", {})):
        ap.add_argument(fl, **kw)
    args = ap.parse_args()
    if (br := _resolve_base(args.base)) is None:
        return print(f"[arch_lint] FAIL: 无法解析基准 ref: {args.base}") or 1
    warns, bl, ch = [], load_baseline(), _changed(br)
    found = check_docs_sync() + check_diff_comments(br) + check_baseline_tamper(br) + [
        v for fd in ("src", "tests") if (ROOT / fd).exists()
        for pf in sorted((ROOT / fd).rglob("*.py")) for v in check_python_file(pf, warns)]
    if args.prune_baseline:
        kept = [e for fp, e in sorted(bl.items()) if fp in {v.fingerprint() for v in found}]
        BASELINE_FILE.write_text(json.dumps(kept, indent=2, ensure_ascii=False) + "\n", "utf-8")
        return print(f"[arch_lint] 已裁剪基线：剩余 {len(kept)} 条。") or 0
    wf = "⚠️  [黄灯预警] {0}: {1} / {2} 行（超过 {3} 行预警线）"
    warns and print("\n".join(wf.format(r, c, MAX_LINES, WARN_LINES)
                              for r, c in sorted(warns, key=lambda x: (-x[1], x[0]))))
    blk = [v for v in {(x.file, x.line, x.rule): x for x in found}.values()
           if v.fingerprint() not in bl or v.file in ch]
    return (print(f"[arch_lint] FAIL: 发现 {len(blk)} 项架构/注释违规：\n" + "\n".join(
        f"  - {v.file}:{v.line} [{v.rule}] {v.message}\n    整改指引: {v.fix_hint}" for v in blk)
    ) or 1) if blk else (print(f"[arch_lint] PASS (扫描通过，存量基线 {len(bl)} 条)") or 0)
if __name__ == "__main__":
    sys.exit(main())
