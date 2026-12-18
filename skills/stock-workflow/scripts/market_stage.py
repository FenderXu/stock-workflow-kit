#!/usr/bin/env python3
"""A 股温斯坦四阶段扫描器（大盘指数 + 同花顺 90 个二级行业 + 任意个股）。

基于 Stan Weinstein 经典四阶段理论（筑底 S1 / 上升 S2 / 滞涨 S3 / 下跌 S4）独立实现，
纯 Python 3 标准库 + hithink-finance CLI，无需额外第三方依赖。

用法：
    python3 market_stage.py                       # 大盘 4 指数 + 全A宽度 + 90 行业阶段
    python3 market_stage.py --stock 600519        # 单票 + 所属行业 + 沪深300 阶段
    python3 market_stage.py --as-of 2026-06-01    # 指定历史交易日回放（零前视）
    python3 market_stage.py --json                # 机器可读 JSON

注意：阶段判定仅用于客观描述趋势与周期位置，不单独作为买卖建议。
数据由同花顺金融数据 API 提供。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# ---- 经典温斯坦四阶段日线参数（公开周期趋势口径）----
YEAR_MA = 250               # 年线（约 50 周）
SLOPE_STEP = 25             # 约 5 周斜率回看
SLOPE_UP_PCT = 0.30         # 年线 5 周斜率明确上行阈值 (%)
SLOPE_FLAT_PCT = -0.30      # 年线走平下限 (%)
NEAR_HIGH_PCT = -8.0        # 距 52 周高点接近阈值 (%)
NEAR_YEAR_PCT = -7.0        # 筑底末期贴近年线阈值 (%)

BROAD_INDICES = [
    ("000001.SH", "上证指数"),
    ("000300.SH", "沪深300"),
    ("000905.SH", "中证500"),
    ("399006.SZ", "创业板指"),
]
BENCH_CODE = "000300.SH"

STAGE_LABELS = {
    1: "Stage 1 筑底",
    2: "Stage 2 上升",
    3: "Stage 3 滞涨",
    4: "Stage 4 下跌",
}

DATA_DIR = Path.home() / ".agents" / "stock-workflow-data"
IND_CACHE_FILE = DATA_DIR / "ths_industry_cache.json"
IND_CACHE_TTL_DAYS = 14


def normalize_thscode(code: str) -> str:
    code = code.strip().upper()
    if "." in code:
        return code
    if code.startswith("92"):
        return f"{code}.BJ"
    if code.startswith("900"):
        raise ValueError("B 股不适用")
    if code[0] in "695":
        return f"{code}.SH"
    if code[0] in "031":
        return f"{code}.SZ"
    if code[0] in "48":
        return f"{code}.BJ"
    raise ValueError(f"无法识别的代码：{code}")


def hf(*args: str, timeout: int = 90) -> Any:
    """调用 hithink-finance CLI，偶发 429 或 worker 断连自动重试。"""
    import os
    env = os.environ.copy()
    last_err = ""
    for attempt in range(3):
        if attempt >= 1:
            env["HITHINK_FINANCE_NO_WORKER"] = "1"
        p = subprocess.run(
            ["hithink-finance", *args, "--format", "json"],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
        txt = p.stdout.strip()
        try:
            d = json.loads(txt) if txt.startswith("{") else {"ok": False, "error": {"message": (p.stderr or txt)[:200]}}
        except json.JSONDecodeError:
            d = {"ok": False, "error": {"message": (p.stderr or txt)[:200]}}
        if d.get("ok"):
            return d["data"]
        last_err = str(d.get("error", {}).get("message", "unknown"))
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"hithink-finance {' '.join(args[:3])} 失败：{last_err}")


def classify_weinstein_point(
    close: float,
    ma30: float,
    ma60: float,
    ma120: float,
    ma250: float,
    ma250_prev: float,
    hi250: float,
    c20: float,
    c60: float,
    bench_chg60: float = 0.0,
) -> dict[str, Any]:
    """根据当日收盘与多周期均线状态，判定温斯坦四阶段（纯函数，可逐日回放）。"""
    slope_5w = (ma250 / ma250_prev - 1.0) * 100.0 if ma250_prev > 0 else 0.0
    dev30 = (close / ma30 - 1.0) * 100.0 if ma30 > 0 else 0.0
    dev60 = (close / ma60 - 1.0) * 100.0 if ma60 > 0 else 0.0
    dev250 = (close / ma250 - 1.0) * 100.0 if ma250 > 0 else 0.0
    chg20 = (close / c20 - 1.0) * 100.0 if c20 > 0 else 0.0
    chg60 = (close / c60 - 1.0) * 100.0 if c60 > 0 else 0.0
    rs60 = chg60 - bench_chg60
    dist52 = (close / hi250 - 1.0) * 100.0 if hi250 > 0 else 0.0
    bull_align = (ma30 > ma60 > ma120 > ma250)

    if close > ma250:
        if slope_5w > SLOPE_UP_PCT:
            if bull_align and rs60 > 0:
                stage, sub = 2, "S2-强多头"
            elif close >= ma30 and close >= ma60:
                stage, sub = 2, "S2-趋势延续"
            else:
                stage, sub = 2, "S2-上升回调"
        elif slope_5w >= SLOPE_FLAT_PCT:
            if dist52 >= NEAR_HIGH_PCT and dev30 > 0 and dev60 > 0:
                stage, sub = 2, "S2-底部突破"
            elif dev30 < 0 and dev60 < 0:
                stage, sub = 3, "S3-高位滞涨"
            else:
                stage, sub = 1, "S1-临界蓄势"
        else:
            if dev30 > 0 and dev60 > 0 and chg20 > 0:
                stage, sub = 2, "S2-尝试转强"
            else:
                stage, sub = 3, "S3-反弹受压"
    else:
        if close > ma120:
            if dev250 > NEAR_YEAR_PCT and chg20 > 0:
                stage, sub = 1, "S1-筑底末期"
            else:
                stage, sub = 1, "S1-底部盘整"
        else:
            stage, sub = 4, "S4-空头下跌"

    return {
        "stage": stage,
        "stage_label": STAGE_LABELS[stage],
        "sub_stage": sub,
        "close": round(close, 3),
        "ma30": round(ma30, 3),
        "ma60": round(ma60, 3),
        "ma120": round(ma120, 3),
        "ma250": round(ma250, 3),
        "ma250_slope_5w_pct": round(slope_5w, 2),
        "dev_ma250_pct": round(dev250, 2),
        "chg20_pct": round(chg20, 2),
        "chg60_pct": round(chg60, 2),
        "rs60_pct": round(rs60, 2),
        "dist_52w_high_pct": round(dist52, 2),
    }


def classify_series(bars: list[dict[str, Any]], as_of: str | None = None, bench_chg60: float = 0.0) -> dict[str, Any] | None:
    """从按时间升序排列的 K 线列表计算截至 as_of（或最新交易日）的温斯坦阶段。"""
    parsed = []
    for r in bars:
        d_str = dt.datetime.fromtimestamp(r["date_ms"] / 1000, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
        if as_of and d_str > as_of:
            continue
        c = r.get("close_price")
        if c is not None and c > 0:
            parsed.append((d_str, float(c)))
    parsed.sort(key=lambda x: x[0])
    n = len(parsed)
    if n < YEAR_MA + SLOPE_STEP:
        # 次新股不足 275 个交易日：返回简版 MA60 趋势备注，不伪造年线阶段
        if n < 60:
            return None
        closes = [x[1] for x in parsed]
        ma20 = sum(closes[-20:]) / 20.0
        ma60 = sum(closes[-60:]) / 60.0
        c = closes[-1]
        sub = "次新-多头(不足年线)" if c > ma60 else "次新-空头(不足年线)"
        return {
            "date": parsed[-1][0],
            "stage": 2 if c > ma60 else 4,
            "stage_label": "次新(不足275日)",
            "sub_stage": sub,
            "close": round(c, 3),
            "ma30": round(sum(closes[-30:]) / 30.0, 3),
            "ma60": round(ma60, 3),
            "ma120": round(sum(closes[-120:]) / 120.0, 3) if n >= 120 else None,
            "ma250": None,
            "ma250_slope_5w_pct": None,
            "dev_ma250_pct": None,
            "chg20_pct": round((c / closes[-21] - 1.0) * 100.0, 2),
            "chg60_pct": round((c / closes[-60] - 1.0) * 100.0, 2),
            "rs60_pct": round((c / closes[-60] - 1.0) * 100.0 - bench_chg60, 2),
            "dist_52w_high_pct": round((c / max(closes) - 1.0) * 100.0, 2),
            "bars_count": n,
        }

    closes = [x[1] for x in parsed]
    i = n - 1
    ma30 = sum(closes[i - 29: i + 1]) / 30.0
    ma60 = sum(closes[i - 59: i + 1]) / 60.0
    ma120 = sum(closes[i - 119: i + 1]) / 120.0
    ma250 = sum(closes[i - 249: i + 1]) / 250.0
    ma250_prev = sum(closes[i - SLOPE_STEP - 249: i - SLOPE_STEP + 1]) / 250.0
    hi250 = max(closes[i - 249: i + 1])
    res = classify_weinstein_point(
        close=closes[i], ma30=ma30, ma60=ma60, ma120=ma120,
        ma250=ma250, ma250_prev=ma250_prev, hi250=hi250,
        c20=closes[i - 20], c60=closes[i - 60], bench_chg60=bench_chg60,
    )
    res["date"] = parsed[-1][0]
    res["bars_count"] = n
    return res


def ensure_industry_cache(force_refresh: bool = False) -> dict[str, Any]:
    """维护同花顺 90 个二级行业目录及成分股映射（JSON 本地缓存，纯标准库）。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not force_refresh and IND_CACHE_FILE.exists():
        age_days = (time.time() - IND_CACHE_FILE.stat().st_mtime) / 86400.0
        if age_days <= IND_CACHE_TTL_DAYS:
            return json.loads(IND_CACHE_FILE.read_text(encoding="utf-8"))

    cat = hf("index", "catalog", "--tag", "industry")["item"]
    l2 = [{"thscode": x["thscode"], "name": x["name"]} for x in cat if x["thscode"].startswith("881")]
    stock_to_ind: dict[str, dict[str, str]] = {}
    for ind in l2:
        try:
            items = hf("index", "constituents", "--thscode", ind["thscode"])["item"]
            for m in items:
                stock_to_ind[m["thscode"]] = {
                    "ind_code": ind["thscode"],
                    "ind_name": ind["name"],
                    "stock_name": m.get("name") or m["thscode"],
                }
        except Exception:
            continue
    payload = {
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "industries": l2,
        "stock_to_ind": stock_to_ind,
    }
    IND_CACHE_FILE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def fetch_index_histories(codes: list[str], as_of: str | None = None) -> dict[str, list[dict]]:
    """批量拉取指数近 2 年日线（满足 275 交易日年线+斜率需求），每批最多 10 个代码。"""
    end_dt = dt.date.fromisoformat(as_of) if as_of else dt.date.today()
    start_dt = end_dt - dt.timedelta(days=520)
    start_ms = str(int(dt.datetime(start_dt.year, start_dt.month, start_dt.day, tzinfo=dt.timezone.utc).timestamp() * 1000))
    end_ms = str(int(dt.datetime(end_dt.year, end_dt.month, end_dt.day, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp() * 1000))
    out: dict[str, list[dict]] = {}
    for i in range(0, len(codes), 10):
        batch = codes[i: i + 10]
        d = hf("index", "history-batch", "--thscodes", ",".join(batch), "--start-ms", start_ms, "--end-ms", end_ms)
        for g in d.get("item", []):
            out[g["thscode"]] = g.get("item", [])
    return out


def compute_duckdb_breadth(as_of: str | None = None) -> dict[str, Any] | None:
    """利用本地 market.duckdb（v_daily_qfq）秒算全 A 股四阶段宽度分布（若未建库则返回 None）。"""
    date_filter = f"DATE '{as_of}'" if as_of else "(SELECT MAX(date) FROM v_daily_qfq)"
    sql = f"""
    WITH target_dt AS (
        SELECT MAX(date) AS max_dt FROM v_daily_qfq WHERE date <= {date_filter}
    ),
    recent AS (
        SELECT thscode, date, close,
               AVG(close) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS ma30,
               AVG(close) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS ma60,
               AVG(close) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 119 PRECEDING AND CURRENT ROW) AS ma120,
               AVG(close) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS ma250,
               MAX(close) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS hi250,
               LAG(close, 20) OVER (PARTITION BY thscode ORDER BY date) AS c20,
               LAG(close, 60) OVER (PARTITION BY thscode ORDER BY date) AS c60,
               COUNT(*) OVER (PARTITION BY thscode ORDER BY date ROWS BETWEEN 249 PRECEDING AND CURRENT ROW) AS cnt250
        FROM v_daily_qfq
        WHERE date >= (SELECT max_dt - INTERVAL 450 DAY FROM target_dt)
          AND date <= (SELECT max_dt FROM target_dt)
    ),
    with_slope AS (
        SELECT *, LAG(ma250, {SLOPE_STEP}) OVER (PARTITION BY thscode ORDER BY date) AS ma250_prev
        FROM recent
    )
    SELECT CAST(date AS VARCHAR) AS d, close, ma30, ma60, ma120, ma250, ma250_prev, hi250, c20, c60
    FROM with_slope
    WHERE date = (SELECT max_dt FROM target_dt) AND cnt250 = 250 AND ma250_prev IS NOT NULL
    """
    try:
        rows = hf("db", "query", "--sql", sql, timeout=60)
    except Exception:
        return None
    if not rows:
        return None
    counts = {1: 0, 2: 0, 3: 0, 4: 0}
    above_ma250 = 0
    above_ma60 = 0
    for r in rows:
        st = classify_weinstein_point(
            r["close"], r["ma30"], r["ma60"], r["ma120"],
            r["ma250"], r["ma250_prev"], r["hi250"], r["c20"], r["c60"],
        )
        counts[st["stage"]] += 1
        if r["close"] > r["ma250"]:
            above_ma250 += 1
        if r["close"] > r["ma60"]:
            above_ma60 += 1
    total = len(rows)
    return {
        "date": rows[0]["d"],
        "total_stocks": total,
        "stage_counts": {STAGE_LABELS[k]: counts[k] for k in (1, 2, 3, 4)},
        "stage_pct": {STAGE_LABELS[k]: round(counts[k] / total * 100.0, 1) for k in (1, 2, 3, 4)},
        "above_ma250_pct": round(above_ma250 / total * 100.0, 1),
        "above_ma60_pct": round(above_ma60 / total * 100.0, 1),
    }


def run_single_stock(code: str, as_of: str | None = None, refresh_ind: bool = False) -> dict[str, Any]:
    tc = normalize_thscode(code)
    ind_cache = ensure_industry_cache(force_refresh=refresh_ind)
    meta = ind_cache["stock_to_ind"].get(tc, {})
    ind_code = meta.get("ind_code")
    ind_name = meta.get("ind_name")

    end_dt = dt.date.fromisoformat(as_of) if as_of else dt.date.today()
    start_dt = end_dt - dt.timedelta(days=520)
    start_ms = str(int(dt.datetime(start_dt.year, start_dt.month, start_dt.day, tzinfo=dt.timezone.utc).timestamp() * 1000))
    end_ms = str(int(dt.datetime(end_dt.year, end_dt.month, end_dt.day, 23, 59, 59, tzinfo=dt.timezone.utc).timestamp() * 1000))

    idx_codes = [BENCH_CODE] + ([ind_code] if ind_code else [])
    idx_hist = fetch_index_histories(idx_codes, as_of=as_of)
    bench_st = classify_series(idx_hist.get(BENCH_CODE, []), as_of=as_of, bench_chg60=0.0)
    bench_chg60 = bench_st["chg60_pct"] if bench_st else 0.0

    ind_st = classify_series(idx_hist.get(ind_code, []), as_of=as_of, bench_chg60=bench_chg60) if ind_code else None
    kl = hf("market", "history", "--thscode", tc, "--start-ms", start_ms, "--end-ms", end_ms, "--adjust", "forward")["item"]
    stk_st = classify_series(kl, as_of=as_of, bench_chg60=bench_chg60)

    return {
        "mode": "stock",
        "thscode": tc,
        "name": meta.get("stock_name") or tc,
        "as_of": as_of or (stk_st["date"] if stk_st else None),
        "stock_stage": stk_st,
        "industry": {"thscode": ind_code, "name": ind_name, "stage": ind_st} if ind_code else None,
        "benchmark_hs300": bench_st,
        "source": "同花顺金融数据 API",
    }


def run_market_scan(as_of: str | None = None, refresh_ind: bool = False) -> dict[str, Any]:
    t0 = time.time()
    ind_cache = ensure_industry_cache(force_refresh=refresh_ind)
    industries = ind_cache["industries"]
    broad_codes = [c for c, _ in BROAD_INDICES]
    ind_codes = [x["thscode"] for x in industries]

    all_hist = fetch_index_histories(broad_codes + ind_codes, as_of=as_of)
    bench_st = classify_series(all_hist.get(BENCH_CODE, []), as_of=as_of, bench_chg60=0.0)
    bench_chg60 = bench_st["chg60_pct"] if bench_st else 0.0

    broad_out = []
    for code, name in BROAD_INDICES:
        st = classify_series(all_hist.get(code, []), as_of=as_of, bench_chg60=bench_chg60 if code != BENCH_CODE else 0.0)
        if st:
            broad_out.append({"thscode": code, "name": name, **st})

    ind_out = []
    for x in industries:
        st = classify_series(all_hist.get(x["thscode"], []), as_of=as_of, bench_chg60=bench_chg60)
        if st:
            ind_out.append({"thscode": x["thscode"], "name": x["name"], **st})

    by_stage = {1: [], 2: [], 3: [], 4: []}
    for item in ind_out:
        by_stage[item["stage"]].append(item)
    for k in by_stage:
        by_stage[k].sort(key=lambda r: r["rs60_pct"], reverse=True)

    breadth = compute_duckdb_breadth(as_of=as_of)
    return {
        "mode": "market",
        "as_of": as_of or (bench_st["date"] if bench_st else None),
        "elapsed_sec": round(time.time() - t0, 2),
        "broad_indices": broad_out,
        "market_breadth": breadth,
        "industry_summary": {STAGE_LABELS[k]: len(by_stage[k]) for k in (1, 2, 3, 4)},
        "industries_by_stage": {STAGE_LABELS[k]: by_stage[k] for k in (1, 2, 3, 4)},
        "source": "同花顺金融数据 API",
    }


def to_markdown(d: dict[str, Any]) -> str:
    if d["mode"] == "stock":
        s = d["stock_stage"]
        ind = d["industry"]
        b = d["benchmark_hs300"]
        out = [
            f"## {d['name']}（{d['thscode']}）温斯坦阶段定位",
            f"> 截至 {d['as_of']}；数据由{d['source']}提供。阶段仅描述趋势位置，不单独作为买卖依据。",
            "",
            "| 维度 | 标的 | 当前阶段 | 细分状态 | 收盘 / 年线(MA250) | 年线5周斜率 | 60日相对沪深300 |",
            "| :--- | :--- | :--- | :--- | ---: | ---: | ---: |",
        ]
        if s:
            ma250_s = f"{s['close']:.2f} / {s['ma250']:.2f}" if s["ma250"] else f"{s['close']:.2f} / —"
            sl_s = f"{s['ma250_slope_5w_pct']:+.2f}%" if s["ma250_slope_5w_pct"] is not None else "—"
            out.append(f"| 个股 | {d['name']} | {s['stage_label']} | {s['sub_stage']} | {ma250_s} | {sl_s} | {s['rs60_pct']:+.1f}% |")
        if ind and ind.get("stage"):
            is_ = ind["stage"]
            out.append(f"| 所属行业 | {ind['name']} | {is_['stage_label']} | {is_['sub_stage']} | {is_['close']:.1f} / {is_['ma250']:.1f} | {is_['ma250_slope_5w_pct']:+.2f}% | {is_['rs60_pct']:+.1f}% |")
        if b:
            out.append(f"| 大盘基准 | 沪深300 | {b['stage_label']} | {b['sub_stage']} | {b['close']:.1f} / {b['ma250']:.1f} | {b['ma250_slope_5w_pct']:+.2f}% | 0.0% |")
        return "\n".join(out)

    out = [
        f"## A 股温斯坦四阶段全景（截至 {d['as_of']}）",
        f"> 数据由{d['source']}提供（耗时 {d['elapsed_sec']} 秒）。阶段仅描述大盘与行业趋势位置，不单独作为买卖建议。",
        "",
        "### 一、四大宽基指数",
        "| 指数 | 阶段 | 细分 | 收盘 / 年线 | 年线5周斜率 | 20日涨跌 | 60日涨跌 |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: |",
    ]
    for r in d["broad_indices"]:
        out.append(
            f"| {r['name']} (`{r['thscode']}`) | {r['stage_label']} | {r['sub_stage']} "
            f"| {r['close']:.1f} / {r['ma250']:.1f} | {r['ma250_slope_5w_pct']:+.2f}% "
            f"| {r['chg20_pct']:+.1f}% | {r['chg60_pct']:+.1f}% |"
        )
    br = d.get("market_breadth")
    if br:
        out += [
            "",
            f"### 二、全 A 股宽度（本地库 {br['date']}，共 {br['total_stocks']} 只满年线标的）",
            f"- 站上年线(MA250)占比：**{br['above_ma250_pct']}%**；站上 MA60 占比：**{br['above_ma60_pct']}%**",
            "- 四阶段分布：" + " / ".join(f"{k} {br['stage_counts'][k]}只 ({br['stage_pct'][k]}%)" for k in STAGE_LABELS.values()),
        ]
    out += [
        "",
        "### 三、同花顺 90 个二级行业阶段分布",
        "- 统计：" + " / ".join(f"{k} **{v}** 个" for k, v in d["industry_summary"].items()),
    ]
    for stage_k in ("Stage 2 上升", "Stage 1 筑底", "Stage 3 滞涨", "Stage 4 下跌"):
        items = d["industries_by_stage"][stage_k]
        if not items:
            continue
        top = items[:12]
        names = "、".join(f"{x['name']}({x['rs60_pct']:+.1f}%)" for x in top)
        more = f" 等共 {len(items)} 个" if len(items) > 12 else ""
        out.append(f"- **{stage_k}**（按 60 日相对沪深300 排序）：{names}{more}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="A 股温斯坦四阶段扫描器")
    ap.add_argument("--stock", help="查询单只 A 股及其所属行业阶段，如 600426")
    ap.add_argument("--as-of", help="指定历史日期 YYYY-MM-DD（用于历史回放）")
    ap.add_argument("--refresh-industries", action="store_true", help="强制刷新同花顺 90 行业缓存")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args()

    try:
        if args.stock:
            res = run_single_stock(args.stock, as_of=args.as_of, refresh_ind=args.refresh_industries)
        else:
            res = run_market_scan(as_of=args.as_of, refresh_ind=args.refresh_industries)
    except Exception as e:
        print(f"运行失败：{e}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else to_markdown(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
