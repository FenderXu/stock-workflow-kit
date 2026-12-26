#!/usr/bin/env python3
"""A 股持仓跨期体检跟踪器（独立实现，纯 Python 3 标准库 + hithink-finance CLI）。

功能：
  按固定客观维度（主业营业利润、单季归母净利、毛利率、非主业占比、经营现金流、
  资产负债率、估值、温斯坦阶段、流动性）记录每期快照，自动对照上一期计算 delta（↑/↓/→）
  与四档状态（🟢正常 / 🟡留意 / 🔴恶化 / ⚪无增量），并对照 discipline.md 检查
  基本面卖出红线（主业营业利润转负、经营现金流转负、单季亏损）。

用法：
    python3 track_position.py check 600519                                      # 拉取当前快照并对比上期
    python3 track_position.py replay 600519 --dates 2025-11-03,2026-05-06,2026-09-01,2026-12-18  # 历史零前视回放
    python3 track_position.py history 600519                                    # 查看已保存历史跟踪记录
    python3 track_position.py list                                              # 列出所有跟踪标的

数据由同花顺金融数据 API 提供。所有输出仅供持仓体检，不构成买卖建议。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

# 同目录导入 market_stage 工具函数
sys.path.insert(0, str(Path(__file__).resolve().parent))
import market_stage as ms  # noqa: E402

TRACK_DIR = Path.home() / ".agents" / "stock-workflow-data" / "tracking"
STATUS_ICON = {"g": "🟢", "y": "🟡", "r": "🔴", "n": "⚪"}
Q_NUM = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4, "FY": 4}


def statutory_deadline(fy: int, fp: str) -> str:
    if fp == "Q1":
        return f"{fy:04d}-04-30"
    if fp == "Q2":
        return f"{fy:04d}-08-31"
    if fp == "Q3":
        return f"{fy:04d}-10-31"
    return f"{fy + 1:04d}-04-30"


def effective_avail_date(fy: int, fp: str, rd_ms: int | None, pe_ms: int | None) -> str:
    """防前视披露日：同花顺历史对比期 report_date_ms 可能被次年覆写，超出法定截止日+60天则回退法定截止日。"""
    dl = statutory_deadline(fy, fp)
    if rd_ms is not None and pe_ms is not None:
        rd = dt.datetime.fromtimestamp(rd_ms / 1000, tz=dt.timezone(dt.timedelta(hours=8))).date()
        pe = dt.datetime.fromtimestamp(pe_ms / 1000, tz=dt.timezone(dt.timedelta(hours=8))).date()
        if pe < rd <= dt.date.fromisoformat(dl) + dt.timedelta(days=60):
            return rd.isoformat()
    return dl


def fetch_financial_bundle(tc: str) -> dict[str, Any]:
    """一次拉取最近 12 期季报（约 3 年），供单次检查或跨年历史回放复用。"""
    inc = ms.hf("financials", "income", "--thscode", tc, "--period", "quarterly", "--limit", "12")["item"]
    cfs = ms.hf("financials", "cash-flow", "--thscode", tc, "--period", "quarterly", "--limit", "12")["item"]
    bss = ms.hf("financials", "balance-sheet", "--thscode", tc, "--period", "quarterly", "--limit", "12")["item"]
    return {"inc": inc, "cfs": cfs, "bss": bss}


def build_snapshot(tc: str, as_of: str | None = None, fin_bundle: dict | None = None, kline_cache: list[dict] | None = None, include_risk: bool | None = None) -> dict[str, Any]:
    """构建截至 as_of（或最新交易日）的客观持仓体检快照，严格零前视。"""
    is_live = as_of is None
    if include_risk is None:
        include_risk = is_live
    eff_date = as_of or dt.date.today().isoformat()
    fin = fin_bundle or fetch_financial_bundle(tc)

    # 1. 选出 as_of 当日已披露的最新季报
    disclosed_inc = []
    for r in fin["inc"]:
        av = effective_avail_date(r["fiscal_year"], r["fiscal_period"], r.get("report_date_ms"), r.get("period_end_ms"))
        if av <= eff_date:
            disclosed_inc.append((av, r))
    disclosed_inc.sort(key=lambda x: (x[1]["fiscal_year"], Q_NUM.get(x[1]["fiscal_period"], 0)), reverse=True)
    if not disclosed_inc:
        raise RuntimeError(f"{tc} 在 {eff_date} 前无已披露季报")

    avail_date, cur = disclosed_inc[0]
    fy, fp = cur["fiscal_year"], cur["fiscal_period"]
    q_idx = Q_NUM.get(fp, 0)
    prev_yoy = next((r for _, r in disclosed_inc if r["fiscal_year"] == fy - 1 and r["fiscal_period"] == fp), None)
    prev_q = next((r for _, r in disclosed_inc if r["fiscal_year"] == fy and Q_NUM.get(r["fiscal_period"], 0) == q_idx - 1), None) if q_idx > 1 else None
    cf = next((r for r in fin["cfs"] if r["fiscal_year"] == fy and r["fiscal_period"] == fp), None)
    bs = next((r for r in fin["bss"] if r["fiscal_year"] == fy and r["fiscal_period"] == fp), None)

    rev = cur.get("operating_income")
    cost = cur.get("operating_costs")
    exp = cur.get("operating_expenses")
    op = cur.get("operating_profit")
    np_ytd = cur.get("parent_holder_net_profit")
    core_op = (rev - exp) if (rev is not None and exp is not None) else None
    core_prev = (prev_yoy["operating_income"] - prev_yoy["operating_expenses"]) if (prev_yoy and prev_yoy.get("operating_income") is not None and prev_yoy.get("operating_expenses") is not None) else None
    core_yoy = ((core_op - core_prev) / abs(core_prev) * 100.0) if (core_op is not None and core_prev not in (None, 0)) else None
    noncore_share = ((op - core_op) / op * 100.0) if (op and op > 0 and core_op is not None) else None
    gm = ((1.0 - cost / rev) * 100.0) if (rev and rev > 0 and cost is not None) else None
    gm_prev = ((1.0 - prev_yoy["operating_costs"] / prev_yoy["operating_income"]) * 100.0) if (prev_yoy and prev_yoy.get("operating_income") and prev_yoy.get("operating_costs") is not None) else None
    gm_yoy_diff = (gm - gm_prev) if (gm is not None and gm_prev is not None) else None

    # 单季归母净利（Q1=累计值，Q2/Q3/Q4=当期累计−上季累计）
    if np_ytd is not None:
        if q_idx == 1:
            single_q_np = np_ytd
        elif prev_q and prev_q.get("parent_holder_net_profit") is not None:
            single_q_np = np_ytd - prev_q["parent_holder_net_profit"]
        else:
            single_q_np = None
    else:
        single_q_np = None

    ocf = cf.get("act_cash_flow_net") if cf else None
    ocf_ratio = (ocf / np_ytd * 100.0) if (ocf is not None and np_ytd and np_ytd > 0) else None
    debt_ratio = (bs["total_debt"] / bs["assets_total"] * 100.0) if (bs and bs.get("assets_total") and bs.get("total_debt") is not None) else None

    # 2. 行情、流动性与温斯坦阶段（截至 as_of）
    st_info = ms.run_single_stock(tc, as_of=as_of)
    stk_st = st_info["stock_stage"]
    ind_info = st_info["industry"]

    if kline_cache is None:
        end_d = dt.date.fromisoformat(eff_date)
        start_d = end_d - dt.timedelta(days=120)
        s_ms = str(int(dt.datetime(start_d.year, start_d.month, start_d.day, tzinfo=dt.timezone.utc).timestamp() * 1000))
        e_ms = str(int(dt.datetime(end_d.year, end_d.month, end_d.day, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp() * 1000))
        kl_raw = ms.hf("market", "history", "--thscode", tc, "--start-ms", s_ms, "--end-ms", e_ms, "--adjust", "forward")["item"]
    else:
        kl_raw = kline_cache

    kl_cut = []
    for r in kl_raw:
        d_s = dt.datetime.fromtimestamp(r["date_ms"] / 1000, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
        if d_s <= eff_date:
            kl_cut.append((d_s, r))
    kl_cut.sort(key=lambda x: x[0])
    amt20 = sum(r["turnover"] for _, r in kl_cut[-20:]) / min(20, len(kl_cut)) if kl_cut else None
    bar_date = kl_cut[-1][0] if kl_cut else eff_date
    close_p = kl_cut[-1][1]["close_price"] if kl_cut else None

    # 3. 估值：仅在实时模式下取官方 valuation snapshot；历史回放不编数（留 None -> ⚪无增量）
    pe_ttm, pb_mrq = None, None
    name = st_info["name"]
    if is_live:
        val = ms.hf("valuation", "snapshot", "--thscodes", tc)["item"][0]
        pe_ttm = val.get("pe_ttm")
        pb_mrq = val.get("pb_mrq")
        name = val.get("name") or name

    # 4. 维度状态评定（g/y/r/n）与基本面卖出红线检查
    red_alerts = []

    if core_op is None:
        st_core = "n"
    elif core_op <= 0:
        st_core = "r"
        red_alerts.append("主业营业利润转负（触发 discipline.md 基本面卖出条件）")
    elif core_yoy is not None and core_yoy < 0:
        st_core = "y"
    else:
        st_core = "g"

    if single_q_np is None:
        st_sq = "n"
    elif single_q_np <= 0:
        st_sq = "r"
        red_alerts.append(f"{fy}{fp} 单季归母净利润转负（{single_q_np/1e8:.2f} 亿）")
    else:
        st_sq = "g"

    if gm is None:
        st_gm = "n"
    elif gm_yoy_diff is not None and gm_yoy_diff < -5.0:
        st_gm = "r"
        red_alerts.append(f"毛利率同比大幅下滑 {gm_yoy_diff:+.1f}pct（降至 {gm:.1f}%）")
    elif gm_yoy_diff is not None and gm_yoy_diff < -2.0:
        st_gm = "y"
    else:
        st_gm = "g"

    if noncore_share is None:
        st_nc = "n"
    elif noncore_share > 50.0:
        st_nc = "r"
    elif noncore_share > 30.0:
        st_nc = "y"
    else:
        st_nc = "g"

    if ocf is None:
        st_ocf = "n"
    elif ocf <= 0:
        st_ocf = "r"
        red_alerts.append("经营现金流净额转负（触发 discipline.md 基本面卖出条件）")
    elif ocf_ratio is not None and ocf_ratio < 50.0:
        st_ocf = "y"
    else:
        st_ocf = "g"

    if debt_ratio is None:
        st_debt = "n"
    elif debt_ratio > 75.0:
        st_debt = "r"
    elif debt_ratio > 60.0:
        st_debt = "y"
    else:
        st_debt = "g"

    if pe_ttm is None:
        st_val = "n"
    elif pe_ttm <= 0 or pe_ttm > 40.0:
        st_val = "r"
    elif pe_ttm > 25.0:
        st_val = "y"
    else:
        st_val = "g"

    if stk_st is None:
        st_stage = "n"
    elif stk_st["stage"] == 2:
        st_stage = "g"
    elif stk_st["stage"] in (1, 3):
        st_stage = "y"
    else:
        st_stage = "r"

    if amt20 is None:
        st_liq = "n"
    elif amt20 >= 1e8:
        st_liq = "g"
    elif amt20 >= 3e7:
        st_liq = "y"
    else:
        st_liq = "r"

    # 5. 公告与合规红线自动扫雷（仅实时 check 默认开启，历史 replay 保持离线零前视）
    risk_info = None
    st_comp = "n"
    comp_summary = "未扫描（历史回放模式）"
    if include_risk:
        try:
            import risk_scan as _rs
            risk_info = _rs.scan(tc, as_of=eff_date if not is_live else None)
            n_info = risk_info["notices"]
            if n_info["ok"]:
                reds = n_info["red_flags"]
                yellows = n_info["yellow_flags"]
                if reds:
                    st_comp = "r"
                    comp_summary = f"命中 {len(reds)} 条红灯：{reds[0]['date']} [{reds[0]['category']}]"
                    for rf in reds[:3]:
                        red_alerts.append(f"近 1 年公告命中红灯：{rf['date']} [{rf['category']}] {rf['title']}（触发 discipline.md 立案/冻结退出红线）")
                elif yellows:
                    st_comp = "y"
                    comp_summary = f"无红灯，有 {len(yellows)} 条黄灯（如 {yellows[0]['date']} [{yellows[0]['category']}]）"
                else:
                    st_comp = "g"
                    cov = f"至 {n_info['oldest_date']}" if n_info["oldest_date"] else ""
                    comp_summary = f"未发现立案/冻结（扫 {n_info['scanned_count']} 条{cov}）"
            else:
                st_comp = "n"
                comp_summary = "本轮未获取（需人工查公告）"
        except Exception:
            st_comp = "n"
            comp_summary = "本轮未获取（需人工查公告）"

    return {
        "thscode": tc,
        "name": name,
        "as_of": bar_date,
        "report": f"{fy}{fp}",
        "avail_date": avail_date,
        "close": round(close_p, 3) if close_p is not None else None,
        "metrics": {
            "core_op_yi": round(core_op / 1e8, 3) if core_op is not None else None,
            "core_yoy_pct": round(core_yoy, 1) if core_yoy is not None else None,
            "single_q_np_yi": round(single_q_np / 1e8, 3) if single_q_np is not None else None,
            "gross_margin_pct": round(gm, 2) if gm is not None else None,
            "gm_yoy_diff_pct": round(gm_yoy_diff, 2) if gm_yoy_diff is not None else None,
            "noncore_share_pct": round(noncore_share, 1) if noncore_share is not None else None,
            "ocf_yi": round(ocf / 1e8, 3) if ocf is not None else None,
            "ocf_ratio_pct": round(ocf_ratio, 1) if ocf_ratio is not None else None,
            "debt_ratio_pct": round(debt_ratio, 1) if debt_ratio is not None else None,
            "pe_ttm": round(pe_ttm, 2) if pe_ttm is not None else None,
            "pb_mrq": round(pb_mrq, 2) if pb_mrq is not None else None,
            "amt20_yi": round(amt20 / 1e8, 3) if amt20 is not None else None,
            "stock_stage": stk_st["sub_stage"] if stk_st else None,
            "industry_name": ind_info["name"] if ind_info else None,
            "industry_stage": ind_info["stage"]["sub_stage"] if (ind_info and ind_info.get("stage")) else None,
            "compliance_summary": comp_summary,
        },
        "statuses": {
            "core_op": st_core,
            "single_q_np": st_sq,
            "gross_margin": st_gm,
            "noncore_share": st_nc,
            "ocf": st_ocf,
            "debt_ratio": st_debt,
            "valuation": st_val,
            "stage": st_stage,
            "liquidity": st_liq,
            "compliance": st_comp,
        },
        "risk_scan": risk_info,
        "red_alerts": red_alerts,
    }


def fmt_delta(cur: float | None, prev: float | None, unit: str = "", pct_mode: bool = False) -> str:
    if cur is None or prev is None:
        return "—"
    diff = cur - prev
    if abs(diff) < 1e-6:
        return "→ 持平"
    arrow = "↑" if diff > 0 else "↓"
    if pct_mode and prev != 0:
        rel = diff / abs(prev) * 100.0
        return f"{arrow} {rel:+.1f}%"
    return f"{arrow} {diff:+.2f}{unit}"


def compare_two(cur: dict, prev: dict | None) -> list[dict]:
    cm = cur["metrics"]
    pm = prev["metrics"] if prev else {}
    st = cur["statuses"]
    rows = [
        ("主业营业利润", f"{cm['core_op_yi']:.2f} 亿（同比 {cm['core_yoy_pct']:+.1f}%）" if cm["core_op_yi"] is not None and cm["core_yoy_pct"] is not None else (f"{cm['core_op_yi']:.2f} 亿" if cm["core_op_yi"] is not None else "本期无增量"),
         fmt_delta(cm["core_yoy_pct"], pm.get("core_yoy_pct"), "pct"), st["core_op"]),
        ("单季归母净利", f"{cm['single_q_np_yi']:.2f} 亿" if cm["single_q_np_yi"] is not None else "本期无增量",
         fmt_delta(cm["single_q_np_yi"], pm.get("single_q_np_yi"), "亿"), st["single_q_np"]),
        ("销售毛利率", f"{cm['gross_margin_pct']:.1f}%" + (f"（同比 {cm['gm_yoy_diff_pct']:+.1f}pct）" if cm["gm_yoy_diff_pct"] is not None else "") if cm["gross_margin_pct"] is not None else "本期无增量",
         fmt_delta(cm["gross_margin_pct"], pm.get("gross_margin_pct"), "pct"), st["gross_margin"]),
        ("非主业利润占比", f"{cm['noncore_share_pct']:.1f}%" if cm["noncore_share_pct"] is not None else "本期无增量",
         fmt_delta(cm["noncore_share_pct"], pm.get("noncore_share_pct"), "pct"), st["noncore_share"]),
        ("经营现金流", f"{cm['ocf_yi']:.2f} 亿" + (f"（净利含金量 {cm['ocf_ratio_pct']:.0f}%）" if cm["ocf_ratio_pct"] is not None else "") if cm["ocf_yi"] is not None else "本期无增量",
         fmt_delta(cm["ocf_ratio_pct"], pm.get("ocf_ratio_pct"), "pct"), st["ocf"]),
        ("资产负债率", f"{cm['debt_ratio_pct']:.1f}%" if cm["debt_ratio_pct"] is not None else "本期无增量",
         fmt_delta(cm["debt_ratio_pct"], pm.get("debt_ratio_pct"), "pct"), st["debt_ratio"]),
        ("估值 PE(TTM)", f"{cm['pe_ttm']:.1f}x（PB {cm['pb_mrq']:.2f}）" if cm["pe_ttm"] is not None else "本期无增量（历史回放无快照估值）",
         fmt_delta(cm["pe_ttm"], pm.get("pe_ttm"), "x"), st["valuation"]),
        ("温斯坦阶段", f"{cm['stock_stage'] or '—'} / 行业({cm['industry_name'] or '—'}): {cm['industry_stage'] or '—'}",
         f"{pm.get('stock_stage')} → {cm['stock_stage']}" if pm.get("stock_stage") and pm.get("stock_stage") != cm["stock_stage"] else ("→ 持平" if pm.get("stock_stage") else "—"), st["stage"]),
        ("近20日均成交额", f"{cm['amt20_yi']:.2f} 亿" if cm["amt20_yi"] is not None else "本期无增量",
         fmt_delta(cm["amt20_yi"], pm.get("amt20_yi"), "亿"), st["liquidity"]),
        ("公告与合规红线", cm.get("compliance_summary") or "本期无增量", "—", st.get("compliance", "n")),
    ]
    return [{"dim": d, "value": v, "delta": dl, "status": s} for d, v, dl, s in rows]


def load_track_file(tc: str) -> dict:
    p = TRACK_DIR / f"{tc}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"thscode": tc, "snapshots": []}


def save_snapshot(snap: dict) -> dict | None:
    TRACK_DIR.mkdir(parents=True, exist_ok=True)
    rec = load_track_file(snap["thscode"])
    snaps = [s for s in rec["snapshots"] if s["as_of"] != snap["as_of"]]
    prev = max([s for s in snaps if s["as_of"] < snap["as_of"]], key=lambda x: x["as_of"], default=None)
    snaps.append(snap)
    snaps.sort(key=lambda x: x["as_of"])
    rec["name"] = snap["name"]
    rec["snapshots"] = snaps
    (TRACK_DIR / f"{snap['thscode']}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return prev


def render_check_md(cur: dict, prev: dict | None, diffs: list[dict]) -> str:
    prev_tag = f"对比上期 {prev['as_of']}（{prev['report']}）" if prev else "首次建档（无上期对比）"
    out = [
        f"## {cur['name']}（{cur['thscode']}）持仓跨期体检",
        f"> 本期截至 {cur['as_of']}（收盘 {cur['close']}，财报 {cur['report']}，披露锚点 {cur['avail_date']}）；{prev_tag}。数据由同花顺金融数据 API 提供。",
        "",
        "| 维度 | 本期客观取值 | 较上期变化 | 状态 |",
        "| :--- | :--- | :--- | :---: |",
    ]
    for r in diffs:
        out.append(f"| {r['dim']} | {r['value']} | {r['delta']} | {STATUS_ICON[r['status']]} |")
    out.append("")
    if cur["red_alerts"]:
        out.append("**🔴 基本面警示**：")
        for a in cur["red_alerts"]:
            out.append(f"- {a}")
    else:
        rk = cur.get("risk_scan") or {}
        if (rk.get("notices") or {}).get("ok"):
            out.append("- 未触发基本面卖出红线（主业营业利润为正、经营现金流为正、单季未亏损；近 1 年公告未发现立案/司法冻结）。")
        else:
            out.append("- 未触发基本面卖出红线（主业营业利润为正、经营现金流为正、单季未亏损；立案/冻结需配合公告核查）。")
    return "\n".join(out)


def render_replay_md(tc: str, snaps: list[dict]) -> str:
    name = snaps[-1]["name"]
    out = [
        f"## {name}（{tc}）历史跨期跟踪回放（零前视）",
        "> 数据由同花顺金融数据 API 提供。每个时点仅使用当日之前已披露的财报与历史 K 线。",
        "",
        "| 时点 | 收盘 | 已披露财报 | 主业利润(同比) | 单季净利 | 毛利率(同比) | 经营现金流 | 负债率 | 日均成交 | 温斯坦阶段 | 红灯警示 |",
        "| :---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- | :--- |",
    ]
    for s in snaps:
        m = s["metrics"]
        st = s["statuses"]
        core_s = f"{m['core_op_yi']:.2f}亿({m['core_yoy_pct']:+.0f}%)" if (m["core_op_yi"] is not None and m["core_yoy_pct"] is not None) else (f"{m['core_op_yi']:.2f}亿" if m["core_op_yi"] is not None else "—")
        sq_s = f"{m['single_q_np_yi']:.2f}亿" if m["single_q_np_yi"] is not None else "—"
        gm_s = f"{m['gross_margin_pct']:.1f}%({m['gm_yoy_diff_pct']:+.1f})" if (m["gross_margin_pct"] is not None and m["gm_yoy_diff_pct"] is not None) else (f"{m['gross_margin_pct']:.1f}%" if m["gross_margin_pct"] is not None else "—")
        ocf_s = f"{m['ocf_yi']:.2f}亿" if m["ocf_yi"] is not None else "—"
        debt_s = f"{m['debt_ratio_pct']:.1f}%" if m["debt_ratio_pct"] is not None else "—"
        amt_s = f"{m['amt20_yi']:.2f}亿" if m["amt20_yi"] is not None else "—"
        alerts = "；".join(s["red_alerts"]) if s["red_alerts"] else "无"
        out.append(
            f"| {s['as_of']} | {s['close']:.2f} | {s['report']} | {STATUS_ICON[st['core_op']]} {core_s} | {STATUS_ICON[st['single_q_np']]} {sq_s} "
            f"| {STATUS_ICON[st['gross_margin']]} {gm_s} | {STATUS_ICON[st['ocf']]} {ocf_s} | {debt_s} | {amt_s} | {STATUS_ICON[st['stage']]} {m['stock_stage']} | {alerts} |"
        )
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="A 股持仓跨期体检跟踪器")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_chk = sub.add_parser("check", help="检查单只持仓并写入跟踪快照")
    p_chk.add_argument("code")
    p_chk.add_argument("--as-of", help="可选历史日期 YYYY-MM-DD")
    p_chk.add_argument("--dry-run", action="store_true", help="不落盘保存")
    p_chk.add_argument("--json", action="store_true")

    p_rep = sub.add_parser("replay", help="对单只股票按多个历史日期做零前视回放验证")
    p_rep.add_argument("code")
    p_rep.add_argument("--dates", required=True, help="逗号分隔的 YYYY-MM-DD 列表")
    p_rep.add_argument("--json", action="store_true")

    p_hist = sub.add_parser("history", help="查看已保存跟踪历史")
    p_hist.add_argument("code")

    sub.add_parser("list", help="列出全部已跟踪持仓")
    args = ap.parse_args()

    try:
        if args.cmd == "check":
            tc = ms.normalize_thscode(args.code)
            cur = build_snapshot(tc, as_of=args.as_of)
            if args.dry_run:
                rec = load_track_file(tc)
                prev = max([s for s in rec["snapshots"] if s["as_of"] < cur["as_of"]], key=lambda x: x["as_of"], default=None)
            else:
                prev = save_snapshot(cur)
            diffs = compare_two(cur, prev)
            payload = {"current": cur, "previous": prev, "diffs": diffs}
            print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else render_check_md(cur, prev, diffs))
            return 0

        if args.cmd == "replay":
            tc = ms.normalize_thscode(args.code)
            dates = [d.strip() for d in args.dates.split(",") if d.strip()]
            fin = fetch_financial_bundle(tc)
            # 一次拉齐整段 K 线减少 API 次数
            d0 = dt.date.fromisoformat(min(dates)) - dt.timedelta(days=120)
            d1 = dt.date.fromisoformat(max(dates))
            s_ms = str(int(dt.datetime(d0.year, d0.month, d0.day, tzinfo=dt.timezone.utc).timestamp() * 1000))
            e_ms = str(int(dt.datetime(d1.year, d1.month, d1.day, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp() * 1000))
            kl = ms.hf("market", "history", "--thscode", tc, "--start-ms", s_ms, "--end-ms", e_ms, "--adjust", "forward")["item"]
            snaps = [build_snapshot(tc, as_of=d, fin_bundle=fin, kline_cache=kl) for d in dates]
            print(json.dumps({"thscode": tc, "snapshots": snaps}, ensure_ascii=False, indent=2) if args.json else render_replay_md(tc, snaps))
            return 0

        if args.cmd == "history":
            tc = ms.normalize_thscode(args.code)
            rec = load_track_file(tc)
            if not rec["snapshots"]:
                print(f"{tc} 暂无历史跟踪记录。运行 `python3 track_position.py check {tc}` 建档。")
                return 0
            print(render_replay_md(tc, rec["snapshots"]))
            return 0

        if args.cmd == "list":
            if not TRACK_DIR.exists():
                print("暂无已跟踪标的。")
                return 0
            files = sorted(TRACK_DIR.glob("*.json"))
            if not files:
                print("暂无已跟踪标的。")
                return 0
            print("| 代码 | 名称 | 最新记录日 | 最新财报 | 收盘 | 温斯坦阶段 | 红灯警示数 |")
            print("| :--- | :--- | :---: | :---: | ---: | :--- | :---: |")
            for fp in files:
                rec = json.loads(fp.read_text(encoding="utf-8"))
                if not rec.get("snapshots"):
                    continue
                s = rec["snapshots"][-1]
                print(f"| `{s['thscode']}` | {s['name']} | {s['as_of']} | {s['report']} | {s['close']} | {s['metrics']['stock_stage']} | {len(s['red_alerts'])} |")
            return 0
    except Exception as e:
        print(f"运行失败：{e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
