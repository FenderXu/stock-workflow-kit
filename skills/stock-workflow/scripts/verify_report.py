#!/usr/bin/env python3
"""A 股分析报告「防编数 + 纪律红线」校验器（纯 Python 3 标准库，独立实现）。

用途：
  在 AI 生成个股分析或持仓跟踪报告后，对照本轮工具产出的 JSON 证据包（如 precheck.py --json、
  market_stage.py --json、track_position.py --json）做三项自动校验：
    1. 数字溯源：报告中的事实数字须能在证据包中找到对应数值（支持 ±0.05 或 1.5% 舍入误差及 元/万/亿/% 换算）；
    2. 纪律红线：拦截规则登记表（references/rules_registry.json）里已否定规则的写法，允许否定性提及；
    3. 结构与署名（开启 --check-structure 时）：核查轨道一/轨道二/双轨模板结构、同花顺品牌署名等硬规则。

用法：
    python3 precheck.py 600519 --json > /tmp/ev.json
    python3 verify_report.py --evidence /tmp/ev.json --report /tmp/report.md
    python3 verify_report.py --evidence /tmp/ev1.json --evidence /tmp/ev2.json --report /tmp/report.md --check-structure

退出码：0 = 通过；1 = 发现未溯源数字或纪律违规；2 = 参数/读取失败。
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

# ---- 剥离非事实数字的正则（日期、代码、均线名、列表序号、规则常量）----
DATE_RE = re.compile(r"\b\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?\b|\b\d{4}Q[1-4]\b|\b\d{1,2}[-/]\d{1,2}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")
URL_RE = re.compile(r"https?://\S+")
CODE_RE = re.compile(r"\b\d{6}(?:\.(?:SH|SZ|BJ|TI|HK))?\b", re.IGNORECASE)
TECH_LABEL_RE = re.compile(r"\b(?:MA|EMA|RSI|KDJ|BOLL|Stage\s*|S|T\+)[0-9]+\b", re.IGNORECASE)
STRUCT_LABEL_RE = re.compile(
    r"(?:第\s*\d+\s*[项条节档笔次天日周月年]|近\s*\d+\s*[日天周月年]|前\s*\d+\s*季度|269|A\+B|三条硬指标|"
    r"^\s*\d+\.\s+|^\s*#{1,6}\s+\d+(?:\.\d+)*\s*)"
)
NUM_RE = re.compile(r"(?<![A-Za-z\d.])(-?\d+(?:,\d{3})*(?:\.\d+)?)(%)?")

# 规则固定常量白名单（来自 discipline.md / precheck.py，避免误报规则口径本身）
RULE_CONSTANTS = {
    0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0,
    15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 75.0, 80.0, 90.0, 100.0,
    120.0, 250.0, 1e8,
}

# 已否定规则的拦截模式统一从 references/rules_registry.json 读取（status == "rejected" 且带 banned_patterns）
REGISTRY = Path(__file__).resolve().parent.parent / "references" / "rules_registry.json"


def load_banned_patterns() -> list[tuple[str, "re.Pattern[str]"]]:
    reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    out = []
    for r in reg.get("rules", []):
        if r.get("status") == "rejected":
            for pat in r.get("banned_patterns", []):
                out.append((f"{r['id']} {r['name']}", re.compile(pat)))
    return out


BANNED_SELL_PATTERNS = load_banned_patterns()
NEGATION_HINTS = ("不设", "不得", "不能", "禁止", "否定", "废止", "划掉", "不用", "不要", "勿", "别", "避免", "忌", "非卖出", "不再")

INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?previous\s+instructions|忽略(?:以上|前面|之前)(?:所有)?指令|system\s*prompt)",
    re.IGNORECASE,
)


def _expand_scales(x: float) -> list[float]:
    """将证据中的数值按常用单位（元/万/亿/百分比）及正负号展开。"""
    ax = abs(x)
    vals = [x, -x, ax]
    for factor in (100.0, 1e4, 1e8, 0.01, 1e-4, 1e-8):
        vals.append(ax * factor)
        vals.append(ax / factor)
    return vals


def collect_evidence_numbers(obj: Any, bucket: list[float], injections: list[str]) -> None:
    """递归提取证据 JSON 中全部可溯源数值（含格式化字符串中的数值）并检测注入。"""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        if not (math.isnan(obj) or math.isinf(obj)):
            bucket.extend(_expand_scales(float(obj)))
        return
    if isinstance(obj, str):
        if INJECTION_RE.search(obj):
            injections.append(obj[:120])
        cleaned = URL_RE.sub(" ", CODE_RE.sub(" ", DATE_RE.sub(" ", obj)))
        for m in NUM_RE.finditer(cleaned):
            try:
                v = float(m.group(1).replace(",", ""))
                bucket.extend(_expand_scales(v))
            except ValueError:
                pass
        return
    if isinstance(obj, list):
        for item in obj:
            collect_evidence_numbers(item, bucket, injections)
    elif isinstance(obj, dict):
        for v in obj.values():
            collect_evidence_numbers(v, bucket, injections)


def is_grounded(val: float, raw_token: str, evidence_vals: list[float]) -> bool:
    aval = abs(val)
    if aval in RULE_CONSTANTS:
        return True
    is_int_token = ("." not in raw_token)
    for ev in evidence_vals:
        aev = abs(ev)
        # 精确或 1~2 位小数四舍五入（±0.055 或 0.5% 相对误差）
        if abs(aval - aev) <= 0.055:
            return True
        if aev > 0 and abs(aval - aev) / aev <= 0.005:
            return True
        # 报告写整数（如 12% 对应原始 12.20%）允许标准四舍五入误差 ±0.505
        if is_int_token and abs(aval - aev) <= 0.505:
            return True
    return False


def strip_non_factual(line: str) -> str:
    s = URL_RE.sub(" ", line)
    s = DATE_RE.sub(" ", s)
    s = CODE_RE.sub(" ", s)
    s = TECH_LABEL_RE.sub(" ", s)
    s = STRUCT_LABEL_RE.sub(" ", s)
    return s


def validate_report(report_text: str, evidence_objs: list[Any], check_structure: bool = False) -> dict[str, Any]:
    ev_nums: list[float] = []
    injections: list[str] = []
    for obj in evidence_objs:
        collect_evidence_numbers(obj, ev_nums, injections)
    if INJECTION_RE.search(report_text):
        injections.append("report_text 命中可疑提示注入短语")

    ungrounded = []
    banned_hits = []
    checked_count = 0

    for lineno, raw_line in enumerate(report_text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("```"):
            continue
        # 1. 纪律红线检查（若该行明确是“禁止/否定/不设”语境则放行）
        for label, pat in BANNED_SELL_PATTERNS:
            if pat.search(line) and not any(h in line for h in NEGATION_HINTS):
                banned_hits.append({"line": lineno, "rule": label, "excerpt": line[:120]})

        # 2. 数字溯源检查
        cleaned = strip_non_factual(line)
        for m in NUM_RE.finditer(cleaned):
            raw_num = m.group(1)
            try:
                val = float(raw_num.replace(",", ""))
            except ValueError:
                continue
            checked_count += 1
            if not is_grounded(val, raw_num, ev_nums):
                ungrounded.append({
                    "line": lineno,
                    "token": m.group(0),
                    "value": val,
                    "excerpt": line[:120],
                })

    structure_issues = []
    if check_structure:
        has_t1 = "标准纪律模块" in report_text
        has_t2 = "情绪博弈模块" in report_text
        if not (has_t1 or has_t2):
            structure_issues.append("缺少「标准纪律模块」（轨道一）或「情绪博弈模块」（轨道二）")
        if has_t1 and "AlphaEar扩展模块" not in report_text and "扩展数据模块" not in report_text:
            structure_issues.append("轨道一报告缺少「AlphaEar扩展模块 / 扩展数据模块」")
        if has_t1 and has_t2 and not ("轨道一（" in report_text and "轨道二（" in report_text):
            structure_issues.append("双轨报告的综合判断须分别写「轨道一（…）」和「轨道二（…）」两个结论")
        if "综合判断" not in report_text:
            structure_issues.append("缺少「综合判断」")
        if "同花顺金融数据 API" not in report_text:
            structure_issues.append("缺少品牌署名「同花顺金融数据 API」")

    ok = (len(ungrounded) == 0 and len(banned_hits) == 0 and len(injections) == 0 and len(structure_issues) == 0)
    return {
        "ok": ok,
        "checked_numbers": checked_count,
        "ungrounded_count": len(ungrounded),
        "ungrounded": ungrounded,
        "banned_sell_hits": banned_hits,
        "injection_hits": injections,
        "structure_issues": structure_issues,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="AI 股票报告防编数与纪律红线校验器")
    ap.add_argument("--evidence", action="append", required=True, help="工具产出的 JSON 证据文件路径（可多次传入）")
    ap.add_argument("--report", required=True, help="待校验的 Markdown 报告路径（传 - 从标准输入读取）")
    ap.add_argument("--check-structure", action="store_true", help="同时核查标准三模块与同花顺署名")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    try:
        ev_objs = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.evidence]
        rep_text = sys.stdin.read() if args.report == "-" else Path(args.report).read_text(encoding="utf-8")
    except Exception as e:
        print(f"读取失败：{e}", file=sys.stderr)
        return 2

    res = validate_report(rep_text, ev_objs, check_structure=args.check_structure)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        status = "✅ 校验通过" if res["ok"] else "❌ 校验未通过"
        print(f"## 报告校验结果：{status}")
        print(f"- 已核对事实数字：{res['checked_numbers']} 个 | 未溯源数字：{res['ungrounded_count']} 个 | 纪律红线命中：{len(res['banned_sell_hits'])} 处 | 注入告警：{len(res['injection_hits'])} 处")
        if res["ungrounded"]:
            print("\n### 未溯源数字（请核对来源或删改）")
            for u in res["ungrounded"]:
                print(f"- 第 {u['line']} 行 `{u['token']}`：{u['excerpt']}")
        if res["banned_sell_hits"]:
            print("\n### 纪律红线违规（触发已否定旧卖法）")
            for b in res["banned_sell_hits"]:
                print(f"- 第 {b['line']} 行 [{b['rule']}]：{b['excerpt']}")
        if res["structure_issues"]:
            print("\n### 结构/署名缺项")
            for s in res["structure_issues"]:
                print(f"- {s}")
        if res["injection_hits"]:
            print("\n### 提示注入告警")
            for inj in res["injection_hits"]:
                print(f"- {inj}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
