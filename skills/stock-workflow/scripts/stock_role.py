#!/usr/bin/env python3
"""轨道二：单只股票在情绪博弈里的位置（仅观察，不给买卖结论）。

数据全部来自本地：snapshot_daily.py 的归档（涨停/炸板/跌停池、龙虎榜、热榜、监控名单）
和 market.duckdb 不复权日线（成交额对比）。不调用远程接口。

用法：
    python3 stock_role.py 002045
    python3 stock_role.py 002045 --date 2026-12-17 --json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics as stt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, HFError, hf, thscode  # noqa: E402

ARCHIVE = DATA_DIR / "archive"
LOOKBACK = 5
CN = dt.timezone(dt.timedelta(hours=8))


def archive_days() -> list[str]:
    return sorted(p.name for p in ARCHIVE.glob("20*/20*-*-*") if (p / "_manifest.json").exists())


def load(day: str, name: str):
    f = ARCHIVE / day[:4] / day / f"{name}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def find(rows, tc):
    return next((x for x in rows or [] if x.get("thscode") == tc), None)


def tags_of(reason: str | None) -> list[str]:
    return [t.strip() for t in (reason or "").replace("＋", "+").split("+") if t.strip()]


def day_status(day: str, tc: str) -> dict:
    up, brk, dn = (find(load(day, n), tc) for n in ("limit_up_pool", "limit_break_pool", "limit_down_pool"))
    hot = find((load(day, "hot_stock") or {}).get("item"), tc)
    lhb = find((load(day, "dragon_tiger") or {}).get("stock_items"), tc)
    if up:
        st = f"涨停（{up.get('continue_day_text') or '首板'}）"
    elif brk:
        st = f"炸板（开板 {brk.get('open_times')} 次）"
    elif dn:
        st = "跌停"
    else:
        st = "—"
    return {"date": day, "status": st, "up": up, "break": brk, "down": dn,
            "hot_rank": hot.get("rank") if hot else None, "lhb": lhb}


def theme_peers(day: str, tc: str, up: dict | None) -> list[dict]:
    """按当天涨停原因的标签归类同题材股票（只用当天信息，不用今天的概念成分去看过去）。"""
    if not up:
        return []
    pool = load(day, "limit_up_pool") or []
    out = []
    for tag in tags_of(up.get("limit_up_reason")):
        # 标签互相包含就算同一题材（如"机器人"与"人形机器人"、"算力"与"算力租赁"）
        rel = lambda t: tag in t or (len(t) >= 2 and t in tag)
        peers = [x for x in pool if any(rel(t) for t in tags_of(x.get("limit_up_reason")))]
        merged: dict[str, int] = {}
        for x in peers:
            for t in tags_of(x.get("limit_up_reason")):
                if rel(t):
                    merged[t] = merged.get(t, 0) + 1
        top = max((x.get("continue_day_cnt") or 1) for x in peers)
        me = up.get("continue_day_cnt") or 1
        out.append({"tag": tag, "count": len(peers), "max_board": top, "is_top": me >= top,
                    "merged_tags": sorted(merged.items(), key=lambda kv: -kv[1])[:5],
                    "peers": [f"{x['name']}({x.get('continue_day_cnt') or 1}板)" for x in
                              sorted(peers, key=lambda x: -(x.get("continue_day_cnt") or 1))[:6]]})
    return sorted(out, key=lambda x: -x["count"])


def amount_vs_avg(tc: str, day: str) -> dict | None:
    sql = (f"SELECT CAST(date AS VARCHAR) d, amount FROM v_daily WHERE thscode = '{tc}' AND date <= DATE '{day}' "
           f"ORDER BY date DESC LIMIT 21")
    try:
        rows = hf("db", "query", "--sql", sql)
    except HFError:
        return None
    if not rows or rows[0]["d"] != day or len(rows) < 21:
        return None
    today = float(rows[0]["amount"])
    avg = stt.mean(float(r["amount"]) for r in rows[1:])
    return {"amount": today, "avg20": avg, "ratio": today / avg if avg else None}


def ret5_percentile(tc: str, day: str) -> dict | None:
    """用本地 DuckDB 计算该股在 day 当日（均额 ≥ 1 亿全池中）近 5 日涨幅及分位。"""
    sql = (
        f"WITH w AS ("
        f"  SELECT r.thscode, r.date, r.amount, q.close AS qc, "
        f"         LAG(q.close, 5) OVER (PARTITION BY r.thscode ORDER BY r.date) AS qc5, "
        f"         AVG(r.amount) OVER (PARTITION BY r.thscode ORDER BY r.date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20 "
        f"  FROM v_daily r JOIN v_daily_qfq q USING (thscode, date) "
        f"  WHERE r.date BETWEEN DATE '{day}' - INTERVAL 45 DAY AND DATE '{day}'"
        f"), d AS ("
        f"  SELECT thscode, (qc / qc5 - 1) AS ret5, amt20, amount "
        f"  FROM w WHERE date = DATE '{day}' AND qc5 > 0 AND qc > 0 AND amt20 >= 1e8"
        f"), r AS ("
        f"  SELECT thscode, ret5, amt20, amount, "
        f"         PERCENT_RANK() OVER (ORDER BY ret5 ASC) * 100 AS ret5_pct, COUNT(*) OVER () AS pool_n "
        f"  FROM d"
        f") SELECT ret5, ret5_pct, amt20, amount, pool_n FROM r WHERE thscode = '{tc}'"
    )
    try:
        rows = hf("db", "query", "--sql", sql)
    except HFError:
        return None
    if not rows:
        return None
    row = rows[0]
    return {
        "ret5_pct_val": float(row["ret5"]) * 100.0,
        "ret5_rank_pct": float(row["ret5_pct"]),
        "pool_n": int(row["pool_n"]),
    }


def overheat_check(tc: str, day: str, up: dict | None, amt: dict | None) -> dict:
    """短线过热与防接盘红灯（全部基于 2017–2026 含退市股预登记回测证据）。"""
    alerts: list[str] = []
    r5 = ret5_percentile(tc, day)
    if up:
        cnt = up.get("continue_day_cnt") or 1
        if cnt >= 2:
            alerts.append(
                f"🔴 高位连板过热（当前 {cnt} 板）：2017–2026 含退市股回测显示 2/3 板次日开盘接力 T+2 卖出封存期扣成本平均 -1.58% / -1.70%（已否定，避免次日盲目接力）"
            )
        else:
            alerts.append(
                "🟠 首板次日高开风险提示：2017–2026 含退市股回测显示首板次日开盘买 T+2 卖封存期平均 -1.00%；若次日高开 >5% 追进，封存期扣 0.3% 超额 -1.19%（t=-3.24）"
            )
    if amt and amt.get("avg20") and amt["avg20"] >= 1e8 and amt.get("ratio") and amt["ratio"] >= 2.5:
        if r5 and r5["ret5_rank_pct"] >= 90.0:
            alerts.append(
                f"🔴 短期暴涨+爆量过热（近 5 日涨幅 {r5['ret5_pct_val']:+.1f}%，位于均额≥1亿全池第 {r5['ret5_rank_pct']:.0f} 分位 ≥90%，"
                f"当日成交额为 20 日均额 {amt['ratio']:.1f} 倍 ≥2.5 倍）：2017–2026 含退市股回测显示未来 5 日扣成本前即平均 -0.74% / -0.50%，"
                f"扣 0.3% 跑输同池 -1.00% / -1.20%（t=-4.74 / -4.57）"
            )
    return {"alerts": alerts, "ret5": r5}


def monitor(tc: str, day: str) -> list[str]:
    out = []
    f = ARCHIVE / "abnormal_monitor_history.json"
    if f.exists():
        for r in json.loads(f.read_text(encoding="utf-8")):
            if r.get("thscode") != tc:
                continue
            s = dt.datetime.fromtimestamp((r.get("start_date_ms") or 0) / 1000, CN).strftime("%Y-%m-%d")
            e = dt.datetime.fromtimestamp((r.get("end_date_ms") or 0) / 1000, CN).strftime("%Y-%m-%d")
            if s <= day <= e:
                out.append(f"{r.get('monitor_label')}（{s} ~ {e}）")
    return out


def run(code: str, day: str | None) -> dict:
    tc = thscode(code)
    days = archive_days()
    if not days:
        raise SystemExit("没有归档数据：先运行 snapshot_daily.py")
    day = day or days[-1]
    if day not in days:
        raise SystemExit(f"{day} 没有归档")
    i = days.index(day)
    hist = [day_status(d, tc) for d in days[max(0, i - LOOKBACK + 1):i + 1]]
    cur = hist[-1]
    name = next((h[k].get("name") for h in reversed(hist) for k in ("up", "break", "down", "lhb") if h[k]), None)
    if not name:
        try:
            name = hf("valuation", "snapshot", "--thscodes", tc)["item"][0].get("name")
        except (HFError, IndexError, KeyError):
            name = None
    amt = amount_vs_avg(tc, day)
    return {"code": tc, "name": name, "date": day, "today": {k: v for k, v in cur.items() if k != "date"},
            "history": [{"date": h["date"], "status": h["status"], "hot_rank": h["hot_rank"], "on_lhb": bool(h["lhb"])} for h in hist],
            "themes": theme_peers(day, tc, cur["up"]), "amount": amt, "overheat": overheat_check(tc, day, cur["up"], amt),
            "monitor": monitor(tc, day)}


def _open(u: dict) -> str:
    n = u.get("open_times")
    return "未开板" if not n else f"开板 {n} 次"


def to_md(d: dict) -> str:
    t = d["today"]
    lines = [f"## {d['name'] or d['code']}（{d['code']}）在情绪博弈中的位置（{d['date']}，仅复盘观察）",
             "> 数据来自本地归档与日线库，由同花顺金融数据 API 提供。", ""]
    lines.append(f"**当日状态**：{t['status']}")
    if t["up"]:
        u = t["up"]
        lines.append(f"- 首次涨停 {u.get('limit_up_time')}，{_open(u)}；收盘封单 {(u.get('seal_money') or 0) / 1e8:.2f} 亿，"
                     f"最大封单 {(u.get('max_seal_money') or 0) / 1e8:.2f} 亿；涨停原因：{u.get('limit_up_reason') or '—'}")
    if t["break"]:
        b = t["break"]
        lines.append(f"- 首次封板 {b.get('first_seal_time')}，最后封板 {b.get('last_seal_time')}，收盘涨幅 {b.get('price_change_ratio_pct'):.1f}%")
    if d["themes"]:
        lines += ["", "**同题材涨停（按当天涨停原因的标签归类，标签互相包含算同一题材）**"]
        for th in d["themes"][:4]:
            mt = "、".join(f"{t}×{n}" for t, n in th["merged_tags"]) if len(th["merged_tags"]) > 1 else ""
            lines.append(f"- {th['tag']}：{th['count']} 只" + (f"（合并了相关标签：{mt}）" if mt else "")
                         + f"，最高 {th['max_board']} 板；本股{'是' if th['is_top'] else '不是'}最高板。{'、'.join(th['peers'])}")
    if t["lhb"]:
        l = t["lhb"]
        lines += ["", f"**龙虎榜**：净买入 {l.get('net_value', 0) / 1e8:+.2f} 亿（买 {l.get('buy_value', 0) / 1e8:.2f} 亿 / 卖 {l.get('sell_value', 0) / 1e8:.2f} 亿），"
                      f"其中游资净额 {(l.get('hot_money_net_value') or 0) / 1e8:+.2f} 亿；上榜统计周期 {l.get('range_days')} 天。"]
    a = d["amount"]
    if a:
        lines.append(f"\n**成交额**：{a['amount'] / 1e8:.2f} 亿，是近 20 日均值的 {a['ratio']:.1f} 倍。")
    oh = d.get("overheat") or {}
    if oh.get("alerts"):
        lines += ["", "**过热与防接盘红灯（基于 2017–2026 含退市股回测）**"]
        for al in oh["alerts"]:
            lines.append(f"- {al}")
    elif oh.get("ret5"):
        r5 = oh["ret5"]
        lines.append(f"**过热核查**：未触发过热红灯（近 5 日涨幅 {r5['ret5_pct_val']:+.1f}%，位于当日均额≥1亿全池第 {r5['ret5_rank_pct']:.0f} 分位）。")
    lines += ["", "**近 5 个交易日**", "| 日期 | 状态 | 热榜排名 | 龙虎榜 |", "| :-- | :-- | --: | :-: |"]
    for h in d["history"]:
        lines.append(f"| {h['date']} | {h['status']} | {h['hot_rank'] or '—'} | {'上榜' if h['on_lhb'] else '—'} |")
    if d["monitor"]:
        lines.append("\n**交易所监控**：" + "；".join(d["monitor"]))
    lines += ["", "> 只描述结构，不判断次日走势；连板晋级、炸板回封等规律尚无回测依据。"]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="单票情绪博弈位置（仅观察）")
    ap.add_argument("code")
    ap.add_argument("--date")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    d = run(a.code, a.date)
    print(json.dumps(d, ensure_ascii=False, indent=2) if a.json else to_md(d))
    return 0


if __name__ == "__main__":
    sys.exit(main())
