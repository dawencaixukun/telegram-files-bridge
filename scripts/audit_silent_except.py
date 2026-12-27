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
             "node_modules", ".design", ".mypy_cache", ".ruff_cache", ".idea", ".vscode",
             # 部署目录里的备份/旧虚拟环境/临时拷贝：不是仓内代码，扫进来只会污染计数
             "backups", "tmp_scp", "venv.py312.bak"}

LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}

INTENTIONAL_RE = re.compile(r"#\s*intentional-silent\s*:\s*(\S.*)")
HOT_FUNC_RE = re.compile(r"(poll|tick|heartbeat|watch|monitor|loop|retry|_bg|background|sweep|daemon)", re.I)


class Finding:
    __slots__ = ("path", "lineno", "func", "exc_type", "category", "reason", "hot", "tier")

    def __init__(self, path, lineno, func, exc_type, category, reason="", hot=False, tier="wide"):
        self.path = path
        self.lineno = lineno
        self.func = func
        self.exc_type = exc_type
        self.category = category      # bare-pure | bare-fallback | intentional | handled
        self.reason = reason
        self.hot = hot
        self.tier = tier              # wide | narrow


def _exc_type_name(handler):
    t = handler.type
    if t is None:
        return "bare-except"
    try:
        return ast.unparse(t)
    except Exception:
        return "?"


_WIDE_EXC_RE = re.compile(r"\b(Exception|BaseException)\b")


def _is_wide_exc(handler):
    """wide = 裸 except / Exception / BaseException（含元组里带它们的）；其余算 narrow。"""
    if handler.type is None:
        return True
    try:
        text = ast.unparse(handler.type)
    except Exception:
        return True
    return bool(_WIDE_EXC_RE.search(text))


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
        tier = "wide" if _is_wide_exc(node) else "narrow"
        self.findings.append(Finding(self.relpath, node.lineno, cur, exc, cat, reason, hot, tier))
        self.generic_visit(node)


def collect_files(include_tests):
    out = []
    for root, dirs, files in os.walk(_ROOT):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for f in files:
            if not f.endswith(".py"):
                continue
            if f.startswith("."):
                # 部署目录里手工留的临时调试脚本（.p1.py / .r8.py 之类），不是仓内代码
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
    """当前 HEAD 的短 hash（确定性字段：同一 commit 永远同值）；失败返回 unknown。"""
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
        "bare_wide": len([f for f in bare if f.tier == "wide"]),
        "bare_narrow": len([f for f in bare if f.tier == "narrow"]),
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

    # 正文不含任何时间戳（输出对同一 commit 逐字节可复现）；时间只写进文件名
    L = []
    L.append("# 静默异常审计报告（audit_silent_except）")
    L.append("")
    L.append("- 扫描范围：%s" % ("全部（含 tests/、scripts/）" if include_tests else "生产代码（不含 tests/、scripts/）"))
    L.append("- 判定规则：见 `scripts/audit_silent_except.py` 头部注释（AST 判定，不靠人眼）")
    L.append("- 复跑：`python scripts/audit_silent_except.py`（加 `--json` 输出机器可读摘要）")
    L.append("")
    L.append("## 基线字段")
    L.append("")
    L.append("```text")
    L.append("total_except: %d" % len(findings))
    L.append("swallowed: %d" % len(bare))
    L.append("bare_wide: %d" % len([f for f in bare if f.tier == "wide"]))
    L.append("bare_narrow: %d" % len([f for f in bare if f.tier == "narrow"]))
    L.append("intentional: %d" % len(intentional))
    L.append("baseline_commit: %s" % commit)
    L.append("```")
    L.append("")
    L.append("## 总览")
    L.append("")
    L.append("| 指标 | 数量 |")
    L.append("|---|---:|")
    L.append("| except 处理器总数 | %d |" % len(findings))
    L.append("| 已处理（有 log/raise/可观测返回） | %d |" % len(handled))
    L.append("| **裸吞（待修）** | **%d** |" % len(bare))
    L.append("| ├ Tier A · wide（`Exception`/`BaseException`/裸 `except`）→ `--max-bare` 只计这档 | %d |" % len([f for f in bare if f.tier == "wide"]))
    L.append("| └ Tier B · narrow（具体异常类型）→ 只进报告 | %d |" % len([f for f in bare if f.tier == "narrow"]))
    L.append("| ├ 仅 pass/continue/return None（pure） | %d |" % len(pure))
    L.append("| └ 赋值/兜底但无日志（fallback） | %d |" % len(fallback))
    L.append("| 显式豁免（`# intentional-silent: 原因`） | %d |" % len(intentional))
    L.append("| 裸吞中位于热点路径（函数名含 poll/watch/loop 等） | %d |" % len(hot_bare))
    L.append("")
    if broken:
        L.append("## 解析失败文件")
        L.append("")
        for b in broken:
            L.append("- `%s`" % b)
        L.append("")

    wide_by_file = Counter(f.path for f in bare if f.tier == "wide")
    narrow_by_file = Counter(f.path for f in bare if f.tier == "narrow")
    by_file = sorted(Counter(f.path for f in bare).items(), key=lambda kv: (-kv[1], kv[0]))
    L.append("## 裸吞按文件分布（Top 20，分档）")
    L.append("")
    L.append("| 文件 | 裸吞总数 | Tier A · wide | Tier B · narrow |")
    L.append("|---|---:|---:|---:|")
    for path, n in by_file[:20]:
        L.append("| `%s` | %d | %d | %d |" % (path, n, wide_by_file.get(path, 0), narrow_by_file.get(path, 0)))
    L.append("")

    L.append("## 裸吞按异常类型分布")
    L.append("")
    L.append("| 异常类型 | 裸吞数 |")
    L.append("|---|---:|")
    for exc, n in sorted(Counter(f.exc_type for f in bare).items(), key=lambda kv: (-kv[1], kv[0])):
        L.append("| `%s` | %d |" % (exc, n))
    L.append("")

    L.append("## 裸吞明细（P0b 待补日志）")
    L.append("")
    if not bare:
        L.append("（无）")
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
                L.append("| 行 | 函数 | 异常类型 | 分档 | 子类 | 热点 |")
                L.append("|---:|---|---|---|---|---|")
            L.append("| %d | `%s` | `%s` | %s | %s | %s |" % (f.lineno, f.func, f.exc_type, f.tier, f.category, "hot" if f.hot else ""))
        L.append("")

    L.append("## 显式豁免明细")
    L.append("")
    if not intentional:
        L.append("（无）")
        L.append("")
    else:
        L.append("| 文件 | 行 | 函数 | 异常类型 | 原因 |")
        L.append("|---|---:|---|---|---|")
        for f in sorted(intentional, key=lambda x: (x.path, x.lineno)):
            L.append("| `%s` | %d | `%s` | `%s` | %s |" % (f.path, f.lineno, f.func, f.exc_type, f.reason))
        L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(description="扫描 except 块内无 log/raise 的静默异常")
    ap.add_argument("--include-tests", action="store_true", help="连 tests/、scripts/ 一起扫描")
    ap.add_argument("--out", default=None,
                    help="报告输出路径（相对仓库根）；默认 docs/reports/silent_except_report_<YYYY-MM-DD>.md；传 '-' 不写文件")
    ap.add_argument("--max-bare", type=int, default=-1,
                    help="所选分档的裸吞数量上限；超过则退出码 1。默认 -1 = warn-only 不阻断")
    ap.add_argument("--tier", choices=("wide", "narrow", "all"), default="wide",
                    help="--max-bare 统计哪一档：wide（默认，Tier A）/ narrow / all")
    ap.add_argument("--top", type=int, default=10, help="文本摘要中列出的文件数")
    ap.add_argument("--json", action="store_true", help="stdout 只输出一行机器可读 JSON 摘要")
    ap.add_argument("--no-report", action="store_true", help="不写 markdown 报告（等价于 --out -）")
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

    gate_key = {"wide": "bare_wide", "narrow": "bare_narrow", "all": "swallowed"}[args.tier]
    gated = summary[gate_key]
    failed = bool(broken) or (args.max_bare >= 0 and gated > args.max_bare)

    if args.json:
        payload = dict(summary)
        payload["report"] = report_path_rel
        payload["gate_tier"] = args.tier
        payload["gated_count"] = gated
        payload["failed"] = failed
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print("[audit_silent_except] except 总数=%d  已处理=%d  裸吞=%d（wide=%d narrow=%d）  显式豁免=%d  解析失败=%d  commit=%s"
              % (summary["total_except"], summary["handled"], summary["swallowed"],
                 summary["bare_wide"], summary["bare_narrow"],
                 summary["intentional"], summary["broken_files"], commit))
        for path, n in sorted(summary["by_file"].items(), key=lambda kv: (-kv[1], kv[0]))[:args.top]:
            print("  %3d  %s" % (n, path))
        if report_path_rel:
            print("[audit_silent_except] 报告已写入 %s" % report_path_rel)

    if broken:
        sys.stderr.write("[audit_silent_except] 存在无法解析的文件，按失败处理\n")
        return 1
    if args.max_bare >= 0 and gated > args.max_bare:
        sys.stderr.write("[audit_silent_except] FAIL: %s 档裸吞 %d > 上限 %d\n" % (args.tier, gated, args.max_bare))
        return 1
    if not args.json and args.max_bare < 0:
        print("[audit_silent_except] warn-only：未设门禁阈值（--max-bare），不阻断构建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
