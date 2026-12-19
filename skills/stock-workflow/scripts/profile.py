#!/usr/bin/env python3
"""个人外挂层：读取使用者自己的 profile.json，在分析结尾补一段"个人适配提醒"。

设计原则：
- 外挂只能**收紧**（否决、提醒），不能放松，也不能改写前面的客观分析。
- 没有 profile → 什么都不输出（通用版）。
- profile 存在但解析失败 → **醒目报错并按最严格处理**（不给任何买入/加仓建议），绝不静默当作"没有外挂"。

位置：默认 ~/.config/stock-workflow/profile.json；可用环境变量 STOCK_WORKFLOW_PROFILE 指定。
同目录下的 checklist.md（可选）是人看的执行清单；也可在 profile 里用 "checklist" 指向别处。
字段说明见 ../references/profile.example.json。

用法：
    python3 profile.py status
    python3 profile.py remind --code 600519 --track 1      # track: 1 / 2 / both
    python3 profile.py remind --track 2                     # 不针对个股（如大盘情绪复盘）
退出码：0 正常（含"没有外挂"）；3 外挂存在但解析失败（调用方必须按最严格处理）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

DEFAULT_PATH = Path.home() / ".config" / "stock-workflow" / "profile.json"
SCHEMA_VERSION = 1
ETF_PREFIXES = ("5", "15", "16", "18")


class ProfileError(Exception):
    pass


def profile_path() -> Path:
    return Path(os.path.expanduser(os.environ.get("STOCK_WORKFLOW_PROFILE", str(DEFAULT_PATH))))


def _expand(p: str | None) -> Path | None:
    return Path(os.path.expanduser(p)) if p else None


def _require(cond: bool, msg: str) -> None:
    if not cond:
        raise ProfileError(msg)


def load() -> tuple[str, dict | None, str]:
    """返回 (状态, profile, 说明)。状态：none / ok / error。"""
    p = profile_path()
    if not p.exists():
        return "none", None, f"未找到 {p}"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        _require(isinstance(d, dict), "顶层必须是对象")
        _require(d.get("schema_version") == SCHEMA_VERSION, f"schema_version 必须是 {SCHEMA_VERSION}")
        t1, t2 = d.get("track1", {}), d.get("track2", {})
        _require(isinstance(t1, dict) and isinstance(t2, dict), "track1 / track2 必须是对象")
        bmax = t1.get("b_position_max_pct")
        _require(isinstance(bmax, (int, float)) and 0 <= bmax <= 100, "track1.b_position_max_pct 必须是 0–100 的数字")
        ban = t1.get("b_ban_until")
        if ban is not None:
            dt.date.fromisoformat(ban)
        budget = t2.get("budget_pct")
        _require(isinstance(budget, (int, float)) and 0 <= budget <= 100, "track2.budget_pct 必须是 0–100 的数字")
        _require(t2.get("mode") in ("review_only", "allowed"), "track2.mode 只能是 review_only 或 allowed")
        a = d.get("a_positions", {})
        _require(isinstance(a, dict), "a_positions 必须是 {代码: 说明} 对象")
        _require(isinstance(d.get("reminders", []), list), "reminders 必须是列表")
        ck = _checklist(d)
        if d.get("checklist"):
            _require(ck is not None and ck.exists(), f"checklist 指向的文件不存在：{d.get('checklist')}")
        return "ok", d, str(p)
    except (json.JSONDecodeError, ValueError, ProfileError) as e:
        return "error", None, f"{p}：{e}"


def _checklist(d: dict) -> Path | None:
    if d.get("checklist"):
        return _expand(d["checklist"])
    local = profile_path().parent / "checklist.md"
    return local if local.exists() else None


def _norm(code: str) -> str:
    code = code.strip().upper()
    if "." in code:
        return code
    if code[0] in "695":
        return f"{code}.SH"
    if code[0] in "031":
        return f"{code}.SZ"
    return f"{code}.BJ"


def remind(d: dict, code: str | None, track: str) -> list[str]:
    today = dt.date.today().isoformat()
    t1, t2 = d["track1"], d["track2"]
    a_pos = {_norm(k): v for k, v in d.get("a_positions", {}).items()}
    ck = _checklist(d)
    lines = [f"## 个人适配提醒（{d.get('label', '个人外挂')}，只收紧不放松）"]

    if code:
        tc = _norm(code)
        is_etf = tc[:1] == "5" or tc[:2] in ("15", "16", "18")
        if tc in a_pos:
            lines.append(f"- **{tc} 是你的 A 仓标的**：{a_pos[tc]}。只按执行清单写好的日期和价格操作；"
                         "上面的阶段、硬指标、情绪分析都**不改变**清单里的动作。")
        elif is_etf:
            lines.append(f"- {tc} 不在你的 A 仓清单里：不新增买入；要调整 A 仓结构，先改执行清单再说。")
        else:
            ban = t1.get("b_ban_until")
            if t1["b_position_max_pct"] == 0 or (ban and today < ban):
                until = f"（禁买到 {ban}）" if ban and today < ban else ""
                lines.append(f"- **B 仓当前为 0{until}**：这只个股对你只能是\"观察\"或\"回避\"，不给买入或加仓建议。")
            else:
                lines.append(f"- B 仓上限 {t1['b_position_max_pct']}%：只能按 discipline.md 的规则、在上限内操作。")

    if track in ("2", "both"):
        if t2["mode"] == "review_only" or t2["budget_pct"] == 0:
            lines.append("- **轨道二（情绪/题材）对你只作盘后复盘**：博弈仓为 0，不据此买卖任何标的。")
        else:
            lines.append(f"- 轨道二博弈仓上限 {t2['budget_pct']}%，只允许使用规则登记表里\"已验证\"的规则。")

    for r in d.get("reminders", []):
        lines.append(f"- {r}")
    if ck:
        lines.append(f"- 执行清单：`{ck}`（与本提醒冲突时以执行清单为准）")
    return lines


def main() -> int:
    ap = argparse.ArgumentParser(description="个人外挂层")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    r = sub.add_parser("remind")
    r.add_argument("--code")
    r.add_argument("--track", choices=["1", "2", "both"], default="1")
    a = ap.parse_args()

    state, d, info = load()
    if state == "error":
        print("## ⚠️ 个人外挂解析失败，按最严格处理\n"
              f"- 原因：{info}\n"
              "- 本次**不给任何买入或加仓建议**，所有个股和 ETF 结论一律写\"观察\"。请先修复 profile.json。")
        return 3
    if a.cmd == "status":
        print({"none": f"没有个人外挂（{info}），按通用版输出", "ok": f"已加载个人外挂：{info}"}[state])
        return 0
    if state == "none":
        return 0                                      # 通用版：不输出任何内容
    print("\n".join(remind(d, a.code, a.track)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
