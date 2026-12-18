---
name: stock-workflow
description: >-
  股票与金融投研唯一入口。覆盖：(1) A股/港股/美股个股分析与持仓复盘（按 A+B 策略、269 买法、三条硬指标输出标准三模块，规则成文版见 references/discipline.md，个股必跑 scripts/precheck.py 买前体检）；(2) 盘中 1 分钟分时量能与做 T；(3) A 股全市场相似走势选股与本地 DuckDB 扫描；(4) 龙虎榜、涨跌停/连板情绪、热榜、异动解读、筹码分布、宏观数据与可转债；(5) Serenity 产业链瓶颈深度投研、多空论证与 Thesis 证伪；(6) 可选接入东方财富妙想与 5 日时序辅助预测。
---

# Stock Workflow（单一入口股票投研工作流）

本 skill 设计为**唯一对外暴露的股票 Skill 入口**。所有底层数据与研究能力已收口为内部后端（`REFERENCE.md` 或全局 CLI），由本入口按需调度，避免多个股票 Skill 互相抢触发与浪费上下文。

> 本技能仅用于数据整理与投研辅助，不构成任何投资建议或收益承诺。

---

## 一、内部后端能力总表（按需调用，禁止整篇灌入上下文）

| 角色 | 后端 / CLI | 参考文档或入口 | 适用场景与注意 |
| :--- | :--- | :--- | :--- |
| **A 股主数据源 + 全市场库（强烈推荐）** | `hithink-finance`（同花顺官方 CLI + 本地 DuckDB） | 全局安装 `@hithink-tech/hithink-finance-cli` 后通过 `hithink-finance --help` / `schema` 查看 | **A 股首选**：查名、盘中快照、前复权日 K、估值、财务指标（须传 `--report`）、龙虎榜、涨跌停/连板、热榜、异动解读；`data init` 初始化本地 10 年全市场 DuckDB（视图 `v_daily_qfq`）可秒扫全 A 股。**注意**：`volume` 单位为**股**（换算“手”除以 100）；引用须署名「数据由同花顺金融数据 API 提供」 |
| **买前体检（必跑，已内置）** | `scripts/precheck.py` | `references/discipline.md`（A+B / 269 / 三条硬指标成文版） | A 股个股：利润来源拆解（主业 vs 非主业）、三条硬指标、269 不买信号，并附温斯坦阶段参考。`python3 ~/.agents/skills/stock-workflow/scripts/precheck.py <6位代码>`，退出码 `0`=硬指标通过且今日无不买信号 / `1`=硬指标未通过 / `2`=取数失败或不适用（ETF、次新、三表报告期对不上）/ `3`=硬指标通过但今日命中 269 不买信号；只管 B 仓买入，A 仓底仓与 ETF 未通过不是卖出依据 |
| **温斯坦四阶段扫描（已内置）** | `scripts/market_stage.py` | 纯标准库 + 同花顺 CLI / 本地 DuckDB | 约 5 秒扫完四大宽基指数 + 全 A 股宽度 + 同花顺 90 个二级行业（筑底 S1 / 上升 S2 / 滞涨 S3 / 下跌 S4），支持 `--stock <代码>` 与 `--as-of YYYY-MM-DD` 历史回放；仅作周期锚点，不单独当买卖信号 |
| **持仓跨期体检跟踪（已内置）** | `scripts/track_position.py` | 纯标准库 + 同花顺 CLI | 按固定 9 维度记录持仓快照（存于 `~/.agents/stock-workflow-data/tracking/`），自动输出较上期 `↑/↓/→` 变化与绿/黄/红/灰状态，核查基本面卖出红线；支持 `check` / `replay --dates ...` / `history` / `list` |
| **报告防编数校验（已内置）** | `scripts/verify_report.py` | 纯标准库 | 对照本轮 `precheck.py --json` 等工具输出核验报告中的事实数字溯源、拦截已被回测否定的旧止损建议与提示注入 |
| **A 股能力补全 + 零鉴权备胎（已内置）** | `a-stock-data`（16 层 / 37 源） | `~/.agents/skills/a-stock-data/REFERENCE.md` | 补齐同花顺公开 API 端内锁定的能力：**筹码分布、融资融券、大宗、可转债、ETF 期权、统计局宏观（CPI/PPI/GDP/M2/Shibor）、逐笔与多源免 Key 备胎**。**注意**：文件约 546KB，**严禁整篇读取**，只按目录/关键词定向检索目标小节 |
| **产业链瓶颈深度投研（已内置）** | `serenity-skill` | `~/.agents/skills/serenity-skill/REFERENCE.md` | **中长线买前研究**：行业/主题扫描、供应链瓶颈定位、公司逻辑证伪与同行对比（Serenity 找逻辑，`stock-workflow` 控买点与仓位） |
| **盘中分时量能与持仓（已内置）** | `a-stock-analysis`（新浪分时） | `~/.agents/skills/a-stock-analysis/REFERENCE.md` | **做 T / 盘中 1 分钟量能分布**（早尾盘放量占比、TOP10 放量分钟、本地持仓盈亏）：`uv run ~/.agents/skills/a-stock-analysis/scripts/analyze.py <6位代码> --minute` |
| **可选扩展：港美股与研报/自选** | `mx-data` / `mx-search` / `mx-select-stock` / `mx-selfselect` | 按需自行安装（需 `MX_APIKEY`） | 港美股行情/估值/财报、个股主力资金净流入（超大单/大单）、权威公告/研报深搜（含 PDF）、自然语言条件选股、东财自选同步；未安装时港股改用腾讯接口 `hk<5位代码>` + `web_search` |
| **可选扩展：热点与 5 日预测** | `alphaear-news` / `alphaear-predictor` | 按需自行安装 | `alphaear-news` 用于大盘热点趋势；`alphaear-predictor`（单票短期价格预测可靠性低）**默认不跑，不作为任何买卖依据，仅用户明确点名时才跑**；未安装时对应项标注「未安装，已跳过」 |

---

## 二、轻量路由与意图分类

每次收到股票相关消息，先判定任务类型（不混用）：

1. **运维 / 排错 / 元问题**（日志、报错、安装配置）：直接排查回答，不跑个股分析流程。
2. **单票快查**（只要实时价格/涨跌幅）：A 股直接用 `hithink-finance market snapshot`（未装则用 `a-stock-analysis`）；分时量能用 `a-stock-analysis`；港美股用 `mx-data` 或腾讯港股接口，不走完整三模块。
3. **承接追问**（不带新股票名，只追问做 T / 仓位 / 支撑压力 / 中长线逻辑 / 为什么观望）：沿用本会话已输出的该股结论，只补增量数据与逻辑，不重跑完整三模块。
4. **新的个股分析 / 再分析 / 重跑**（带股票名或代码要求“看下 / 分析 / 按股票工作流跑 / 再分析 / 重跑”）：视为独立新任务，忽略旧轮摘要或历史报错，禁止说“你之前问过 / 结论不变”，必须真跑实时/最新数据并按固定三模块完整输出。
5. **相似走势选股**（“相似走势选股 / 找走势相近的股票 / 按某段走势筛股票”）：进入第七节全市场 DuckDB 相似走势子流程。
6. **深度研究 / 行业扫描 / 公司逻辑挑战**（“产业链瓶颈 / 行业扫描 / 能不能拿中长线 / 多空对比”）：进入第八节研究补充框架，并按需读取 `~/.agents/skills/serenity-skill/REFERENCE.md`。
7. **大盘与行业四阶段全景**（“大盘阶段 / 板块阶段 / 温斯坦阶段 / 市场处于什么周期”）：运行 `python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py`（单票加 `--stock <代码>`），进入第十节。
8. **持仓跨期体检跟踪**（“持仓体检 / 跟踪持仓 / 看看相比上期变没变坏”）：运行 `python3 ~/.agents/skills/stock-workflow/scripts/track_position.py check <代码>`（历史回放用 `replay --dates ...`），进入第十节。

---

## 三、默认数据采集顺序（新的个股分析任务）

### A 股路径（首选）
0. **单票消歧**（确认唯一代码与简称前禁止写正文）：
   ```bash
   hithink-finance symbol search --q <名称或代码> --limit 5 --format json
   ```
   （若本机未装 `hithink-finance`，改用 `a-stock-analysis` 或 `a-stock-data` 对应源确认名称与代码。）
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
   - 若同花顺未安装 / 限流（429）或异常：降级走 `a-stock-data` 对应免 Key 源（如腾讯前复权日 K），并注明降级来源。
1.5 **买前体检（必跑，A 股个股）**：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/precheck.py <6位代码>
   ```
   - 输出原样作为第 7 项「财务概览 / 估值线索」与第 11 项「操作建议」的依据；「利润从哪来」里的 🔴/🟠 提示必须写进正文，不能只报净利增速。
   - 脚本标「需人工核对」的项（质押/立案冻结、题材脉冲、次日解禁或财报）要补查或明写未查。
2. **个股资讯与市场热点**：优先同花顺异动/公告 + `web_search`（窄查询“名称 + 代码”，过滤无关公司；已装 `mx-search` 可深搜一手公告/研报；已装 `alphaear-news` 可跑 `unified-trends --sources wallstreetcn cls`）。只拿到泛财经站/股吧摘要时标明“二手资讯线索”。
3. **5 日辅助预测（`alphaear-predictor`，仅用户点名且本机已安装时才跑）**：
   - 交易日盘中/盘后统一传当天 `--end-date <今天>` 并可附 `--news-text "<核心公告摘要>"`；必须检查预测日期是否命中周末或法定休市日。

### 港股 / 美股路径
- 若已安装 `mx-data` / `mx-search`：优先用于行情、市值、估值、财报与公告研报；
- 未安装时：港股历史前复权日 K 可走腾讯港股接口（`hk<5位补零代码>`），结合 `web_search` 核查交易所一手业绩/公告。

### 通用硬规则
- 禁止把原始 JSON 或大段终端报错堆栈灌进最终正文；失败只写「本轮未成功获取」与简短真实原因。
- 禁止优先用 `web_fetch` 硬抓东方财富/新浪/同花顺网页正文充当主数据路径。
- **防编数硬规则**：所有财务、估值、行情数字必须直接来自本轮工具输出；未取到或无新数据的维度一律写「本期无增量」，严禁凭记忆或常识补数、不得把上季财报混充本期。重要个股报告可用 `scripts/verify_report.py --evidence <证据json> --report <报告md>` 复核数字溯源与纪律红线。

---

## 四、默认交易原则与技术分析分层

- **4 层结构（不混为一谈）**：
  1. **仓位框架**：`A+B 策略`（风控底盘，不是选股术）
  2. **执行纪律**：`269 买法`（行为纠偏，核心是先防追高、再谈收益）
  3. **交易过滤器**：`三条硬指标`
  4. **辅助工具**：K 线 / 蜡烛图、均线、支撑压力、量价关系、黄金分割（仅辅助确认，不能单独作为买入理由；解释 K 线按 **位置 → 量能 → 形态** 顺序）
- 仓位管理与方向判断同等重要；用户情绪明显激动时先做风险约束。
- **规则的数字口径只看 `references/discipline.md`**（A+B 仓位上限、2/6/9 成加仓条件、不买信号、三条硬指标阈值；卖出规则当前只允许“基本面变坏就卖”），不要凭印象自创阈值。
- **给任何买入建议前先核对个人账户状态**（见 `references/discipline.md` 第四节）：若用户维护了个人账户执行清单，账户清单优先于本 skill；B 仓未开放期间，个股结论只能是“观察 / 回避”。
- **A 仓里的 ETF / 底仓不套 269 和三条硬指标**，只按个人账户执行清单的日期与价格规则，不用均线信号建议提前、推迟或取消。
- **卖出规则已被回测否定**（`references/discipline.md` 第二节、第五节）：操作建议里不得给 -10% 止损、60 日时间止损等卖点，也不得自编未测试的卖法；只写「基本面变坏就卖（主业营业利润或经营现金流转负、立案冻结）」并注明「卖出规则待回测」。
- 回测显示两套个股规则都没有稳定跑赢红利 ETF（510880）。给个股建议时，要同时说明同等资金买红利 ETF 的选择。
- 「主力资金净流入」只作第 8 项线索，不参与买不买的判断（口径是数据商估算，各源常矛盾）。

---

## 五、固定输出骨架与收口自检（完整个股分析）

除非用户明确要求“简版 / 一句话 / 只给结论”，否则完整个股分析必须严格按下面三段骨架输出：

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
10. 关键位（支撑 / 压力 / 失效位）
11. 操作建议（逐条对照 precheck.py 的三条硬指标与 269 不买信号，再套账户 B 仓限制；卖出只写基本面变坏条件；仓位合并在此项）
12. 一句话结论

扩展数据模块
- 市场热点与板块共振：[✅ / 跳过] ...
- 个股资讯补充：[✅ / 无足够相关结果] ...
- 最近 5-8 个交易日价格表（Markdown 表格：日期、开盘、最高、最低、收盘、成交量[注明手/股]、涨跌幅；注明数据源）
- 辅助预测（默认不跑，此行写「未运行（仅用户点名时运行）」；用户点名且已装 `alphaear-predictor` 时才输出，并附「以下预测内容由 alphaear-predictor 生成,仅供参考,不构成投资建议，也不参与操作建议。」）

综合判断
- 明确写：主操作建议以 `标准纪律模块` 为准
```

### 话术与收口硬规则
- **克制表述**：资金与反转判断优先用「更像 / 偏向 / 有迹象 / 从当前量价看 / 这更像是推断」，避免写死「主力吸筹 / 机构抢筹 / 已经反转 / 趋势完全确立」。
- **禁止工程化废话**：正文末尾不要加「本轮执行状态总结 / 耗时对比 / 检查清单确认」等无关小节。
- **逻辑自洽**：前文若写某源失败或降级，后文严禁再写「全源成功 / 100% 完整」。
- **品牌署名**：凡采用同花顺数据，在结果附近注明「数据由同花顺金融数据 API 提供」。

---

## 六、做 T 子流程

触发词：`做T / 盘前 / 盘中 / 盘后 / 复盘今天的T`。
先用 `a-stock-analysis` 查盘中分时量能 + 同花顺查关键位，按 4 阶段输出：
1. **盘前**：适不适合做 T、关键位、计划区间、最大 T 仓；
2. **盘中**：价格是否到位、分时量能是否支持、支撑/压力附近有无止跌或滞涨迹象；
3. **盘后**：复盘今天做 T 是否打乱节奏；
4. **总结**：该股后续是否适合继续做 T。
- 原则：做 T 是围绕底仓降成本，单边趋势或看不懂时默认少做/不做。

---

## 七、相似走势选股子流程（全市场本地 DuckDB）

触发词：`相似走势选股 / 找走势相近的股票 / 按某段走势筛股票 / 以某只股票为样本筛相似票`。

### 4 维默认相似度口径
1. 涨跌幅路径（第一权重，每日 `change_pct` 序列相关性）
2. 振幅路径（每日 `(high - low) / prev_close` 相关性）
3. 量能变化（相对 20 日均量比序列相关性）
4. 均线结构（末端收盘价相对 `MA5 / MA10 / MA20` 偏离结构接近度）

### 执行步骤
1. 检查本地全市场库时效（若滞后超过 1 个交易日先跑 `hithink-finance data sync --format json`；首次使用先运行 `hithink-finance data init --format json`）：
   - 前复权视图：`v_daily_qfq`（字段：`thscode, date, open, high, low, close, volume, amount`，覆盖全 A 股 10 年日 K）
2. 确定样本股/区间与候选池（`A 股全市场` 直接扫 `v_daily_qfq`；限定板块则先用 `hithink-finance index constituents` 过滤 `thscode`）。
3. 通过只读 SQL（`hithink-finance db query`）秒级算出全市场 Top 10；因本地 `v_symbol.name` 为 `null`，算出 Top 10 后用一次 `hithink-finance valuation snapshot --thscodes <10个代码> --format json` 批量补齐中文简称与 PE/PB。
4. **硬规则**：相似走势 ≠ 可买！必须对 Top 10 逐只跑 `scripts/precheck.py` 做第二层 `A+B / 269 / 三条硬指标` 过滤，最终分档输出：`可买` / `值得观察` / `回避`（注明数据由同花顺金融数据 API 本地库提供及扫描家数）。

---

## 八、研究型补充框架（中长线 / 逻辑深挖）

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

## 九、模型分工与重复请求纪律

- **二次审查口令**（如用户点名用另一模型做二次审查）：先完整跑完本工作流数据与三模块，再由强推理模型专门承担 bear case、thesis breaker、逻辑挑错与交易建议收口；不得跳过前置采集直接裸分析。
- **重复要求规则**：用户连续重复同一请求时，默认理解为强调“严格按最新规则重跑”，不得反问、抱怨或用“结论不变”敷衍；休市日注明「本次复核基于最近一个交易日收盘数据」。

---

## 十、温斯坦四阶段扫描与持仓跨期跟踪子流程

1. **大盘 / 90 行业温斯坦四阶段扫描**：
   ```bash
   python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py              # 大盘 4 指数 + 全 A 宽度 + 90 行业
   python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py --stock 600519  # 单票 + 所属行业 + 沪深300
   ```
   - 阶段结果只作为第 2 项「当前阶段」和大盘周期底色的客观锚点，**不单独作为买卖依据**，也不替代 `references/discipline.md` 和个人账户执行清单。
   - **A 仓底仓和 ETF 不看阶段**：不得因为指数、行业或个股处于 Stage 4 就建议暂停、推迟、提前分批买入，或卖出底仓；也不得据此建议把一种 ETF 换成另一种。
   - 「三条硬指标 + 只选 Stage 2」属于事后发现的待验证假设，**不得写进操作建议或当成买入条件**。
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
