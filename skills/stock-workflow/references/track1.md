# 轨道一：基本面质量 / 估值趋势（细则）

> 由 SKILL.md 路由进入后按需读取本文件对应小节，不要整篇灌入上下文。硬规则以 SKILL.md 第三节为准。

## 一、数据采集顺序（个股完整分析）

### A 股路径（首选）
0. **单票消歧**（拿不到唯一名称前禁止写正文）：
   ```bash
   hithink-finance symbol search --q <名称或代码> --limit 5 --format json
   ```
1. **行情、前复权日 K（近 60 交易日）、估值、财报与特色情绪（同花顺主源）**：
   ```bash
   hithink-finance market snapshot --thscodes <thscode> --format json
   hithink-finance market history --thscode <thscode> --start-ms <ms> --end-ms <ms> --adjust forward --format json
   hithink-finance valuation snapshot --thscodes <thscode> --format json
   hithink-finance financials indicators --thscode <thscode> --report <最新报告期如2026-3> --format json
   hithink-finance special anomaly-stock --thscodes <thscode> --format json
   ```
   - 盘中分时量能补采：`uv run ~/.agents/skills/a-stock-analysis/scripts/analyze.py <6位代码> --minute`
   - 主力资金流向（同花顺公开 API 端内专用不提供）：按需查 `mx-data` 或 `a-stock-data` 资金流备胎；未查则明写缺口，**禁止用成交量或龙虎榜冒充主力净流入**。
   - 若同花顺限流（429）或异常（5003）：降级走 `a-stock-data` 对应免 Key 源（如腾讯前复权日 K），并注明降级来源。
1.5 **买前体检（必跑，个股）**：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/precheck.py <6位代码>
   ```
   - 输出原样作为第 7 项「财务概览 / 估值线索」与第 11 项「操作建议」的依据；「利润从哪来」里的 🔴/🟠 提示与第四节「公告、质押与解禁扫描」的 🔴/🟡 提示必须写进正文，不能只报净利增速。
   - 立案/处罚/司法冻结/临近限售解禁已由 `scripts/risk_scan.py` 自动扫描；若脚本标「需人工核对」（如总质押偏高/北交所缺表需核控股股东单人占比、题材脉冲、次日财报披露）须补查或明写未查。
2. **大盘热点（`alphaear-news`）**：
   ```bash
   cd ~/.agents/skills/alphaear-news && .venv/bin/python3 run_news.py unified-trends --sources wallstreetcn cls 2>&1 | head -40
   ```
3. **个股资讯补充**：优先同花顺异动/公告 + `web_search`（窄查询“名称 + 代码”，过滤无关公司；深搜一手公告/研报按需用 `mx-search`）。只拿到泛财经站/股吧摘要时标明“二手资讯线索”。
4. **5 日辅助预测（`alphaear-predictor`，仅用户点名时才跑）**：
   ```bash
   cd ~/.agents/skills/alphaear-predictor && .venv/bin/python3 run_predictor.py --ticker <代码> --start-date <约3个月前> --end-date <今天YYYY-MM-DD> --lookback 60 --pred-len 5 --news-text "<核心公告或催化摘要>"
   ```
   - 必须检查预测日期是否命中周末、中国 A 股法定休市日或港股半日市，命中须在表格备注标注。

### 港股 / 美股路径
- 行情、市值、估值、财报与公告研报：优先 `~/.agents/skills/mx-data/mx_data` + `~/.agents/skills/mx-search/mx_search`；港股历史前复权日 K 辅以腾讯港股接口 `hk<5位代码>`；用户点名时 5 日预测走 `alphaear-predictor --ticker <如2589.HK>`；同样保留 `alphaear-news` 与 `web_search`。

### 通用硬规则
- 禁止把原始 JSON 或大段终端报错堆栈灌进最终正文；失败只写“本轮未成功获取”与简短真实原因。
- 禁止优先用 `web_fetch` 硬抓东方财富/新浪/同花顺网页正文充当主数据路径。
- **防编数硬规则**：所有财务、估值、行情数字必须直接来自本轮工具输出；未取到或无新数据的维度一律写「本期无增量」，严禁凭记忆或常识补数、不得把上季财报混充本期。重要个股报告可用 `scripts/verify_report.py --evidence <证据json> --report <报告md>` 复核数字溯源与纪律红线。

---

## 二、输出骨架与收口自检（完整个股分析）

除非用户明确要求“简版 / 一句话 / 只给结论”，否则完整个股分析必须严格按下面三段骨架输出，缺段即算结构失败：

```markdown
标准纪律模块
1. 股票分类
2. 当前阶段
3. 基本面 / 主线标签
4. 历史K线趋势判断（叙述式判断与均线，不贴完整OHLCV表）
5. 当前K线判断（位置 -> 量能 -> 形态）
6. 量能判断
7. 财务概览 / 估值线索（必含 precheck.py 的「利润从哪来」）
8. 资金 / 主力动向线索（仅线索）
9. 公告 / 新闻 / 题材催化
10. 关键位（支撑 / 压力 / 失效位，可附 `precheck.py` 输出的近 60 日密集成交区上下沿作客观锚点，**仅观察，不写破位止损/清仓**）
11. 操作建议（逐条对照 precheck.py 的三条硬指标与 269 不买信号；卖出只写基本面变坏条件；仓位合并在此项）
12. 一句话结论

AlphaEar扩展模块
- alphaear-news：[✅ 成功 / ❌ 失败] ...
- 个股资讯补充：[✅ 成功 / 无足够相关结果] ...
- alphaear-stock：[✅ 成功（数据由同花顺金融数据 API 提供） / 降级成功 / ❌ 失败]
  （最近 5-8 个交易日 Markdown 价格表：日期、开盘、最高、最低、收盘、成交量[注明手/股]、涨跌幅）
- alphaear-predictor：默认不跑，此行写「未运行（仅用户点名时运行）」；用户点名时才给未来 5 个交易日预测表，并附：
  以下预测内容由 alphaear-predictor 生成,仅供参考,不构成投资建议，也不参与操作建议。

综合判断
- 明确写：主操作建议以 `标准纪律模块` 为准

个人适配提醒（仅当 profile.py 有输出时，原样附上）
```

### 话术与收口硬规则
- **克制表述**：资金与反转判断优先用「更像 / 偏向 / 有迹象 / 从当前量价看 / 这更像是推断」，避免写死「主力吸筹 / 机构抢筹 / 已经反转 / 趋势完全确立」。
- **禁止工程化废话**：正文末尾不要加「本轮执行状态总结 / 耗时对比 / 检查清单确认 / 数据时效性说明」等无关小节。
- **逻辑自洽**：前文若写某源失败或降级，后文严禁再写「全源成功 / 100% 完整」。
- **品牌署名**：凡采用同花顺数据，在结果附近注明「数据由同花顺金融数据 API 提供」。
- **导出规则（暂缓）**：默认不自动导出 Word/Excel；若用户明确要求导出，直接说明导出脚本未部署或按需临时生成，不承诺不存在的脚本。

---

## 三、做 T 子流程

触发词：`做T / 盘前 / 盘中 / 盘后 / 复盘今天的T`。
先用 `a-stock-analysis` 查盘中分时量能 + 同花顺查关键位，按 4 阶段输出：
1. **盘前**：适不适合做 T、关键位、计划区间、最大 T 仓；
2. **盘中**：价格是否到位、分时量能是否支持、支撑/压力附近有无止跌或滞涨迹象；
3. **盘后**：复盘今天做 T 是否打乱节奏；
4. **总结**：该股后续是否适合继续做 T。
- 原则：做 T 是围绕底仓降成本，单边趋势或看不懂时默认少做/不做。

---

## 四、相似走势选股子流程（全市场本地 DuckDB）

触发词：`相似走势选股 / 找走势相近的股票 / 按某段走势筛股票 / 以某只股票为样本筛相似票`。

### 4 维默认相似度口径
1. 涨跌幅路径（第一权重，每日 `change_pct` 序列相关性）
2. 振幅路径（每日 `(high - low) / prev_close` 相关性）
3. 量能变化（相对 20 日均量比序列相关性）
4. 均线结构（末端收盘价相对 `MA5 / MA10 / MA20` 偏离结构接近度）

### 执行步骤
1. 检查本地全市场库时效（若滞后超过 1 个交易日先跑 `hithink-finance data sync --format json`）：
   - 库路径：用 `hithink-finance data status` 查看（macOS 默认在 `~/Library/Application Support/hithink-finance/data/market.duckdb`）；所有查询都通过 `hithink-finance db query` / `db export`，不直接打开文件
   - 前复权视图：`v_daily_qfq`（字段：`thscode, date, open, high, low, close, volume, amount`，覆盖全 A 股 10 年日 K）
2. 确定样本股/区间与候选池（`A 股全市场` 直接扫 `v_daily_qfq`；限定板块则先用 `hithink-finance index constituents` 过滤 `thscode`）。
3. 通过只读 SQL（`hithink-finance db query`）秒级算出全市场 Top 10；因本地 `v_symbol.name` 为 `null`，算出 Top 10 后用一次 `hithink-finance valuation snapshot --thscodes <10个代码> --format json` 批量补齐中文简称与 PE/PB。
4. **硬规则**：相似走势 ≠ 可买！必须对 Top 10 逐只跑 `scripts/precheck.py` 做第二层 `A+B / 269 / 三条硬指标` 过滤，最终分档输出：`可买` / `值得观察` / `回避`（注明数据由同花顺金融数据 API 本地库提供及扫描家数）。

---

## 五、研究型补充框架（中长线 / 逻辑深挖）

当用户问“能不能拿中长线 / 行业怎么看 / 为什么 / 多空对比”时，补充 Thesis 框架，涉及科技/先进制造或产业链格局时先按需读取 `~/.agents/skills/serenity-skill/REFERENCE.md`：

```markdown
研究补充
- 核心 thesis：（thesis 与市场 narrative 分开写）
- Bull case：
- Bear case：
- Thesis breaker：（明确逻辑证伪与退出条件）
- 未来跟踪指标：
```

若数据不足以支撑投资逻辑，明确写「当前只能形成观察假设，不能形成可执行 thesis」。

---

## 六、温斯坦四阶段扫描、持仓跨期跟踪与报告校验

1. **大盘 / 90 行业温斯坦四阶段扫描**：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py            # 大盘 4 指数 + 全 A 宽度 + 90 行业
   python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py --stock 600519  # 单票 + 所属行业 + 沪深300
   ```
   - 阶段结果只作为第 2 项「当前阶段」和大盘周期底色的客观锚点，**不单独作为买卖依据**，也不替代 `references/discipline.md` 和使用者自己的持仓计划。
   - **A 仓底仓和 ETF 不看阶段**：不得因为指数、行业或个股处于 Stage 4 就建议暂停、推迟、提前分批买入，或卖出底仓；也不得据此建议把一种 ETF 换成另一种。
   - 「三条硬指标 + 只选 Stage 2」在 2019–2026 数据上表现更好，但这是在同一批数据上事后发现的，只算待验证假设，**不得写进操作建议或当成买入条件**。
2. **持仓跨期体检跟踪**（快照存 `~/.agents/stock-workflow-data/tracking/`，不污染 skill 目录）：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/track_position.py check <6位代码>
   python3 ~/.agents/skills/stock-workflow/scripts/track_position.py history <6位代码>
   python3 ~/.agents/skills/stock-workflow/scripts/track_position.py list
   ```
   - 专门用于定期复查已有持仓是否触发「基本面变坏」红线（主业营业利润转负、经营现金流转负、单季亏损、毛利率大幅下滑），输出客观 `↑/↓/→` 变化，不提供短线异动催单。
3. **报告防编数与纪律红线校验**：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/verify_report.py --evidence <证据json> --report <报告md> --check-structure
   ```
