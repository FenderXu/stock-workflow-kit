#!/usr/bin/env python3
"""A 股公告、股权质押与限售解禁自动扫雷器（纯 Python 3 标准库）。

职责：
  1. 近 1 年公告扫雷（主源：hithink-finance news notice-list；失败或无 CLI 时自动降级到
     中国证监会指定信披平台巨潮资讯网 cninfo.com.cn），区分红灯（立案/处罚/司法冻结/
     退市风险/非标审计/债务违约）与黄灯（警示函/监管函/减持计划/业绩预亏/补充质押等）。
  2. 股权质押比例（中国结算每周总质押率 RPT_CSDC_LIST，沪深覆盖、北交所明示缺口，
     自动识别已清零的历史旧记录）。
  3. 未来 90 天限售股解禁日历（RPT_LIFT_STAGE），并判断下一交易日窗口内是否临近解禁。

用法：
    python3 risk_scan.py 300660              # Markdown 报告
    python3 risk_scan.py 920593 --json       # 机器可读 JSON
    python3 risk_scan.py 600519 --fallback   # 强制使用巨潮官方免费备胎测试

退出码：0 = 无红灯；1 = 命中红灯（立案/处罚/司法冻结/退市风险等）；2 = 代码无效或核心取数失败。
所有输出仅供客观风险排查，不构成投资建议。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, hf, thscode, write_json_atomic  # noqa: E402

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
CNINFO_CACHE = DATA_DIR / "cache" / "cninfo_stocks.json"
CNINFO_CACHE_TTL = 7 * 86400

# ---------- 公告关键词分级（严控误报）----------
# 红灯：直接触发基本面卖出红线或买前一票否决
RED_RULES: list[tuple[str, str]] = [
    ("立案告知书", "立案调查"),
    ("立案调查", "立案调查"),
    ("证监会立案", "立案调查"),
    ("中国证券监督管理委员会立案", "立案调查"),
    ("行政处罚决定书", "行政处罚"),
    ("行政处罚事先告知书", "行政处罚"),
    ("司法冻结", "司法冻结"),
    ("轮候冻结", "司法冻结"),
    ("股份冻结", "司法冻结"),
    ("主要银行账户被冻结", "账户冻结"),
    ("银行账户被冻结", "账户冻结"),
    ("退市风险警示", "退市风险"),
    ("实施其他风险警示", "ST/风险警示"),
    ("终止上市", "退市风险"),
    ("重大违法强制退市", "退市风险"),
    ("无法表示意见", "非标审计"),
    ("否定意见", "非标审计"),
    ("破产重整", "破产重整"),
    ("债务违约", "债务违约"),
]

# 黄灯：重要风险提醒（不直接否决硬指标，提示人工关注）
YELLOW_RULES: list[tuple[str, str]] = [
    ("警示函", "监管警示"),
    ("行政监管措施", "监管措施"),
    ("监管函", "监管函"),
    ("通报批评", "纪律处分"),
    ("公开谴责", "纪律处分"),
    ("关注函", "交易所关注"),
    ("问询函", "交易所问询"),
    ("业绩预亏", "业绩预亏"),
    ("首亏", "业绩预亏"),
    ("续亏", "业绩预亏"),
    ("业绩预告修正", "业绩修正"),
    ("减持计划", "股东减持"),
    ("减持股份预披露", "股东减持"),
    ("股份质押", "股份质押"),
    ("补充质押", "补充质押"),
]

# 仅豁免“冻结”红灯的正面表述（不能豁免立案/处罚）
FREEZE_EXEMPT = ("解除冻结", "解除司法冻结", "解除轮候冻结", "解除股份冻结")

# 黄灯误报过滤（常规再融资审核、正面承诺、股权激励常规文档）
YELLOW_EXEMPT = (
    "承诺不减持",
    "自愿承诺不减持",
    "提前终止减持",
    "解除质押",
    "质押解除",
    "解除冻结",
    "股权激励",
    "限制性股票",
    "法律意见书",
    "核查意见",
    "审核问询函",
)

_REFINANCE_INQUIRY_RE = re.compile(r"(可转换公司债券|向特定对象发行|发行股份|重大资产重组|并购重组).*问询函")


def _clean_title(title: str) -> str:
    return re.sub(r"</?em>", "", title or "").strip()


# 行政处罚分级：证券监管（证监会/证监局/交易所）的处罚仍是红灯；标题明确是分/子公司、或明确是非证券监管部门
# （环保、市场监管、药监、税务、消防等）的处罚降为黄灯，交人工看具体内容。拿不准的一律保持红灯。
SECURITIES_REGULATORS = ("证监会", "证券监督管理委员会", "证监局", "证券交易所", "上交所", "深交所", "北交所")
NON_SECURITIES_PENALTY_HINTS = ("分公司", "子公司", "生态环境", "环保", "市场监督", "市场监管", "药品监督", "药监",
                                "医疗保障", "医保局", "税务", "应急管理", "消防", "海关", "自然资源", "住房和城乡建设",
                                "卫生健康", "安全生产", "外汇管理")


def classify_notice(title: str) -> tuple[str | None, str | None]:
    t = _clean_title(title)
    if not t:
        return None, None
    for kw, cat in RED_RULES:
        if kw in t:
            if "冻结" in kw and any(ex in t for ex in FREEZE_EXEMPT):
                continue
            if cat == "行政处罚" and not any(r in t for r in SECURITIES_REGULATORS) \
                    and any(h in t for h in NON_SECURITIES_PENALTY_HINTS):
                return "yellow", "行政处罚（非证券监管/分子公司）"
            return "red", cat
    if any(ex in t for ex in YELLOW_EXEMPT):
        return None, None
    if _REFINANCE_INQUIRY_RE.search(t):
        return None, None
    for kw, cat in YELLOW_RULES:
        if kw in t:
            return "yellow", cat
    return None, None


def _http_json(url: str, data: bytes | None = None, headers: dict[str, str] | None = None, timeout: int = 12) -> Any:
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _fetch_notices_hithink(tc: str, cutoff: str, eff_date: str, max_pages: int = 2) -> dict[str, Any]:
    """主源：同花顺官方公告列表 API（单页 100 条，不足 1 年自动补翻第 2 页）。"""
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    ctime = "0"
    for _ in range(max_pages):
        args = ["news", "notice-list", "--thscode", tc, "--limit", "100"]
        if ctime and ctime != "0":
            args += ["--ctime", ctime]
        data = hf(*args, retries=2, timeout=20)
        items = data.get("items") or []
        if not items:
            break
        oldest_in_page = None
        for it in items:
            d = str(it.get("date") or "")[:10]
            title = _clean_title(it.get("title") or "")
            key = f"{it.get('seq') or it.get('guid') or ''}|{d}|{title}"
            if key in seen:
                continue
            seen.add(key)
            if d:
                oldest_in_page = d if oldest_in_page is None else min(oldest_in_page, d)
            if d and d > eff_date:
                continue
            if d and d < cutoff:
                continue
            rows.append({"date": d, "title": title, "url": it.get("pc_url") or ""})
        next_ctime = str(data.get("next_ctime") or "")
        if not next_ctime or next_ctime == ctime or (oldest_in_page and oldest_in_page <= cutoff):
            break
        ctime = next_ctime
    return {"ok": True, "source": "hithink-finance", "items": rows}


def _load_cninfo_orgid(code6: str) -> str:
    """获取巨潮资讯网官方 orgId（本地缓存 7 天，避免重复下载全市场映射表）。"""
    mapping: dict[str, str] = {}
    if CNINFO_CACHE.exists():
        try:
            if time.time() - CNINFO_CACHE.stat().st_mtime < CNINFO_CACHE_TTL:
                mapping = json.loads(CNINFO_CACHE.read_text(encoding="utf-8"))
        except Exception:
            mapping = {}
    if code6 not in mapping:
        raw = _http_json("https://www.cninfo.com.cn/new/data/szse_stock.json", timeout=12)
        stock_list = raw.get("stockList") or []
        mapping = {str(x["code"]): str(x["orgId"]) for x in stock_list if x.get("code") and x.get("orgId")}
        try:
            write_json_atomic(CNINFO_CACHE, mapping)
        except Exception:
            pass
    return mapping.get(code6, "")


def _fetch_notices_cninfo(tc: str, cutoff: str, eff_date: str, max_pages: int = 4) -> dict[str, Any]:
    """备胎：中国证监会指定信息披露平台巨潮资讯网（免费免 Key，沪深京全覆盖）。"""
    code6, mkt = tc.split(".")
    col = {"SH": "sse", "SZ": "szse", "BJ": "bj"}.get(mkt, "szse")
    orgid = _load_cninfo_orgid(code6)
    if not orgid:
        raise RuntimeError(f"巨潮映射表未找到 {code6} 的 orgId")
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Origin": "https://www.cninfo.com.cn",
        "Referer": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
    }
    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        form = urllib.parse.urlencode({
            "pageNum": str(page),
            "pageSize": "30",
            "column": col,
            "tabName": "fulltext",
            "plate": "",
            "stock": f"{code6},{orgid}",
            "searchkey": "",
            "secid": "",
            "category": "",
            "trade": "",
            "seDate": f"{cutoff}~{eff_date}",
            "sortName": "",
            "sortType": "",
            "isHLtitle": "false",
        }).encode("utf-8")
        res = _http_json("https://www.cninfo.com.cn/new/hisAnnouncement/query", data=form, headers=headers, timeout=12)
        anns = res.get("announcements") or []
        if not anns:
            break
        for a in anns:
            ts = a.get("announcementTime")
            d = dt.datetime.fromtimestamp(ts / 1000, tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d") if ts else ""
            title = _clean_title(a.get("announcementTitle") or "")
            aid = str(a.get("announcementId") or "")
            key = f"{aid}|{d}|{title}"
            if key in seen:
                continue
            seen.add(key)
            url = f"https://www.cninfo.com.cn/new/disclosure/detail?announcementId={aid}" if aid else ""
            rows.append({"date": d, "title": title, "url": url})
        if not res.get("hasMore"):
            break
    return {"ok": True, "source": "cninfo", "items": rows}


def _datacenter(report: str, filter_str: str, sort_col: str, sort_type: str = "-1", page_size: int = 10) -> list[dict[str, Any]]:
    qs = urllib.parse.urlencode({
        "reportName": report,
        "columns": "ALL",
        "filter": filter_str,
        "pageNumber": 1,
        "pageSize": page_size,
        "sortColumns": sort_col,
        "sortTypes": sort_type,
        "source": "WEB",
        "client": "WEB",
    })
    url = f"https://datacenter-web.eastmoney.com/api/data/v1/get?{qs}"
    d = _http_json(url, headers={"Referer": "https://data.eastmoney.com/"}, timeout=10)
    return ((d.get("result") or {}).get("data")) or []


def fetch_pledge(tc: str, eff_date: str) -> dict[str, Any]:
    """查询中国结算每周全公司总质押率（沪深覆盖；北交所无此表）。"""
    code6, mkt = tc.split(".")
    if mkt == "BJ":
        return {
            "ok": False,
            "supported": False,
            "scope": "全公司总股本质押率（中国结算每周统计）",
            "current_ratio_pct": None,
            "summary": "北交所无中国结算质押统计表（需人工核对公告）",
            "needs_manual_check": True,
        }
    try:
        rows = _datacenter("RPT_CSDC_LIST", f'(SECURITY_CODE="{code6}")', "TRADE_DATE", "-1", page_size=1)
        if not rows:
            return {
                "ok": True,
                "supported": True,
                "scope": "全公司总股本质押率（中国结算每周统计）",
                "current_ratio_pct": 0.0,
                "last_date": None,
                "is_stale": False,
                "summary": "0%（中国结算无在押记录）",
                "needs_manual_check": False,
            }
        r = rows[0]
        rec_date = str(r.get("TRADE_DATE") or "")[:10]
        ratio = float(r.get("PLEDGE_RATIO") or 0.0)
        deals = int(r.get("PLEDGE_DEAL_NUM") or 0)
        gap_days = (dt.date.fromisoformat(eff_date) - dt.date.fromisoformat(rec_date)).days if rec_date else 999
        # 中国结算每周更新；仅列出当前在押标的，记录距今超 14 天说明已清零退出最新一期榜单
        if gap_days > 14:
            return {
                "ok": True,
                "supported": True,
                "scope": "全公司总股本质押率（中国结算每周统计）",
                "current_ratio_pct": 0.0,
                "last_date": rec_date,
                "last_ratio_pct": round(ratio, 2),
                "is_stale": True,
                "summary": f"最新一期无在押（上次记录 {rec_date}：{ratio:.2f}%）",
                "needs_manual_check": False,
            }
        return {
            "ok": True,
            "supported": True,
            "scope": "全公司总股本质押率（中国结算每周统计）",
            "current_ratio_pct": round(ratio, 2),
            "last_date": rec_date,
            "deals": deals,
            "is_stale": False,
            "summary": f"全公司总质押率 {ratio:.2f}%（统计日 {rec_date}，{deals} 笔）",
            "needs_manual_check": ratio >= 10.0,
        }
    except Exception as e:
        return {
            "ok": False,
            "supported": True,
            "scope": "全公司总股本质押率（中国结算每周统计）",
            "current_ratio_pct": None,
            "summary": f"本轮未获取（{type(e).__name__}，需人工核对）",
            "needs_manual_check": True,
        }


def fetch_unlock(tc: str, eff_date: str, forward_days: int = 90) -> dict[str, Any]:
    """查询未来 90 天限售股解禁日历，并识别下一交易日窗口（含周末顺延）临近解禁。"""
    code6 = tc.split(".")[0]
    base_d = dt.date.fromisoformat(eff_date)
    end_d = base_d + dt.timedelta(days=forward_days)
    # 临近窗口：覆盖下一交易日及未来 5 个自然日（周五可覆盖到下周三）
    imminent_days = 5
    try:
        rows = _datacenter(
            "RPT_LIFT_STAGE",
            f'(SECURITY_CODE="{code6}")(FREE_DATE>=\'{eff_date}\')(FREE_DATE<=\'{end_d.isoformat()}\')',
            "FREE_DATE", "1", page_size=10,
        )
        upcoming = []
        imminent = []
        for r in rows:
            fdate = str(r.get("FREE_DATE") or "")[:10]
            ftype = str(r.get("FREE_SHARES_TYPE") or "限售股")
            ratio_pct = round(float(r.get("FREE_RATIO") or 0.0) * 100.0, 2)
            able_10k = round(float(r.get("ABLE_FREE_SHARES") or r.get("FREE_SHARES") or 0.0), 2)
            item = {"date": fdate, "type": ftype, "ratio_pct": ratio_pct, "able_shares_10k": able_10k}
            upcoming.append(item)
            if fdate and (dt.date.fromisoformat(fdate) - base_d).days <= imminent_days:
                imminent.append(item)
        if imminent:
            head = imminent[0]
            summary = f"临近解禁：{head['date']}（{head['type']}，占总股本 {head['ratio_pct']:.2f}%）"
        elif upcoming:
            head = upcoming[0]
            summary = f"未来90天有 {len(upcoming)} 批（最近 {head['date']}，{head['type']}，占比 {head['ratio_pct']:.2f}%）"
        else:
            summary = "未来90天无待解禁"
        return {
            "ok": True,
            "imminent": bool(imminent),
            "imminent_items": imminent,
            "upcoming": upcoming,
            "summary": summary,
        }
    except Exception as e:
        return {
            "ok": False,
            "imminent": False,
            "imminent_items": [],
            "upcoming": [],
            "summary": f"本轮未获取（{type(e).__name__}，需人工核对）",
        }


def scan(code: str, as_of: str | None = None, days: int = 365, force_fallback: bool = False) -> dict[str, Any]:
    """执行单股完整风险扫描（公告 + 质押 + 解禁）。"""
    tc = thscode(code)
    eff_date = as_of or dt.date.today().isoformat()
    cutoff = (dt.date.fromisoformat(eff_date) - dt.timedelta(days=days)).isoformat()

    notice_res: dict[str, Any] = {"ok": False, "source": "none", "items": [], "error": ""}
    if not force_fallback:
        try:
            notice_res = _fetch_notices_hithink(tc, cutoff, eff_date)
        except Exception as e:
            notice_res["error"] = str(e)

    if not notice_res["ok"]:
        try:
            notice_res = _fetch_notices_cninfo(tc, cutoff, eff_date)
        except Exception as e:
            prev_err = notice_res.get("error") or ""
            notice_res = {
                "ok": False,
                "source": "failed",
                "items": [],
                "error": f"主源({prev_err or '跳过'}) / 巨潮({e})",
            }

    reds, yellows = [], []
    dates = [it["date"] for it in notice_res["items"] if it.get("date")]
    oldest_date = min(dates) if dates else None
    for it in notice_res["items"]:
        lvl, cat = classify_notice(it["title"])
        if lvl == "red":
            reds.append({"date": it["date"], "category": cat, "title": it["title"], "url": it.get("url", "")})
        elif lvl == "yellow":
            yellows.append({"date": it["date"], "category": cat, "title": it["title"], "url": it.get("url", "")})

    pledge = fetch_pledge(tc, eff_date)
    unlock = fetch_unlock(tc, eff_date)

    # 若公告出现股份质押/补充质押，即便总质押率不高也提醒复核控股股东单人质押比例
    if any(y["category"] in ("股份质押", "补充质押") for y in yellows):
        pledge["needs_manual_check"] = True

    return {
        "code": tc,
        "as_of": eff_date,
        "lookback_days": days,
        "notices": {
            "ok": notice_res["ok"],
            "source": notice_res["source"],
            "scanned_count": len(notice_res["items"]),
            "oldest_date": oldest_date,
            "red_flags": reds,
            "yellow_flags": yellows,
            "error": notice_res.get("error", ""),
        },
        "pledge": pledge,
        "unlock": unlock,
        "has_red_flag": bool(reds),
        "imminent_unlock": bool(unlock.get("imminent")),
    }


def to_md(d: dict[str, Any]) -> str:
    n = d["notices"]
    src_label = {"hithink-finance": "同花顺金融数据 API", "cninfo": "巨潮资讯网官方信披（降级备胎）"}.get(n["source"], n["source"])
    out = [
        f"## {d['code']} 公告、质押与解禁扫雷（截至 {d['as_of']}）",
        f"> 公告源：{src_label}；质押/解禁源：中国结算/公开限售解禁日历。",
        "",
    ]
    if not n["ok"]:
        out.append(f"- **公告扫雷**：⚠️ 本轮未获取（{n['error']}），需人工核查近 1 年立案/司法冻结公告。")
    else:
        cov = f"覆盖至 {n['oldest_date']}" if n["oldest_date"] else "近 1 年无公告"
        out.append(f"- **公告扫雷**：共扫描 {n['scanned_count']} 条（{cov}）— 红灯 **{len(n['red_flags'])}** 条 / 黄灯 **{len(n['yellow_flags'])}** 条。")
        for r in n["red_flags"][:6]:
            out.append(f"  - 🔴 `{r['date']}` [{r['category']}] {r['title']}")
        for y in n["yellow_flags"][:6]:
            out.append(f"  - 🟡 `{y['date']}` [{y['category']}] {y['title']}")
    out.append(f"- **股权质押**：{d['pledge']['summary']}")
    if d["pledge"].get("needs_manual_check"):
        out.append("  - 需人工复核控股股东单人质押比例是否 ≤ 50%。")
    out.append(f"- **限售解禁**：{d['unlock']['summary']}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="A 股公告、质押与限售解禁扫雷")
    ap.add_argument("code", help="6 位代码或 thscode，如 300660 / 920593.BJ")
    ap.add_argument("--as-of", help="截止日期 YYYY-MM-DD（默认今日）")
    ap.add_argument("--days", type=int, default=365, help="回溯公告自然日（默认 365）")
    ap.add_argument("--fallback", action="store_true", help="跳过同花顺主源，强制使用巨潮官方备胎")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        res = scan(args.code, as_of=args.as_of, days=args.days, force_fallback=args.fallback)
    except Exception as e:
        print(f"扫描失败：{e}", file=sys.stderr)
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else to_md(res))
    if not res["notices"]["ok"]:
        return 2
    return 1 if res["has_red_flag"] else 0


if __name__ == "__main__":
    sys.exit(main())
