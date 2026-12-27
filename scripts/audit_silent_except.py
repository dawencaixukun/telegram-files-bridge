# -*- coding: utf-8 -*-
"""
scripts/audit_silent_except.py — 静默异常（裸吞）审计工具
=========================================================
扫描仓内所有 except 处理器，按 AST 判定它是不是「裸吞」：异常被捕获后
既没有 log、没有 raise、也没有可观测的返回值，出错等于无声消失。

判定规则（写死在代码里，不靠人眼）：
  * 计入「已处理」：
      - 块内有 log / logger / logging 的日志调用（debug..critical）或 print
      - 块内有 raise（含 bare raise）
      - 块内有可观测返回：return <非 None 值>
  * 计入「裸吞」：
      - 既无上述三者
      - 子类：pure（只有 pass/continue/break/return None/...），fallback（赋值兜底但无 log）
  * 显式豁免：处理器源码范围内带注释 # intentional-silent: <原因>
      -> 单列在报告的「显式豁免」里，不计入裸吞

用法：
    python scripts/audit_silent_except.py                 # warn-only，打印摘要 + 写报告
    python scripts/audit_silent_except.py --max-bare 0    # 门禁：裸吞数 > 0 时退出码 1
    python scripts/audit_silent_except.py --include-tests # 连 tests/ 一起扫
    python scripts/audit_silent_except.py --out -         # 只打印不写报告

退出码：0 = 通过/仅告警；1 = 超过 --max-bare 阈值（或存在解析失败的文件）。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from typing import List, Optional, Tuple

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "env", "venv",
             "node_modules", ".design", ".mypy_cache", ".ruff_cache", ".idea", ".vscode"}

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}

INTENTIONAL_RE = re.compile(r"#\s*intentional-silent\s*:\s*(\S.*)")
HOT_FUNC_RE = re.compile(r"(poll|tick|heartbeat|watch|monitor|loop|retry|_bg|background|sweep|daemon)", re.I)


class Finding:
    __slots__ = ("path", "lineno", "func", "exc_type", "category", "reason", "hot")

    def __init__(self, path, lineno, func, exc_type, category, reason="", hot=False):
        self.path = path
        self.lineno = lineno
        self.func = func
        self.exc_type = exc_type
        self.category = category      # bare-pure | bare-fallback | intentional | handled
        self.reason = reason
        self.hot = hot


def _exc_type_name(handler):
    t = handler.type
    if t is None:
        return "bare-except"
    try:
        return ast.unparse(t)
    except Exception:
        return "?"


def _is_log_call(call):
    f = call.func
    if isinstance(f, ast.Name):
        return f.id == "print" or f.id in LOG_METHODS
    if isinstance(f, ast.Attribute):
        base = ast.unparse(f.value)
        if f.attr in LOG_METHODS:
            if base in ("log", "logger", "LOG", "LOGGER", "logging") or base.split(".")[-1] in ("log", "logger", "LOG"):
                return True
        if f.attr in ("warning", "warn", "error", "info", "debug", "exception", "critical"):
            if base.startswith("logging"):
                return True
    return False


def _body_flags(body):
    """返回 (has_log, has_raise, has_observable_return)；不进入嵌套函数/类。"""
    has_log = has_raise = has_ret = False
    stack = list(body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(n, ast.Raise):
            has_raise = True
            continue
        if isinstance(n, ast.Return):
            v = n.value
            if v is not None and not (isinstance(v, ast.Constant) and v.value is None):
                has_ret = True
            continue
        if isinstance(n, ast.Call) and _is_log_call(n):
            has_log = True
        for ch in ast.iter_child_nodes(n):
            stack.append(ch)
    return has_log, has_raise, has_ret


def _classify(body):
    meaningful = []
    for n in body:
        if isinstance(n, (ast.Pass, ast.Continue, ast.Break)):
            continue
        if isinstance(n, ast.Return) and (n.value is None or (isinstance(n.value, ast.Constant) and n.value.value is None)):
            continue
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            continue
        meaningful.append(n)
    return "bare-pure" if not meaningful else "bare-fallback"


def _intentional_reason(src_lines, handler):
    start = handler.lineno
    end = getattr(handler, "end_lineno", handler.lineno) or handler.lineno
    for i in range(max(0, start - 1), min(len(src_lines), end)):
        m = INTENTIONAL_RE.search(src_lines[i])
        if m:
            return m.group(1).strip()
    return None


class Visitor(ast.NodeVisitor):
    def __init__(self, relpath, src_lines, findings):
        self.relpath = relpath
        self.src_lines = src_lines
        self.findings = findings
        self.func_stack = []

    def _cur_func(self):
        return self.func_stack[-1] if self.func_stack else "<module>"

    def _visit_func(self, node):
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    visit_FunctionDef = _visit_func
    visit_AsyncFunctionDef = _visit_func

    def visit_ClassDef(self, node):
        self.func_stack.append(node.name)
        self.generic_visit(node)
        self.func_stack.pop()

    def visit_ExceptHandler(self, node):
        exc = _exc_type_name(node)
        body = node.body or []
        has_log, has_raise, has_ret = _body_flags(body)
        cur = self._cur_func()
        hot = bool(HOT_FUNC_RE.search(cur))
        if has_log or has_raise or has_ret:
            cat, reason = "handled", ""
        else:
            reason = _intentional_reason(self.src_lines, node) or ""
            if reason:
                cat = "intentional"
            else:
                cat = _classify(body)
        self.findings.append(Finding(self.relpath, node.lineno, cur, exc, cat, reason, hot))
        self.generic_visit(node)


def collect_files(include_tests):
    out = []
    for root, dirs, files in os.walk(_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for f in files:
            if not f.endswith(".py"):
                continue
            full = os.path.join(root, f)
            rel = os.path.relpath(full, _ROOT).replace("\\", "/")
            if not include_tests and (rel.startswith("tests/") or rel.startswith("scripts/")):
                continue
            out.append(rel)
    out.sort()
    return out


def scan(include_tests):
    findings = []
    broken = []
    for rel in collect_files(include_tests):
        full = os.path.join(_ROOT, rel)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                src = fh.read()
            tree = ast.parse(src, filename=rel)
        except (SyntaxError, OSError, UnicodeDecodeError) as e:
            broken.append("%s: %s" % (rel, e))
            continue
        Visitor(rel, src.splitlines(), findings).visit(tree)
    return findings, broken


def _baseline_commit():
    """\u5F53\u524D HEAD \u7684\u77ED hash\uFF08\u786E\u5B9A\u6027\u5B57\u6BB5\uFF1A\u540C\u4E00 commit \u6C38\u8FDC\u540C\u503C\uFF09\uFF1B\u5931\u8D25\u8FD4\u56DE unknown\u3002"""
    try:
        import subprocess
        res = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=_ROOT,
                             capture_output=True, text=True, timeout=10)
        c = (res.stdout or "").strip()
        return c or "unknown"
    except Exception:
        return "unknown"


def _summary(findings, broken, include_tests, commit):
    bare = [f for f in findings if f.category.startswith("bare-")]
    intentional = [f for f in findings if f.category == "intentional"]
    handled = [f for f in findings if f.category == "handled"]
    return {
        "baseline_commit": commit,
        "include_tests": bool(include_tests),
        "total_except": len(findings),
        "handled": len(handled),
        "swallowed": len(bare),
        "intentional": len(intentional),
        "swallowed_pure": len([f for f in bare if f.category == "bare-pure"]),
        "swallowed_fallback": len([f for f in bare if f.category == "bare-fallback"]),
        "swallowed_hot": len([f for f in bare if f.hot]),
        "broken_files": len(broken),
        "by_file": dict(sorted(Counter(f.path for f in bare).items())),
        "by_exc_type": dict(sorted(Counter(f.exc_type for f in bare).items())),
    }


def render_report(findings, broken, include_tests, commit):
    bare = [f for f in findings if f.category.startswith("bare-")]
    intentional = [f for f in findings if f.category == "intentional"]
    handled = [f for f in findings if f.category == "handled"]
    pure = [f for f in bare if f.category == "bare-pure"]
    fallback = [f for f in bare if f.category == "bare-fallback"]
    hot_bare = [f for f in bare if f.hot]

    # \u6B63\u6587\u4E0D\u542B\u4EFB\u4F55\u65F6\u95F4\u6233\uFF08\u8F93\u51FA\u5BF9\u540C\u4E00 commit \u9010\u5B57\u8282\u53EF\u590D\u73B0\uFF09\uFF1B\u65F6\u95F4\u53EA\u5199\u8FDB\u6587\u4EF6\u540D
    L = []
    L.append("# \u9759\u9ED8\u5F02\u5E38\u5BA1\u8BA1\u62A5\u544A\uFF08audit_silent_except\uFF09")
    L.append("")
    L.append("- \u626B\u63CF\u8303\u56F4\uFF1A%s" % ("\u5168\u90E8\uFF08\u542B tests/\u3001scripts/\uFF09" if include_tests else "\u751F\u4EA7\u4EE3\u7801\uFF08\u4E0D\u542B tests/\u3001scripts/\uFF09"))
    L.append("- \u5224\u5B9A\u89C4\u5219\uFF1A\u89C1 `scripts/audit_silent_except.py` \u5934\u90E8\u6CE8\u91CA\uFF08AST \u5224\u5B9A\uFF0C\u4E0D\u9760\u4EBA\u773C\uFF09")
    L.append("- \u590D\u8DD1\uFF1A`python scripts/audit_silent_except.py`\uFF08\u52A0 `--json` \u8F93\u51FA\u673A\u5668\u53EF\u8BFB\u6458\u8981\uFF09")
    L.append("")
    L.append("## \u57FA\u7EBF\u5B57\u6BB5")
    L.append("")
    L.append("```text")
    L.append("total_except: %d" % len(findings))
    L.append("swallowed: %d" % len(bare))
    L.append("intentional: %d" % len(intentional))
    L.append("baseline_commit: %s" % commit)
    L.append("```")
    L.append("")
    L.append("## \u603B\u89C8")
    L.append("")
    L.append("| \u6307\u6807 | \u6570\u91CF |")
    L.append("|---|---:|")
    L.append("| except \u5904\u7406\u5668\u603B\u6570 | %d |" % len(findings))
    L.append("| \u5DF2\u5904\u7406\uFF08\u6709 log/raise/\u53EF\u89C2\u6D4B\u8FD4\u56DE\uFF09 | %d |" % len(handled))
    L.append("| **\u88F8\u541E\uFF08\u5F85\u4FEE\uFF09** | **%d** |" % len(bare))
    L.append("| \u251C \u4EC5 pass/continue/return None\uFF08pure\uFF09 | %d |" % len(pure))
    L.append("| \u2514 \u8D4B\u503C/\u515C\u5E95\u4F46\u65E0\u65E5\u5FD7\uFF08fallback\uFF09 | %d |" % len(fallback))
    L.append("| \u663E\u5F0F\u8C41\u514D\uFF08`# intentional-silent: \u539F\u56E0`\uFF09 | %d |" % len(intentional))
    L.append("| \u88F8\u541E\u4E2D\u4F4D\u4E8E\u70ED\u70B9\u8DEF\u5F84\uFF08\u51FD\u6570\u540D\u542B poll/watch/loop \u7B49\uFF09 | %d |" % len(hot_bare))
    L.append("")
    if broken:
        L.append("## \u89E3\u6790\u5931\u8D25\u6587\u4EF6")
        L.append("")
        for b in broken:
            L.append("- `%s`" % b)
        L.append("")

    by_file = sorted(Counter(f.path for f in bare).items(), key=lambda kv: (-kv[1], kv[0]))
    L.append("## \u88F8\u541E\u6309\u6587\u4EF6\u5206\u5E03\uFF08Top 20\uFF09")
    L.append("")
    L.append("| \u6587\u4EF6 | \u88F8\u541E\u6570 |")
    L.append("|---|---:|")
    for path, n in by_file[:20]:
        L.append("| `%s` | %d |" % (path, n))
    L.append("")

    L.append("## \u88F8\u541E\u6309\u5F02\u5E38\u7C7B\u578B\u5206\u5E03")
    L.append("")
    L.append("| \u5F02\u5E38\u7C7B\u578B | \u88F8\u541E\u6570 |")
    L.append("|---|---:|")
    for exc, n in sorted(Counter(f.exc_type for f in bare).items(), key=lambda kv: (-kv[1], kv[0])):
        L.append("| `%s` | %d |" % (exc, n))
    L.append("")

    L.append("## \u88F8\u541E\u660E\u7EC6\uFF08P0b \u5F85\u8865\u65E5\u5FD7\uFF09")
    L.append("")
    if not bare:
        L.append("\uFF08\u65E0\uFF09")
        L.append("")
    else:
        cur_path = None
        for f in sorted(bare, key=lambda x: (x.path, x.lineno)):
            if f.path != cur_path:
                cur_path = f.path
                if L[-1] != "":
                    L.append("")
                L.append("### `%s`" % cur_path)
                L.append("")
                L.append("| \u884C | \u51FD\u6570 | \u5F02\u5E38\u7C7B\u578B | \u5B50\u7C7B | \u70ED\u70B9 |")
                L.append("|---:|---|---|---|---|")
            L.append("| %d | `%s` | `%s` | %s | %s |" % (f.lineno, f.func, f.exc_type, f.category, "hot" if f.hot else ""))
        L.append("")

    L.append("## \u663E\u5F0F\u8C41\u514D\u660E\u7EC6")
    L.append("")
    if not intentional:
        L.append("\uFF08\u65E0\uFF09")
        L.append("")
    else:
        L.append("| \u6587\u4EF6 | \u884C | \u51FD\u6570 | \u5F02\u5E38\u7C7B\u578B | \u539F\u56E0 |")
        L.append("|---|---:|---|---|---|")
        for f in sorted(intentional, key=lambda x: (x.path, x.lineno)):
            L.append("| `%s` | %d | `%s` | `%s` | %s |" % (f.path, f.lineno, f.func, f.exc_type, f.reason))
        L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description="\u626B\u63CF except \u5757\u5185\u65E0 log/raise \u7684\u9759\u9ED8\u5F02\u5E38")
    ap.add_argument("--include-tests", action="store_true", help="\u8FDE tests/\u3001scripts/ \u4E00\u8D77\u626B\u63CF")
    ap.add_argument("--out", default=None,
                    help="\u62A5\u544A\u8F93\u51FA\u8DEF\u5F84\uFF08\u76F8\u5BF9\u4ED3\u5E93\u6839\uFF09\uFF1B\u9ED8\u8BA4 docs/reports/silent_except_report_<YYYY-MM-DD>.md\uFF1B\u4F20 '-' \u4E0D\u5199\u6587\u4EF6")
    ap.add_argument("--max-bare", type=int, default=-1,
                    help="\u88F8\u541E\u6570\u91CF\u4E0A\u9650\uFF1B\u8D85\u8FC7\u5219\u9000\u51FA\u7801 1\u3002\u9ED8\u8BA4 -1 = warn-only \u4E0D\u963B\u65AD")
    ap.add_argument("--top", type=int, default=10, help="\u6587\u672C\u6458\u8981\u4E2D\u5217\u51FA\u7684\u6587\u4EF6\u6570")
    ap.add_argument("--json", action="store_true", help="stdout \u53EA\u8F93\u51FA\u4E00\u884C\u673A\u5668\u53EF\u8BFB JSON \u6458\u8981")
    ap.add_argument("--no-report", action="store_true", help="\u4E0D\u5199 markdown \u62A5\u544A\uFF08\u7B49\u4EF7\u4E8E --out -\uFF09")
    args = ap.parse_args()

    findings, broken = scan(args.include_tests)
    commit = _baseline_commit()
    summary = _summary(findings, broken, args.include_tests, commit)

    report_path_rel = None
    out = "-" if args.no_report else (args.out or os.path.join(
        "docs", "reports", "silent_except_report_%s.md" % datetime.now().strftime("%Y-%m-%d")))
    if out != "-":
        out_path = out if os.path.isabs(out) else os.path.join(_ROOT, out)
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(render_report(findings, broken, args.include_tests, commit))
        report_path_rel = os.path.relpath(out_path, _ROOT).replace("\\", "/")

    failed = bool(broken) or (args.max_bare >= 0 and summary["swallowed"] > args.max_bare)

    if args.json:
        payload = dict(summary)
        payload["report"] = report_path_rel
        payload["failed"] = failed
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("[audit_silent_except] except \u603B\u6570=%d  \u5DF2\u5904\u7406=%d  \u88F8\u541E=%d  \u663E\u5F0F\u8C41\u514D=%d  \u89E3\u6790\u5931\u8D25=%d  commit=%s"
              % (summary["total_except"], summary["handled"], summary["swallowed"],
                 summary["intentional"], summary["broken_files"], commit))
        for path, n in sorted(summary["by_file"].items(), key=lambda kv: (-kv[1], kv[0]))[:args.top]:
            print("  %3d  %s" % (n, path))
        if report_path_rel:
            print("[audit_silent_except] \u62A5\u544A\u5DF2\u5199\u5165 %s" % report_path_rel)

    if broken:
        sys.stderr.write("[audit_silent_except] \u5B58\u5728\u65E0\u6CD5\u89E3\u6790\u7684\u6587\u4EF6\uFF0C\u6309\u5931\u8D25\u5904\u7406\n")
        return 1
    if args.max_bare >= 0 and summary["swallowed"] > args.max_bare:
        sys.stderr.write("[audit_silent_except] FAIL: \u88F8\u541E %d > \u4E0A\u9650 %d\n" % (summary["swallowed"], args.max_bare))
        return 1
    if not args.json and args.max_bare < 0:
        print("[audit_silent_except] warn-only\uFF1A\u672A\u8BBE\u95E8\u7981\u9608\u503C\uFF08--max-bare\uFF09\uFF0C\u4E0D\u963B\u65AD\u6784\u5EFA")
    return 0


if __name__ == "__main__":
    sys.exit(main())
