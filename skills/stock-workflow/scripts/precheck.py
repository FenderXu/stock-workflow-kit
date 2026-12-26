#!/usr/bin/env python3
"""A 股个股买前体检：利润来源拆解 + 三条硬指标 + 269 不买信号。

数据全部来自 hithink-finance（同花顺金融数据 API），只用标准库。
用法：
    python3 precheck.py 603127          # Markdown 报告
    python3 precheck.py 002412 --json   # 机器可读
退出码：0 = 硬指标全部通过且今日没有命中 269 不买信号；1 = 硬指标未通过；
        2 = 取数失败或不适用；3 = 硬指标通过但今日命中 269 不买信号（当天不买）。
只管 B 仓个股买入；A 仓底仓/ETF 按使用者自己写好的持仓计划操作，未通过不是卖出依据。
规则口径见 ../references/discipline.md，改阈值时两处一起改。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import hf, limit_pct as _limit_pct, thscode  # noqa: E402

# ---- 阈值（与 references/discipline.md 保持一致）----
NONCORE_MAX = 0.50          # 营业利润中非主业部分占比上限
OCF_MIN = 0.50              # 经营现金流 / 归母净利 下限（年内累计口径）
DEBT_MAX = 60.0             # 资产负债率 %
PE_MAX = 40.0
PCTL_MAX = 80.0             # 近 3 年收盘价分位 %
AMOUNT_MIN = 1e8            # 近 20 日日均成交额（元）
CHG_MAX = 5.0               # 当日涨幅 %
MA20_GAP_MAX = 10.0         # 收盘高于 MA20 的幅度 %
RET5_MAX = 15.0             # 近 5 日累计涨幅 %


def yi(x: float | None) -> str:
    return "—" if x is None else f"{x / 1e8:.2f} 亿"


def pct(x: float | None, nd: int = 1) -> str:
    return "—" if x is None else f"{x:.{nd}f}%"


def yoy(now: float, prev: float | None) -> float | None:
    if prev is None or prev == 0:
        return None
    return (now - prev) / abs(prev) * 100


def run(code: str) -> dict:
    tc = thscode(code)
    if tc[:1] == "5" or tc[:2] in ("15", "16", "18"):
        raise ValueError("这是基金/ETF 代码：本体检只适用于个股，ETF 按使用者自己的持仓计划处理")
    now_ms = int(time.time() * 1000)

    val = hf("valuation", "snapshot", "--thscodes", tc)["item"][0]
    name = val.get("name") or tc
    inc = hf("financials", "income", "--thscode", tc, "--period", "quarterly", "--limit", "8")["item"]
    cfs = hf("financials", "cash-flow", "--thscode", tc, "--period", "quarterly", "--limit", "4")["item"]
    bss = hf("financials", "balance-sheet", "--thscode", tc, "--period", "quarterly", "--limit", "4")["item"]
    kl = hf("market", "history", "--thscode", tc, "--start-ms", str(now_ms - 1100 * 86400 * 1000),
            "--end-ms", str(now_ms), "--adjust", "forward")["item"]

    # ---------- 利润来源（年内累计口径，与上年同期比）----------
    cur = inc[0]
    same = lambda r: r["fiscal_year"] == cur["fiscal_year"] and r["fiscal_period"] == cur["fiscal_period"]
    cf = next((r for r in cfs if same(r)), None)
    bs = next((r for r in bss if same(r)), None)
    if cf is None or bs is None:
        raise ValueError(f"现金流量表/资产负债表没有 {cur['fiscal_year']}{cur['fiscal_period']} 这一期，三张表报告期对不上，暂不计算")
    prev = next((r for r in inc[1:] if r["fiscal_period"] == cur["fiscal_period"]
                 and r["fiscal_year"] == cur["fiscal_year"] - 1), None)

    def core(r):  # 主业营业利润 = 营业总收入 − 营业总成本（不含投资收益、公允价值变动、其他收益、减值等）
        return r["operating_income"] - r["operating_expenses"]

    core_now, op_now = core(cur), cur["operating_profit"]
    core_prev = core(prev) if prev else None
    noncore_now = op_now - core_now
    noncore_share = noncore_now / op_now if op_now > 0 else None
    np_now = cur["parent_holder_net_profit"]
    np_prev = prev["parent_holder_net_profit"] if prev else None
    core_yoy, np_yoy = yoy(core_now, core_prev), yoy(np_now, np_prev)
    rev_yoy = yoy(cur["operating_income"], prev["operating_income"] if prev else None)

    profit_flags = []
    if core_now <= 0:
        profit_flags.append("主业营业利润为负或为零：利润全部来自主业以外")
    if noncore_share is not None and noncore_share > 0.30:
        lvl = "🔴" if noncore_share > NONCORE_MAX else "🟠"
        profit_flags.append(f"{lvl} 营业利润 {noncore_share:.0%} 来自主业以外（投资收益/公允价值变动/其他收益/减值等）")
    if core_yoy is not None and np_yoy is not None and np_yoy > 0 and core_now < (core_prev or 0):
        profit_flags.append(f"🟠 净利润同比 {np_yoy:+.0f}%，但主业营业利润同比 {core_yoy:+.0f}%：增长不是主业带来的（常见于去年投资亏损、资产重估、补贴）")
    if prev and prev["operating_profit"] > 0:
        prev_share = (prev["operating_profit"] - core_prev) / prev["operating_profit"]
        if prev_share < -0.2 and (noncore_share or 0) > -0.05:
            profit_flags.append(f"🟡 上年同期非主业项目拖累营业利润 {-prev_share:.0%}，今年的净利增速有低基数成分")

    # ---------- 行情与趋势 ----------
    closes = [r["close_price"] for r in kl]
    if len(closes) < 61:
        raise ValueError(f"只有 {len(closes)} 个交易日行情，不足 60 日，不适用（次新股不进 B 仓）")
    last, prev_close = closes[-1], closes[-2]
    ma = lambda n: sum(closes[-n:]) / n
    ma20, ma60 = ma(20), ma(60)
    lt = time.localtime()
    bar_date = time.strftime("%Y-%m-%d", time.localtime(kl[-1]["date_ms"] / 1000))
    intraday = (bar_date == time.strftime("%Y-%m-%d", lt) and lt.tm_wday < 5
                and (9, 15) <= (lt.tm_hour, lt.tm_min) < (15, 0))
    done = kl[-21:-1] if intraday else kl[-20:]   # 盘中不把未收盘的当天算进日均成交额
    amt20 = sum(r["turnover"] for r in done) / 20
    pctl = sum(c <= last for c in closes) / len(closes) * 100
    chg = (last / prev_close - 1) * 100
    ret5 = (last / closes[-6] - 1) * 100
    gap20 = (last / ma20 - 1) * 100
    if intraday:
        bar_date += "（盘中价，规则按收盘价，收盘后请重跑确认）"

    # ---------- 近 60 日密集成交区（最大换手重叠箱体，仅客观锚点，不参与硬指标与买卖判定）----------
    dense_zone = None
    try:
        win = kl[-60:]
        lo = min(float(r["low_price"]) for r in win)
        hi = max(float(r["high_price"]) for r in win)
        if hi > lo + 1e-9:
            n_bins = 10
            step = (hi - lo) / n_bins
            cnt = [0] * n_bins
            amt_w = [0.0] * n_bins
            for r in win:
                i0 = max(0, min(n_bins - 1, int((float(r["low_price"]) - lo) / step)))
                i1 = max(0, min(n_bins - 1, int((float(r["high_price"]) - lo) / step)))
                span = i1 - i0 + 1
                am = float(r.get("turnover") or 0.0) / span
                for idx in range(i0, i1 + 1):
                    cnt[idx] += 1
                    amt_w[idx] += am
            valid = [i for i, c in enumerate(cnt) if c >= 4]
            core = max(valid, key=lambda i: amt_w[i]) if valid else max(range(n_bins), key=lambda i: cnt[i])
            thresh = max(4, (cnt[core] + 1) // 2)
            left, right = core, core
            while left > 0 and cnt[left - 1] >= thresh:
                left -= 1
            while right < n_bins - 1 and cnt[right + 1] >= thresh:
                right += 1
            dense_zone = {
                "window_days": len(win),
                "low": round(lo + left * step, 2),
                "high": round(lo + (right + 1) * step, 2),
                "core_overlap_bars": cnt[core],
            }
    except Exception:
        dense_zone = None

    # ---------- 三条硬指标 ----------
    ocf_ratio = cf["act_cash_flow_net"] / np_now if np_now > 0 else None
    debt = bs["total_debt"] / bs["assets_total"] * 100 if bs.get("assets_total") else None
    pe = val.get("pe_ttm")
    is_st = "ST" in name.upper()

    # ---------- 公告、质押与限售解禁自动扫雷（近 1 年）----------
    risk_info = None
    try:
        import risk_scan as _rs
        risk_info = _rs.scan(tc)
    except Exception:
        risk_info = None

    checks = [
        ("① 基本面", "主业营业利润 > 0 且同比不下降（缺上年同期判未通过）",
         core_now > 0 and core_prev is not None and core_now >= core_prev,
         f"{yi(core_now)}（上年同期 {yi(core_prev)}，"
         + ("扭亏）" if core_prev is not None and core_prev < 0 < core_now else f"同比 {pct(core_yoy, 0)}）")),
        ("① 基本面", f"营业利润中非主业占比 ≤ {NONCORE_MAX:.0%}", noncore_share is not None and noncore_share <= NONCORE_MAX,
         "—" if noncore_share is None else f"{noncore_share:.0%}"),
        ("① 基本面", f"经营现金流 / 归母净利 ≥ {OCF_MIN:.0%}", ocf_ratio is not None and ocf_ratio >= OCF_MIN,
         "—" if ocf_ratio is None else f"{ocf_ratio:.0%}"),
        ("① 基本面", f"资产负债率 ≤ {DEBT_MAX:.0f}%", debt is not None and debt <= DEBT_MAX, pct(debt)),
        ("① 基本面", "非 ST", not is_st, name),
    ]
    if risk_info and risk_info["notices"]["ok"]:
        n_info = risk_info["notices"]
        reds = n_info["red_flags"]
        if reds:
            val_txt = f"🔴 命中 {len(reds)} 条：{reds[0]['date']} [{reds[0]['category']}]"
        else:
            cov = f"至 {n_info['oldest_date']}" if n_info["oldest_date"] else ""
            val_txt = f"未发现（扫 {n_info['scanned_count']} 条{cov}）"
        checks.append(("① 基本面", "近 1 年公告无立案/处罚/司法冻结/退市风险", not reds, val_txt))

    checks += [
        ("② 估值", f"0 < PE(TTM) ≤ {PE_MAX:.0f}", pe is not None and 0 < pe <= PE_MAX, "—" if pe is None else f"{pe:.1f}"),
        ("② 估值", f"近 3 年收盘价分位 ≤ {PCTL_MAX:.0f}%", pctl <= PCTL_MAX, pct(pctl, 0)),
        ("③ 趋势", "收盘价在 MA60 上方", last > ma60, f"收盘 {last:.2f} / MA60 {ma60:.2f}"),
        ("③ 趋势", "近 20 日日均成交额 ≥ 1 亿", amt20 >= AMOUNT_MIN, yi(amt20)),
    ]

    manual = []
    if not (risk_info and risk_info["notices"]["ok"]):
        manual.append("无立案/冻结/行政处罚（本轮公告未获取，需人工查公告）")
    if risk_info:
        pl = risk_info["pledge"]
        if pl.get("needs_manual_check"):
            manual.append(f"控股股东质押 ≤ 50%（{pl['summary']}，须人工核对控股股东单人占比）")
        elif pl.get("ok") and (pl.get("current_ratio_pct") or 0) > 0:
            manual.append(f"控股股东单人质押 ≤ 50%（{pl['summary']}，总质押低但极分散股权可复核）")
    else:
        manual.append("控股股东质押 ≤ 50%（本轮未获取，查公告或 a-stock-data）")
    manual.append("主要靠题材脉冲（重组预期/转债下修/概念首板，或小盘冷门题材短视频/社群突然刷屏但无基本面兑现的影子投流）的一票否决（人工判断）")
    if not (risk_info and risk_info["unlock"]["ok"]):
        manual.append("下一个交易日是否有限售股解禁或财报披露（命中则当天不买）")
    else:
        manual.append("下一个交易日是否有财报披露（命中则当天不买；限售解禁已自动核查）")
    if debt is not None and debt > 80:
        manual.append("资产负债率超 80%：若为银行/保险/券商等金融股，本体检口径不适用，金融股不进 B 仓")

    limit_pct = _limit_pct(tc, time.strftime("%Y-%m-%d"), is_st) - 0.5   # 留 0.5 个点容差
    signals = [
        (f"当日涨幅 > {CHG_MAX:.0f}%", chg > CHG_MAX, pct(chg)),
        (f"收盘高于 MA20 超过 {MA20_GAP_MAX:.0f}%", gap20 > MA20_GAP_MAX, pct(gap20)),
        (f"近 5 日累计涨幅 > {RET5_MAX:.0f}%", ret5 > RET5_MAX, pct(ret5)),
        ("涨停", chg >= limit_pct, pct(chg)),
        ("收盘在 MA60 下方（不接飞刀）", last <= ma60, f"{last:.2f} vs {ma60:.2f}"),
    ]
    if risk_info and risk_info["unlock"]["ok"]:
        signals.append(("近期（含次日）限售股解禁", risk_info["imminent_unlock"], risk_info["unlock"]["summary"]))

    # ---------- 可选附加：温斯坦阶段定位（仅作客观锚点，不改动三条硬指标与退出码）----------
    stage_info = None
    try:
        import os as _os
        sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
        import market_stage as _ms
        stage_info = _ms.run_single_stock(tc)
    except Exception:
        stage_info = None

    return {
        "code": tc, "name": name, "bar_date": bar_date,
        "report": f"{cur['fiscal_year']}{cur['fiscal_period']}（年内累计）",
        "stage": stage_info,
        "dense_zone_60d": dense_zone,
        "risk_scan": risk_info,
        "profit": {"revenue": cur["operating_income"], "revenue_yoy": rev_yoy, "core_op": core_now,
                   "core_op_prev": core_prev, "core_yoy": core_yoy, "op_profit": op_now,
                   "noncore": noncore_now, "noncore_share": noncore_share,
                   "net_profit": np_now, "net_profit_yoy": np_yoy, "flags": profit_flags},
        "checks": [{"group": g, "rule": r, "pass": bool(ok), "value": v} for g, r, ok, v in checks],
        "manual": manual,
        "no_buy_signals": [{"rule": r, "hit": bool(h), "value": v} for r, h, v in signals],
        "hard_pass": all(ok for _, _, ok, _ in checks),
        "can_buy_today": all(ok for _, _, ok, _ in checks) and not any(h for _, h, _ in signals),
        "scope": "只管 B 仓个股买入；A 仓底仓/ETF 按使用者自己写好的持仓计划操作，未通过不是卖出依据",
    }


def to_md(d: dict) -> str:
    p = d["profit"]
    st_line = []
    st = d.get("stage")
    if st and st.get("stock_stage"):
        ss = st["stock_stage"]
        ind = st.get("industry") or {}
        ind_st = ind.get("stage") or {}
        ind_part = f"；所属行业 {ind.get('name', '—')}：{ind_st.get('stage_label', '—')}（{ind_st.get('sub_stage', '—')}）" if ind_st else ""
        st_line = [f"温斯坦阶段：**{ss['stage_label']}（{ss['sub_stage']}）**，60日相对沪深300 {ss['rs60_pct']:+.1f}%{ind_part}（仅作阶段参考，不参与硬指标判定）。"]
    out = [f"## {d['name']}（{d['code']}）买前体检",
           f"> {d['scope']}。",
           f"行情截至 {d['bar_date']}；财报 {d['report']}。数据由同花顺金融数据 API 提供。", *st_line]
    dz = d.get("dense_zone_60d")
    if dz:
        out.append(f"近 {dz['window_days']} 日密集成交区（客观换手箱体，仅作支撑/压力观察，破位清仓法已被回测否定）：**{dz['low']:.2f}–{dz['high']:.2f}**（主档重叠 {dz['core_overlap_bars']} 根 K 线）。")
    out += ["",
           "### 一、利润从哪来",
           "| 项目 | 数值 |", "| --- | --- |",
           f"| 营业总收入 | {yi(p['revenue'])}（同比 {pct(p['revenue_yoy'], 0)}） |",
           f"| 主业营业利润（收入−营业总成本） | {yi(p['core_op'])}（上年同期 {yi(p['core_op_prev'])}） |",
           f"| 营业利润 | {yi(p['op_profit'])}，其中主业以外 {yi(p['noncore'])}"
           + (f"（{p['noncore_share']:.0%}）" if p['noncore_share'] is not None else "") + " |",
           f"| 归母净利润 | {yi(p['net_profit'])}（同比 {pct(p['net_profit_yoy'], 0)}） |", ""]
    out += [f"- {f}" for f in p["flags"]] or ["- 未发现利润来源异常"]
    out += ["", "### 二、三条硬指标", "| 组 | 规则 | 实际 | 结果 |", "| --- | --- | --- | --- |"]
    out += [f"| {c['group']} | {c['rule']} | {c['value']} | {'✅' if c['pass'] else '❌'} |" for c in d["checks"]]
    out += [f"- 需人工核对：{m}" for m in d["manual"]]
    out += ["", "### 三、269 不买信号（任一命中，当天不买）", "| 信号 | 实际 | 命中 |", "| --- | --- | --- |"]
    out += [f"| {s['rule']} | {s['value']} | {'⛔' if s['hit'] else '—'} |" for s in d["no_buy_signals"]]
    rk = d.get("risk_scan")
    if rk:
        n = rk["notices"]
        src_map = {"hithink-finance": "同花顺公告 API", "cninfo": "巨潮资讯官方信披"}
        out += ["", "### 四、公告、质押与解禁扫描（近 1 年）"]
        if n["ok"]:
            cov = f"覆盖至 {n['oldest_date']}" if n["oldest_date"] else "近 1 年无公告"
            out.append(f"- 公告（{src_map.get(n['source'], n['source'])}）：扫描 {n['scanned_count']} 条（{cov}），红灯 {len(n['red_flags'])} 条 / 黄灯 {len(n['yellow_flags'])} 条")
            for r in n["red_flags"][:4]:
                out.append(f"  - 🔴 `{r['date']}` [{r['category']}] {r['title']}")
            for y in n["yellow_flags"][:4]:
                out.append(f"  - 🟡 `{y['date']}` [{y['category']}] {y['title']}")
        else:
            out.append(f"- 公告：⚠️ 本轮未获取（{n.get('error', '')}），请人工核查立案/冻结公告")
        out.append(f"- 股权质押：{rk['pledge']['summary']}")
        out.append(f"- 限售解禁：{rk['unlock']['summary']}")
    if not d["hard_pass"]:
        verdict = "**结论：三条硬指标未通过**，不进入 B 仓候选。"
    elif not d["can_buy_today"]:
        verdict = "**结论：硬指标通过，但 ⛔ 今日命中 269 不买信号，当天不买**。"
    else:
        verdict = "**结论：硬指标通过，今日没有命中不买信号**；仍需完成上面的人工核对，并遵守你自己的 B 仓限制（有个人外挂时见文末提醒）。"
    out += ["", verdict]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="A 股个股买前体检")
    ap.add_argument("code", help="6 位代码或 thscode，如 603127 / 002412.SZ")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        d = run(a.code)
    except Exception as e:  # noqa: BLE001
        print(f"取数失败：{e}", file=sys.stderr)
        return 2
    print(json.dumps(d, ensure_ascii=False, indent=2) if a.json else to_md(d))
    return 1 if not d["hard_pass"] else (0 if d["can_buy_today"] else 3)


if __name__ == "__main__":
    sys.exit(main())
