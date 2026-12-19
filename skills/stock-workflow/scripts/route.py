#!/usr/bin/env python3
"""双轨路由：判断一个股票问题该走轨道一（基本面/估值）、轨道二（情绪/题材/资金博弈），还是两轨都看。

规则（与 SKILL.md 第二节一致）：
1. 先看问题里的意图词：只有轨道二词 → 轨道二；只有轨道一词 → 轨道一；两类都有 → 双轨。
2. 意图不明确（如"看下 XX"）→ 先跑轻量的轨道一体检；**只有命中情绪特征**才展开轨道二完整脚本，
   否则轨道二只写一行轻量标注，避免每只票都多打 4–5 次接口。
   情绪特征（任一）：当日涨跌幅绝对值 ≥ 7%；PE(TTM) < 0 或 > 100；出现在最近交易日的涨停/跌停/炸板池、
   龙虎榜或热榜（读本地归档，零接口调用）；交易时段内命中当日异动（1 次接口调用）。
3. ETF / 指数代码 → 只走轨道一（阶段扫描 + 持仓计划），轨道二只作背景。

用法：
    python3 route.py --question "看下 600519"
    python3 route.py --question "这只票连板还能接吗" --code 603986
    python3 route.py --question "..." --code 002412 --json
退出码：0 正常；2 参数或取数失败（此时调用方按"意图不明确 → 只跑轨道一"处理）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, HFError, hf, thscode  # noqa: E402

T2_WORDS = ["题材", "连板", "打板", "龙头", "情绪", "接力", "首板", "二板", "炸板", "主线", "涨停", "跌停", "龙虎榜",
            "游资", "妖股", "短线", "热点", "封板", "一字", "梯队", "板块轮动", "资金博弈", "筹码", "分歧", "冰点", "高潮", "退潮"]
T1_WORDS = ["基本面", "估值", "财报", "能不能拿", "长线", "中长线", "长期", "分红", "股息", "排雷", "利润", "现金流",
            "市盈率", "PE", "低估", "高估", "价值", "护城河", "业绩", "季报", "年报", "负债"]
MARKET_WORDS = ["大盘", "指数", "市场", "行情", "板块", "行业", "赚钱效应", "市场情绪", "全市场"]
CHG_TRIGGER = 7.0
PE_LOW, PE_HIGH = 0.0, 100.0
CN = dt.timezone(dt.timedelta(hours=8))


def intent(question: str, has_code: bool = False) -> tuple[str, list[str], list[str]]:
    q = question.upper()
    t2 = [w for w in T2_WORDS if w.upper() in q]
    t1 = [w for w in T1_WORDS if w.upper() in q]
    if t1 and t2:
        return "both", t1, t2
    # 只有既没给 --code、问题里也没有 6 位代码时，才按大盘/板块问题处理
    if not has_code and any(w in q for w in MARKET_WORDS) and not re.search(r"(?<!\d)\d{6}(?!\d)", q):
        return ("market_track2" if t2 else "market"), t1, t2
    if t2:
        return "track2", t1, t2
    if t1:
        return "track1", t1, t2
    return "ambiguous", t1, t2


def latest_archive_day() -> Path | None:
    arch = DATA_DIR / "archive"
    days = sorted(p for p in arch.glob("20*/20*-*-*") if (p / "_manifest.json").exists())
    return days[-1] if days else None


def archive_hits(tc: str) -> tuple[str | None, list[str]]:
    """在最近一个已归档交易日里找这只票（零接口调用）。"""
    day = latest_archive_day()
    if not day:
        return None, []
    hits = []

    def load(name):
        f = day / f"{name}.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    for name, label in (("limit_up_pool", "涨停池"), ("limit_down_pool", "跌停池"), ("limit_break_pool", "炸板池")):
        rows = load(name) or []
        r = next((x for x in rows if x.get("thscode") == tc), None)
        if r:
            extra = f"（{r.get('continue_day_text')}）" if r.get("continue_day_text") else ""
            hits.append(f"{label}{extra}")
    lhb = load("dragon_tiger") or {}
    if any(x.get("thscode") == tc for x in lhb.get("stock_items") or []):
        hits.append("龙虎榜")
    hot = load("hot_stock") or {}
    r = next((x for x in hot.get("item") or [] if x.get("thscode") == tc), None)
    if r:
        hits.append(f"热榜第 {r.get('rank', '?')} 名" if r.get("rank") else "热榜")
    return day.name, hits


def in_trading_hours() -> bool:
    n = dt.datetime.now(CN)
    return n.weekday() < 5 and (9, 15) <= (n.hour, n.minute) <= (15, 0)


def triggers(tc: str) -> dict:
    out = {"code": tc, "hits": [], "archive_day": None, "calls": 0}
    snap = hf("market", "snapshot", "--thscodes", tc)["item"][0]
    val = hf("valuation", "snapshot", "--thscodes", tc)["item"][0]
    out["calls"] += 2
    chg = snap.get("price_change_ratio_pct")
    pe = val.get("pe_ttm")
    out.update({"name": val.get("name"), "chg_pct": chg, "pe_ttm": pe})
    if chg is not None and abs(chg) >= CHG_TRIGGER:
        out["hits"].append(f"当日涨跌幅 {chg:+.1f}%（≥ {CHG_TRIGGER:.0f}%）")
    if pe is None or pe < PE_LOW or pe > PE_HIGH:
        out["hits"].append("PE(TTM) 为负或缺失" if (pe is None or pe < 0) else f"PE(TTM) {pe:.0f} > {PE_HIGH:.0f}")
    day, arc = archive_hits(tc)
    out["archive_day"] = day
    out["hits"] += [f"{day} {h}" for h in arc]
    if in_trading_hours():
        try:
            items = hf("special", "anomaly-stock", "--thscodes", tc).get("item") or []
            out["calls"] += 1
            if items:
                out["hits"].append("今日异动：" + str(items[0].get("reason") or items[0].get("anomaly_reason") or "有"))
        except HFError:
            pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="双轨路由")
    ap.add_argument("--question", required=True)
    ap.add_argument("--code", help="6 位代码或 thscode；不给时从问题里找 6 位数字")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    kind, t1w, t2w = intent(a.question, has_code=bool(a.code))
    code = a.code
    if not code:
        m = re.search(r"(?<!\d)(\d{6})(?!\d)", a.question)
        code = m.group(1) if m else None
    if kind.startswith("market") and not a.code:
        res = {"intent": kind, "track1_words": t1w, "track2_words": t2w, "code": None, "run_track1": True,
               "run_track2": True, "track2_mode": "full" if kind == "market_track2" else "light",
               "order": "轨道二在前" if kind == "market_track2" else "轨道一在前",
               "reasons": ["大盘/板块问题：轨道一跑 market_stage.py（阶段与宽度）；轨道二做市场情绪复盘"
                           + ("" if kind == "market_track2" else "（只写一段情绪概况）")]}
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"路由：轨道一+轨道二（{res['order']}；轨道二模式 {res['track2_mode']}）\n意图：{kind}")
            print(f"- {res['reasons'][0]}")
        return 0
    res = {"intent": kind, "track1_words": t1w, "track2_words": t2w, "code": None,
           "run_track1": kind in ("track1", "both", "ambiguous"),
           "run_track2": kind in ("track2", "both"), "track2_mode": "full" if kind in ("track2", "both") else "none",
           "reasons": []}
    if code:
        try:
            tc = thscode(code)
        except ValueError as e:
            print(f"代码无法识别：{e}", file=sys.stderr)
            return 2
        res["code"] = tc
        is_fund = tc[:1] == "5" or tc[:2] in ("15", "16", "18")
        if is_fund:
            res.update(run_track1=True, run_track2=False, track2_mode="context",
                       reasons=["基金/ETF：只走轨道一（阶段扫描 + 持仓计划），轨道二只作背景"])
        elif kind == "ambiguous":
            try:
                t = triggers(tc)
            except HFError as e:
                print(f"取数失败，按只跑轨道一处理：{e}", file=sys.stderr)
                return 2
            res["triggers"] = t
            if t["hits"]:
                res.update(run_track2=True, track2_mode="full", reasons=["意图不明确，但命中情绪特征：" + "；".join(t["hits"])])
            else:
                res.update(track2_mode="light", reasons=["意图不明确，未命中情绪特征：轨道二只写一行轻量标注"])
    elif kind == "ambiguous":
        res["reasons"].append("没有代码：先用 hithink-finance symbol search 消歧，再带 --code 重跑")
    if not res["reasons"]:
        res["reasons"].append({"track1": "问题只含轨道一意图词", "track2": "问题只含轨道二意图词",
                               "both": "问题同时含两类意图词"}.get(kind, ""))
    order = "轨道二在前" if res["run_track2"] and (kind == "track2" or res.get("triggers", {}).get("hits")) else "轨道一在前"
    res["order"] = order if res["run_track1"] and res["run_track2"] else ("只轨道二" if res["run_track2"] else "只轨道一")

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        tracks = "+".join(x for x, on in (("轨道一", res["run_track1"]), ("轨道二", res["run_track2"])) if on)
        print(f"路由：{tracks or '无'}（{res['order']}；轨道二模式 {res['track2_mode']}）")
        print(f"意图：{kind}｜轨道一词 {t1w or '无'}｜轨道二词 {t2w or '无'}")
        for r in res["reasons"]:
            print(f"- {r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
