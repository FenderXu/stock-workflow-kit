#!/usr/bin/env python3
"""轨道二：市场情绪温度（仅观察，不给买卖结论）。

两路数据：
- 官方口径（最近一年）：本地归档的同花顺涨停统计、涨停/跌停/炸板池（snapshot_daily.py 存的）。
- 推算口径（10 年）：用本地 market.duckdb 的**不复权** v_daily 推算涨停、跌停、连板、晋级、赚钱效应。
  交易所的前收盘 = 前复权昨收 × 不复权今收 / 前复权今收（除权日也对得上）；
  沪深主板 ST 在 2026-07-06 前是 5% 涨跌幅，按 10% 推算天然不计入；此后 ST 改为 10%，
  用归档池里当天的 ST 名单扣除，保持"非 ST 口径"前后一致。
  推算口径与官方的差距见 --reconcile（涨停家数中位差 +1/天；触板、炸板偏多，日线判断不了"是否封过板"）。

用法：
    python3 sentiment.py                     # 最近一个归档交易日的情绪温度（含与前 5 日对比、10 年分位）
    python3 sentiment.py --date 2026-11-27
    python3 sentiment.py --reconcile         # 推算口径 vs 官方口径逐日对表，写报告
    python3 sentiment.py --series --start 2019-01-01 --json   # 导出推算序列（回测用）
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import statistics as stt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, ST_RULE_CHANGE, hf, write_json_atomic  # noqa: E402

ARCHIVE = DATA_DIR / "archive"
CACHE = DATA_DIR / "sentiment" / "derived.json"
TRUE = (True, "true", "True", 1, "1")

BASE_SQL = """
WITH life AS (
  SELECT thscode, date, ROW_NUMBER() OVER (PARTITION BY thscode ORDER BY date) AS life_rn,
         MIN(date) OVER (PARTITION BY thscode) AS first_d
  FROM v_daily
), a AS (
  SELECT r.thscode, r.date, r.open, r.high, r.close, r.amount, q.close AS qc,
         LAG(q.close) OVER w AS qc_prev, LAG(r.close) OVER w AS close_prev, l.life_rn, l.first_d
  FROM v_daily r JOIN v_daily_qfq q USING (thscode, date) JOIN life l USING (thscode, date)
  WHERE r.date >= DATE '{start}' - INTERVAL 60 DAY AND r.date <= DATE '{end}'
  WINDOW w AS (PARTITION BY r.thscode ORDER BY r.date)
), b AS (
  SELECT *, CASE WHEN ABS(qc_prev * close / qc - close_prev) < 0.006 THEN close_prev
                 ELSE qc_prev * close / qc END AS pc
  FROM a WHERE qc_prev IS NOT NULL AND qc > 0
    AND NOT (first_d > DATE '2016-12-16' AND life_rn <= 5)          -- 新股上市前 5 个交易日不设涨跌幅
), c AS (
  SELECT *, CASE WHEN thscode LIKE '%.BJ' THEN 0.30
                 WHEN thscode LIKE '688%' OR thscode LIKE '689%' THEN 0.20
                 WHEN thscode LIKE '30%' AND date >= DATE '2020-08-24' THEN 0.20 ELSE 0.10 END AS lp
  FROM b
), d AS (
  SELECT *, ROUND(pc * (1 + lp) + 1e-9, 2) AS up_p, ROUND(pc * (1 - lp) + 1e-9, 2) AS dn_p FROM c
), e AS (
  SELECT *, close >= up_p - 0.0001 AS is_lu, high >= up_p - 0.0001 AS touched,
         close <= dn_p + 0.0001 AS is_ld, close / pc - 1 AS ret FROM d
), f AS (
  SELECT *, SUM(CASE WHEN is_lu THEN 0 ELSE 1 END) OVER (PARTITION BY thscode ORDER BY date ROWS UNBOUNDED PRECEDING) AS g FROM e
), h AS (
  SELECT *, CASE WHEN is_lu THEN SUM(CASE WHEN is_lu THEN 1 ELSE 0 END)
                 OVER (PARTITION BY thscode, g ORDER BY date ROWS UNBOUNDED PRECEDING) ELSE 0 END AS streak FROM f
), i AS (
  SELECT *, LAG(streak) OVER (PARTITION BY thscode ORDER BY date) AS prev_streak FROM h
)
"""
AGG_SQL = BASE_SQL + """
SELECT CAST(date AS VARCHAR) AS d,
  SUM(is_lu::INT) AS limit_up, SUM(touched::INT) AS touched, SUM(is_ld::INT) AS limit_down, MAX(streak) AS max_board,
  SUM((streak = 2)::INT) AS board2,
  SUM((prev_streak = 1)::INT) AS p1, SUM((prev_streak = 1 AND streak >= 2)::INT) AS p12,
  SUM((prev_streak = 2)::INT) AS p2, SUM((prev_streak = 2 AND streak >= 3)::INT) AS p23,
  AVG(CASE WHEN prev_streak >= 1 THEN ret END) AS yday_lu_ret,
  SUM((prev_streak >= 1 AND ret <= -0.05)::INT) AS yday_lu_big_loss
FROM i WHERE date >= DATE '{start}' GROUP BY date ORDER BY date
"""
ROWS_SQL = BASE_SQL + """
SELECT CAST(date AS VARCHAR) AS d, thscode, is_lu, touched, is_ld, streak, prev_streak, ret
FROM i WHERE date >= DATE '{start}' AND (touched OR is_ld OR prev_streak >= 1)
"""
TOTALS_SQL = """
SELECT CAST(date AS VARCHAR) AS d, COUNT(*) AS n, SUM(amount) AS amt FROM v_daily
WHERE date BETWEEN DATE '{start}' AND DATE '{end}' GROUP BY date ORDER BY date
"""


# ---------------- 归档（官方口径） ----------------
def archive_days() -> list[str]:
    return sorted(p.name for p in ARCHIVE.glob("20*/20*-*-*") if (p / "_manifest.json").exists())


def load_arch(day: str, name: str):
    f = ARCHIVE / day[:4] / day / f"{name}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def st_codes(day: str) -> set[str] | None:
    pools = [load_arch(day, n) for n in ("limit_up_pool", "limit_break_pool", "limit_down_pool")]
    if all(p is None for p in pools):
        return None
    out = set()
    for p in pools:
        for x in p or []:
            if x.get("is_st") or "ST" in str(x.get("name", "")).upper():
                out.add(x["thscode"])
    return out


def official(day: str) -> dict | None:
    s = load_arch(day, "limit_up_statistics")
    if not s:
        return None
    pool = load_arch(day, "limit_up_pool") or []
    dn = load_arch(day, "limit_down_pool") or []
    pb = {x["board_level"]: x for x in s.get("page_boards") or []}
    boards = [x["board_num"] for x in s.get("exact_boards") or []]
    return {
        "date": day,
        "limit_up": s.get("limit_up_stock_count"),
        "limit_up_incl_st": len(pool),
        "touched": s.get("touched_limit_up_stock_count"),
        "broken": s.get("open_stock_count"),
        "seal_rate": s.get("seal_rate"),
        "limit_down": sum(1 for x in dn if "ST" not in x.get("name", "").upper()),
        "limit_down_incl_st": len(dn),
        "max_board": max(boards) if boards else (1 if s.get("limit_up_stock_count") else 0),
        "board2": (pb.get("two") or {}).get("stock_count"),
        "promo_1to2": (pb.get("two") or {}).get("promotion_rate"),
        "promo_2to3": (pb.get("three") or {}).get("promotion_rate"),
    }


# ---------------- 推算口径（10 年） ----------------
def _num(x):
    return None if x in (None, "") else float(x)


def derive(start: str, end: str) -> dict[str, dict]:
    tot = {r["d"]: r for r in hf("db", "query", "--sql", TOTALS_SQL.format(start=start, end=end), timeout=300)}
    out: dict[str, dict] = {}
    # 规则变更前：SQL 里直接聚合（ST 为 5%，按 10% 推算天然不计入）
    pre_end = min(end, (dt.date.fromisoformat(ST_RULE_CHANGE) - dt.timedelta(days=1)).isoformat())
    if start <= pre_end:
        for r in hf("db", "query", "--sql", AGG_SQL.format(start=start, end=pre_end), timeout=900):
            p1, p2 = _num(r["p1"]) or 0, _num(r["p2"]) or 0
            out[r["d"]] = {
                "limit_up": int(r["limit_up"]), "touched": int(r["touched"]), "limit_down": int(r["limit_down"]),
                "max_board": int(r["max_board"] or 0), "board2": int(r["board2"]),
                "promo_1to2": (_num(r["p12"]) / p1) if p1 else None, "promo_2to3": (_num(r["p23"]) / p2) if p2 else None,
                "yday_lu_ret": _num(r["yday_lu_ret"]), "yday_lu_big_loss": int(r["yday_lu_big_loss"] or 0), "note": ""}
    # 规则变更后：取逐股明细，扣除当日 ST
    if end >= ST_RULE_CHANGE:
        post_start = max(start, ST_RULE_CHANGE)
        by: dict[str, list] = {}
        for r in hf("db", "query", "--sql", ROWS_SQL.format(start=post_start, end=end), timeout=600):
            by.setdefault(r["d"], []).append(r)
        for d in sorted(x for x in tot if x >= post_start):
            rs, note = by.get(d, []), ""
            sc = st_codes(d)
            if sc is None:
                note = "含ST（该日无归档，无法扣除）"
            else:
                rs = [r for r in rs if r["thscode"] not in sc]
            lu = [r for r in rs if r["is_lu"] in TRUE]
            streaks = [int(r["streak"]) for r in lu]
            prev = [r for r in rs if r["prev_streak"] not in (None, "") and int(r["prev_streak"]) >= 1]
            p1 = [r for r in prev if int(r["prev_streak"]) == 1]
            p2 = [r for r in prev if int(r["prev_streak"]) == 2]
            rets = [float(r["ret"]) for r in prev]
            out[d] = {
                "limit_up": len(lu), "touched": sum(1 for r in rs if r["touched"] in TRUE),
                "limit_down": sum(1 for r in rs if r["is_ld"] in TRUE),
                "max_board": max(streaks) if streaks else 0, "board2": sum(1 for x in streaks if x == 2),
                "promo_1to2": (sum(1 for r in p1 if int(r["streak"]) >= 2) / len(p1)) if p1 else None,
                "promo_2to3": (sum(1 for r in p2 if int(r["streak"]) >= 3) / len(p2)) if p2 else None,
                "yday_lu_ret": stt.mean(rets) if rets else None,
                "yday_lu_big_loss": sum(1 for x in rets if x <= -0.05), "note": note}
    for d, v in out.items():
        v["broken"] = v["touched"] - v["limit_up"]
        v["n"] = int(tot[d]["n"]) if d in tot else None
        v["amount"] = float(tot[d]["amt"] or 0) if d in tot else None
    return out


def load_series(refresh: bool = False) -> dict[str, dict]:
    """10 年推算序列，缓存在本地；只补算缺的尾部。"""
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() and not refresh else {}
    maxd = hf("db", "query", "--sql", "SELECT CAST(MAX(date) AS VARCHAR) AS m FROM v_daily")[0]["m"]
    last = max(cache) if cache else None
    if last != maxd:
        # 尾部 10 天重算（ST 扣除依赖归档，归档可能后到）
        start = "2017-01-01" if not cache else sorted(cache)[-10]
        cache.update(derive(start, maxd))
        write_json_atomic(CACHE, cache)
    return cache


def pctile(series: dict[str, dict], key: str, day: str, value) -> float | None:
    """value 在 day 之前全部历史里的分位（不看未来）。"""
    hist = sorted(v[key] for d, v in series.items() if d < day and v.get(key) is not None)
    if value is None or len(hist) < 250:
        return None
    return bisect.bisect_right(hist, value) / len(hist) * 100


# ---------------- 输出 ----------------
def fmt(x, pct=False, nd=0):
    if x is None:
        return "—"
    return f"{x * 100:.{nd}f}%" if pct else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def report(day: str | None) -> tuple[str, dict]:
    days = archive_days()
    if not days:
        raise SystemExit("没有归档数据：先运行 snapshot_daily.py")
    day = day or days[-1]
    off = official(day)
    series = load_series()
    der = series.get(day)
    i = days.index(day) if day in days else len(days)
    prev5 = [official(d) for d in days[max(0, i - 5):i]]
    prev5 = [x for x in prev5 if x]

    def avg5(k):
        v = [x[k] for x in prev5 if x.get(k) is not None]
        return stt.mean(v) if v else None

    lines = [f"## 市场情绪温度（{day}，仅复盘观察）",
             "> 官方口径来自同花顺涨停统计与涨跌停池归档；推算口径来自本地日线（10 年，非 ST）。数据由同花顺金融数据 API 提供。", ""]
    if off:
        lines += ["| 指标 | 当日（官方） | 前 5 日均值 | 10 年分位（推算口径） |", "| :-- | --: | --: | --: |"]
        rows = [("涨停家数（非 ST）", "limit_up", False, 0), ("触板家数", "touched", False, 0),
                ("炸板家数", "broken", False, 0), ("封板率", "seal_rate", True, 0),
                ("跌停家数（非 ST）", "limit_down", False, 0), ("最高连板", "max_board", False, 0),
                ("二板家数", "board2", False, 0), ("1 进 2 晋级率", "promo_1to2", True, 0),
                ("2 进 3 晋级率", "promo_2to3", True, 0)]
        for name, k, is_pct, nd in rows:
            a5 = avg5(k)
            p = pctile(series, k, day, off.get(k)) if k in ("limit_up", "limit_down", "max_board", "board2", "promo_1to2") else None
            lines.append(f"| {name} | {fmt(off.get(k), is_pct)} | {fmt(a5, is_pct, 1 if not is_pct else 0)} | {fmt(p, nd=0) + '%' if p is not None else '—'} |")
        lines.append(f"\n含 ST：涨停 {off['limit_up_incl_st']} 家，跌停 {off['limit_down_incl_st']} 家。")
    else:
        lines.append("该日没有官方归档。")
    lines.append("")
    if der:
        p_ret = pctile(series, "yday_lu_ret", day, der["yday_lu_ret"])
        lines += [f"**赚钱效应（推算口径）**：昨日涨停股今日平均涨跌 {fmt(der['yday_lu_ret'], True, 2)}"
                  + (f"（10 年第 {p_ret:.0f} 分位）" if p_ret is not None else "")
                  + f"；其中跌超 5% 的 {der['yday_lu_big_loss']} 家。全市场成交额 {der['amount'] / 1e8:,.0f} 亿元。"
                  + (f"（{der['note']}）" if der["note"] else "")]
    else:
        maxd = max(series) if series else "—"
        lines.append(f"**赚钱效应**：本地日线库目前只到 {maxd}，该日暂无推算数据。")
    lines += ["", "> 分位只描述\"在历史上处于什么位置\"，不是买卖信号；情绪周期的阶段划分（冰点/高潮等）尚无回测依据，不作判断。"]
    return "\n".join(lines), {"date": day, "official": off, "derived": der, "prev5_official": prev5}


def reconcile() -> str:
    series = load_series()
    res = {"pre": {}, "post": {}}
    for d in archive_days():
        off, der = official(d), series.get(d)
        if not off or not der or der.get("note"):
            continue
        k = "post" if d >= ST_RULE_CHANGE else "pre"
        for m in ("limit_up", "touched", "broken", "limit_down", "max_board", "board2"):
            if off.get(m) is not None:
                res[k].setdefault(m, []).append(der[m] - off[m])
    out = ["# 推算口径 vs 官方口径逐日对表", "",
           f"生成时间 {dt.datetime.now():%Y-%m-%d %H:%M}；差值 = 推算 − 官方。", ""]
    for k, title in (("pre", f"{ST_RULE_CHANGE} 之前"), ("post", f"{ST_RULE_CHANGE} 之后（已扣除当日 ST）")):
        out += [f"## {title}", "", "| 指标 | 天数 | 完全一致 | 差值在 ±2 以内 | 平均差 | 中位差 | 最大差 |", "| :-- | --: | --: | --: | --: | --: | --: |"]
        for m, v in res[k].items():
            out.append(f"| {m} | {len(v)} | {sum(x == 0 for x in v) / len(v) * 100:.0f}% | {sum(abs(x) <= 2 for x in v) / len(v) * 100:.0f}% "
                       f"| {stt.mean(v):+.2f} | {stt.median(v):+.1f} | {max(v, key=abs):+d} |")
        out.append("")
    out += ["## 已知差异来源", "",
            "- 触板、炸板：日线只能看到\"最高价碰到涨停价\"，看不到是否真正封过板，推算口径系统性偏多，只宜看趋势、不宜看绝对数。",
            "- 涨停家数：推算比官方多约 1 家/天，个别是 ST 或官方未收录的创业板涨停，原因未能逐一确认。",
            "- 跌停家数：官方跌停池含 ST，这里比较的是剔除 ST 后的数字。",
            "- 历史 ST：2026-07-06 前主板 ST 为 5% 涨跌幅，推算按 10% 判断，天然不计入；创业板/科创板 ST 为 20%，会被计入（无历史 ST 标记可剔除）。",
            "- 新股：上市前 5 个交易日不设涨跌幅，已剔除；2023 年前主板新股上市首日 44% 涨幅限制未单独处理（已在前 5 日内剔除）。",
            "- 本地库不含已退市股票。"]
    txt = "\n".join(out)
    f = DATA_DIR / "sentiment" / "reconcile.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(txt, encoding="utf-8")
    return txt + f"\n\n（已写入 {f}）"


def main() -> int:
    ap = argparse.ArgumentParser(description="市场情绪温度（仅观察）")
    ap.add_argument("--date")
    ap.add_argument("--reconcile", action="store_true")
    ap.add_argument("--series", action="store_true", help="导出推算序列")
    ap.add_argument("--start", default="2017-01-01")
    ap.add_argument("--end", default="9999-12-31")
    ap.add_argument("--refresh", action="store_true", help="重算全部推算序列")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.refresh:
        load_series(refresh=True)
    if a.reconcile:
        print(reconcile())
        return 0
    if a.series:
        s = {d: v for d, v in load_series().items() if a.start <= d <= a.end}
        print(json.dumps(s, ensure_ascii=False) if a.json else f"{len(s)} 天：{min(s)} ~ {max(s)}")
        return 0
    md, data = report(a.date)
    print(json.dumps(data, ensure_ascii=False, indent=2) if a.json else md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
