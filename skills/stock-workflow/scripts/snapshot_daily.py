#!/usr/bin/env python3
"""轨道二每日归档：把同花顺情绪类接口按交易日存到本地，攒自己的历史数据。

为什么要做：涨停池、龙虎榜、热榜等接口只能查最近一年，不存就永久丢失。

存放位置：$STOCK_WORKFLOW_DATA/archive/（默认 ~/.agents/stock-workflow-data/archive/），绝不放进 git 仓库。
    archive/YYYY/YYYY-MM-DD/<接口>.json        按交易日可回查的接口
    archive/YYYY/YYYY-MM-DD/_manifest.json      该日各接口状态（ok / empty / failed）
    archive/current/YYYY-MM-DD/<接口>.json      只能查"当前"的接口（连板天梯、监控名单），只在当天运行时存
    archive/abnormal_monitor_history.json       严重异动/重点监控历史名单（滚动合并）

用法：
    python3 snapshot_daily.py                   # 补齐日历里所有缺失/失败的已收盘交易日（已存的自动跳过）；当天收盘后运行还会存"当前"类接口
    python3 snapshot_daily.py --backfill        # 同上（保留旧参数名）
    python3 snapshot_daily.py --date 2026-06-01 # 只归档某一天
    python3 snapshot_daily.py --status          # 看归档覆盖情况
    可选：--with-auction 同时归档竞价异动（每天约 48 次调用，默认不存）
退出码：0 全部成功；1 有接口失败（已记入 _manifest，下次运行会自动重试）；2 环境错误。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, HFError, write_json_atomic  # noqa: E402
from common import hf as _hf  # noqa: E402


def hf(*args, **kw):
    kw.setdefault("retries", 5)   # 批量补采多给几次机会
    return _hf(*args, **kw)

ARCHIVE = DATA_DIR / "archive"
CN = dt.timezone(dt.timedelta(hours=8))
CLOSE_READY = (16, 0)      # 16:00 以后才认为当天盘后数据已出齐
PACE = 0.4                 # 批量补采时每次调用前的间隔（秒）


def date_ms(d: str) -> str:
    y, m, dd = map(int, d.split("-"))
    return str(int(dt.datetime(y, m, dd, tzinfo=CN).timestamp() * 1000))


def fetch_paged(cmd: str, d: str, size: int = 200) -> list:
    items, page = [], 1
    while True:
        data = hf("special", cmd, "--date-ms", date_ms(d), "--size", str(size), "--page", str(page), pace=PACE)
        items += data.get("item") or []
        pages = (data.get("pagination") or {}).get("pages") or 1
        if page >= pages:
            return items
        page += 1


def fetch_auction(d: str) -> list:
    items, page = [], 1
    while True:
        data = hf("special", "auction-opportunities", "--date", d, "--size", "20", "--page", str(page), pace=PACE)
        items += data.get("item") or []
        if not (data.get("pagination") or {}).get("has_next"):
            return items
        page += 1


# 名称 → (取数函数, 判定"空"的函数)。空结果照存，但在 manifest 标 empty，--refetch-empty 时重取
DATED = {
    "limit_up_pool": lambda d: fetch_paged("limit-up-pool", d),
    "limit_down_pool": lambda d: fetch_paged("limit-down-pool", d),
    "limit_break_pool": lambda d: fetch_paged("limit-break-pool", d),
    "limit_up_statistics": lambda d: hf("special", "limit-up-statistics", "--date", d, pace=PACE),
    "dragon_tiger": lambda d: hf("special", "dragon-tiger", "--date", d, "--board-type", "all", pace=PACE),
    "hot_stock": lambda d: hf("special", "hot-stock-history", "--date", d, pace=PACE),
}


def is_empty(name: str, obj) -> bool:
    if isinstance(obj, list):
        return len(obj) == 0
    if name == "limit_up_statistics":
        return not obj or obj.get("limit_up_stock_count") in (None, 0)
    if name == "dragon_tiger":
        return not obj or not obj.get("stock_items")
    if name == "hot_stock":
        return not obj or not obj.get("item")
    return not obj


def day_dir(d: str) -> Path:
    return ARCHIVE / d[:4] / d


def load_manifest(d: str) -> dict:
    p = day_dir(d) / "_manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"date": d, "endpoints": {}}


def archive_day(d: str, refetch_empty: bool = False, with_auction: bool = False) -> dict:
    man = load_manifest(d)
    names = dict(DATED)
    if with_auction:
        names["auction_opportunities"] = fetch_auction
    for name, fn in names.items():
        st = man["endpoints"].get(name, {}).get("status")
        f = day_dir(d) / f"{name}.json"
        if (f.exists() and (st == "ok" or (st == "empty" and not refetch_empty))) or st == "unavailable":
            continue                                   # 断点续传：已存过、或上游确认没有数据，就跳过
        try:
            obj = fn(d)
            write_json_atomic(f, obj)
            status = "empty" if is_empty(name, obj) else "ok"
            n = len(obj) if isinstance(obj, list) else None
            man["endpoints"][name] = {"status": status, "rows": n, "at": dt.datetime.now(CN).isoformat(timespec="seconds")}
        except HFError as e:
            tries = man["endpoints"].get(name, {}).get("tries", 0) + 1
            # 上游明确报"数据源没有这天的数据"连续 3 次运行都失败：标为 unavailable，以后不再重试
            gone = e.code == "FUYAO_5003" and tries >= 3
            man["endpoints"][name] = {"status": "unavailable" if gone else "failed", "tries": tries,
                                      "error": str(e)[:200], "at": dt.datetime.now(CN).isoformat(timespec="seconds")}
        write_json_atomic(day_dir(d) / "_manifest.json", man)
    return man


def archive_current(d: str) -> dict:
    """只能查'当前'的接口：只有归档的就是今天时才存。"""
    out = {}
    base = ARCHIVE / "current" / d
    for name, args in {"limit_up_ladder": ("special", "limit-up-ladder"),
                       "abnormal_monitor_current": ("special", "abnormal-monitor", "--state", "current")}.items():
        try:
            write_json_atomic(base / f"{name}.json", hf(*args))
            out[name] = "ok"
        except HFError as e:
            out[name] = f"failed: {str(e)[:120]}"
    # 监控历史名单：分页全量拉取，按 (代码, 开始日, 类型) 合并去重
    try:
        rows, page = [], 1
        while True:
            data = hf("special", "abnormal-monitor", "--state", "history", "--size", "30", "--page", str(page), pace=0.2)
            rows += data.get("item") or []
            if not (data.get("pagination") or {}).get("has_next"):
                break
            page += 1
        hist_f = ARCHIVE / "abnormal_monitor_history.json"
        old = json.loads(hist_f.read_text(encoding="utf-8")) if hist_f.exists() else []
        key = lambda r: (r.get("thscode"), r.get("start_date_ms"), r.get("monitor_type"))
        merged = {key(r): r for r in old}
        merged.update({key(r): r for r in rows})
        write_json_atomic(hist_f, sorted(merged.values(), key=lambda r: (r.get("start_date_ms") or 0)))
        out["abnormal_monitor_history"] = f"ok（共 {len(merged)} 条）"
    except HFError as e:
        out["abnormal_monitor_history"] = f"failed: {str(e)[:120]}"
    return out


def trading_days() -> list[str]:
    items = hf("market", "calendar")["item"]
    return sorted(f"{x['date'][:4]}-{x['date'][4:6]}-{x['date'][6:]}" for x in items)


def last_closed_day(days: list[str]) -> str:
    now = dt.datetime.now(CN)
    today = now.strftime("%Y-%m-%d")
    past = [d for d in days if d < today]
    if today in days and (now.hour, now.minute) >= CLOSE_READY:
        return today
    return past[-1]


def status(days: list[str]) -> int:
    done = {"ok": 0, "partial": 0, "missing": 0}
    failed = []
    upto = last_closed_day(days)
    for d in [x for x in days if x <= upto]:
        man = load_manifest(d)["endpoints"]
        sts = [man.get(n, {}).get("status") for n in DATED]
        if all(s in ("ok", "empty", "unavailable") for s in sts):
            done["ok"] += 1
        elif any(sts):
            done["partial"] += 1
            failed.append(d)
        else:
            done["missing"] += 1
    rng = [x for x in days if x <= upto]
    print(f"交易日历范围 {rng[0]} ~ {rng[-1]}，共 {len(rng)} 个已收盘交易日")
    print(f"完整 {done['ok']}，部分失败 {done['partial']}，未归档 {done['missing']}")
    if failed:
        print("部分失败的日期：" + "、".join(failed[:20]))
    return 0 if done["partial"] == 0 and done["missing"] == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="轨道二每日归档（同花顺情绪类接口）")
    ap.add_argument("--backfill", action="store_true", help="与默认行为相同（保留兼容）")
    ap.add_argument("--date", help="只归档某一天 YYYY-MM-DD")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--refetch-empty", action="store_true", help="对之前返回空结果的接口重新取数")
    ap.add_argument("--with-auction", action="store_true", help="同时归档竞价异动（每天约 48 次调用）")
    a = ap.parse_args()
    try:
        days = trading_days()
    except HFError as e:
        print(f"取交易日历失败：{e}", file=sys.stderr)
        return 2
    if a.status:
        return status(days)

    upto = last_closed_day(days)
    if a.date:
        targets = [a.date]
    else:                                   # 默认即补齐：漏跑的日子只要还在一年保留期内都会补上
        targets = [d for d in days if d <= upto]

    t0, bad = time.time(), []
    for i, d in enumerate(targets, 1):
        man = archive_day(d, a.refetch_empty, a.with_auction)
        fails = [n for n, v in man["endpoints"].items() if v.get("status") == "failed"]
        if fails:
            bad.append(d)
        if len(targets) > 1 and (i % 20 == 0 or i == len(targets)):
            print(f"[{i}/{len(targets)}] {d} 用时 {time.time() - t0:.0f}s，失败日期 {len(bad)} 个", flush=True)
    if not a.date and upto == dt.datetime.now(CN).strftime("%Y-%m-%d"):
        cur = archive_current(upto)
        print("当前类接口：" + "；".join(f"{k} {v}" for k, v in cur.items()))
        if any(str(v).startswith("failed") for v in cur.values()):
            bad.append("current")
    print(f"归档完成：{len(targets)} 个交易日，失败 {len(bad)} 个" + (f"（{'、'.join(bad[:10])}）" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
