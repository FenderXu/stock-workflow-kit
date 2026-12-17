---
name: stock-workflow
description: >-
  股票与金融投研唯一入口。覆盖：(1) A股/港股/美股个股分析与持仓复盘（标准纪律三模块，防追高与仓位风控）；(2) 盘中 1 分钟分时量能与做 T；(3) A 股全市场相似走势选股与本地 DuckDB 扫描；(4) 龙虎榜、涨跌停/连板情绪、热榜、异动解读、筹码分布、宏观数据与可转债；(5) Serenity 产业链瓶颈深度投研、多空论证与 Thesis 证伪；(6) 可选接入东方财富妙想与 5 日时序预测扩展。
---

# Stock Workflow（单一入口股票投研工作流）

本 skill 设计为**唯一对外暴露的股票 Skill 入口**。所有底层数据与研究能力已收口为内部后端（`REFERENCE.md` 或全局 CLI），由本入口按需调度，避免多个股票 Skill 互相抢触发与浪费上下文。

> 本技能仅用于数据整理与投研辅助，不构成任何投资建议或收益承诺。

---

## 一、内部后端能力总表（按需调用，禁止整篇灌入上下文）

| 角色 | 后端 / CLI | 参考文档或安装方式 | 适用场景与注意 |
| :--- | :--- | :--- | :--- |
| **A 股主数据源 + 全市场库（强烈推荐）** | `hithink-finance`（同花顺官方 CLI + 本地 DuckDB） | 全局安装 `@hithink-tech/hithink-finance-cli` 后通过 `hithink-finance --help` / `schema` 查看 | **A 股首选**：查名、盘中快照、前复权日 K、估值、财务指标（须传 `--report`）、龙虎榜、涨跌停/连板、热榜、异动解读；`data init` 初始化本地 10 年全市场 DuckDB（视图 `v_daily_qfq`）可秒扫全 A 股。**注意**：`volume` 单位为**股**（换算“手”除以 100）；引用须署名「数据由同花顺金融数据 API 提供」 |
| **A 股能力补全 + 零鉴权备胎（已内置）** | `a-stock-data`（16 层 / 37 源） | `~/.agents/skills/a-stock-data/REFERENCE.md` | 补齐同花顺公开 API 端内锁定的能力：**筹码分布、融资融券、大宗、可转债、ETF 期权、统计局宏观（CPI/PPI/GDP/M2/Shibor）、逐笔与多源免 Key 备胎**。**注意**：文件约 546KB，**严禁整篇读取**，只按目录/关键词定向检索目标小节 |
| **产业链瓶颈深度投研（已内置）** | `serenity-skill` | `~/.agents/skills/serenity-skill/REFERENCE.md` | **中长线买前研究**：行业/主题扫描、供应链瓶颈定位、公司逻辑证伪与同行对比（Serenity 找大逻辑，`stock-workflow` 控买点与仓位） |
| **盘中分时量能与持仓（已内置）** | `a-stock-analysis`（新浪分时） | `~/.agents/skills/a-stock-analysis/REFERENCE.md` | **做 T / 盘中 1 分钟量能分布**（早尾盘放量占比、TOP10 放量分钟、本地持仓盈亏）：`uv run ~/.agents/skills/a-stock-analysis/scripts/analyze.py <6位代码> --minute` |
| **可选扩展：港美股与研报/自选** | `mx-data` / `mx-search` / `mx-select-stock` / `mx-selfselect` | 按需自行安装（需 `MX_APIKEY`） | 港美股行情/财报、主力资金净流入、公告研报深搜、自然语言选股与东财自选；未安装时港股改用腾讯接口 `hk<5位代码>` + `web_search` |
| **可选扩展：热点与 5 日预测** | `alphaear-news` / `alphaear-predictor` | 按需自行安装 | 大盘热点趋势与 Kronos 5 日时序预测；未安装时扩展模块对应项标注「未安装，已跳过」，不影响主分析 |

---

## 二、轻量路由与意图分类

每次收到股票相关消息，先判定任务类型（不混用）：

1. **运维 / 排错 / 元问题**（日志、报错、安装配置）：直接排查回答，不跑个股分析流程。
2. **单票快查**（只要实时价格/涨跌幅）：A 股直接用 `hithink-finance market snapshot`（未装则用 `a-stock-analysis`）；分时量能用 `a-stock-analysis`；港股用腾讯港股接口或 `mx-data`。
3. **承接追问**（不带新股票名，只追问做 T / 仓位 / 支撑压力 / 中长线值不值得拿）：沿用本会话已输出的该股结论，只补增量数据与逻辑，不重跑完整模板。
4. **新的个股分析 / 再分析 / 重跑**：视为独立新任务，忽略旧轮摘要或历史报错，必须真跑实时/最新数据并按固定模板完整输出。
5. **相似走势选股**（“相似走势选股 / 找走势相近的股票 / 按某段走势筛股票”）：进入第六节全市场 DuckDB 相似走势子流程。
6. **深度研究 / 行业扫描 / 公司逻辑挑战**（“产业链瓶颈 / 行业怎么看 / 中长线多空对比”）：进入第七节研究补充框架，并按需读取 `~/.agents/skills/serenity-skill/REFERENCE.md`。

---

## 三、默认数据采集顺序（新的个股分析任务）

### A 股路径
0. **单票消歧**（确认唯一代码与简称前禁止写正文）：
   ```bash
   hithink-finance symbol search --q <名称或代码> --limit 5 --format json
   ```
   （若本机未装 `hithink-finance`，改用 `a-stock-analysis` 或 `a-stock-data` 对应源确认名称与代码。）
1. **行情、前复权日 K（近 60 交易日）、估值、财报与短线情绪**：
   ```bash
   hithink-finance market snapshot --thscodes <thscode> --format json
   hithink-finance market history --thscode <thscode> --start-ms <ms> --end-ms <ms> --adjust forward --format json
   hithink-finance valuation snapshot --thscodes <thscode> --format json
   hithink-finance financials indicators --thscode <thscode> --report <最新报告期如2026-3> --format json
   hithink-finance special anomaly-stock --thscodes <thscode> --format json
   ```
   - **盘中分时量能补采**：`uv run ~/.agents/skills/a-stock-analysis/scripts/analyze.py <6位代码> --minute`
   - **主力资金流向**：同花顺公开 API 为端内专用；若装有 `mx-data` 可查，或定向查阅 `a-stock-data/REFERENCE.md` 资金流备胎；拿不到时明写缺口，**禁止用成交量或龙虎榜冒充主力净流入**。
   - **同花顺未安装 / 限流降级**：定向查阅 `~/.agents/skills/a-stock-data/REFERENCE.md` 对应免 Key 端点（如腾讯前复权日 K）补齐，并注明实际数据源。
2. **个股资讯与市场热点**：优先同花顺异动/公告 + `web_search`（窄查询“股票名称 + 代码”，过滤无关公司，优先交易所/公司一手公告；泛财经站摘要须标“二手资讯线索”）。
3. **可选扩展（若本机已安装）**：
   - 大盘热点：`alphaear-news`（`unified-trends --sources wallstreetcn cls`）
   - 5 日预测：`alphaear-predictor`（交易日盘中/盘后统一传当天 `--end-date <今天>` 并附 `--news-text "<核心公告摘要>"`；必须核对周末/法定休市日）。

### 港股 / 美股路径
- 若已安装 `mx-data` / `mx-search`：优先用于行情、市值、估值、财报与公告研报；
- 未安装时：港股日 K 可走腾讯港股前复权接口（`hk<5位补零代码>`），结合 `web_search` 核查港交所披露易一手业绩/公告。

### 通用数据纪律
- 禁止把原始 JSON 或大段终端报错贴进最终正文；失败只写「本轮未成功获取」与简短真实原因。
- 拿不到的数据直说「没拿到」，推断与事实分开写，绝不捏造财务、资金、公告或主力数据。

---

## 四、默认交易纪律与技术分析分层

默认采用 4 层分析框架（使用者可替换为自己的个人策略规则）：
1. **仓位框架**：`A+B 分仓策略`（A 仓偏稳健中线底仓/风控底盘，B 仓偏轻仓波段/赔率试错）
2. **执行纪律**：`269 防追高买法`（先防追高，再谈收益，按关键位分批执行）
3. **交易过滤器**：`三条硬指标`（趋势位置、量价配合、风控盈亏比缺一不重仓）
4. **辅助工具**：K 线形态、均线、支撑/压力、量价关系（仅作辅助确认，解释 K 线遵循 **位置 → 量能 → 形态** 顺序）

---

## 五、固定输出骨架与话术约束（完整个股分析）

除非用户明确要求“简版 / 一句话”，完整个股分析按以下三段骨架输出：

```markdown
标准纪律模块
1. 股票分类
2. 当前阶段
3. 基本面 / 主线标签
4. 历史K线趋势判断（叙述式判断与均线，不贴完整OHLCV表）
5. 当前K线判断（位置 -> 量能 -> 形态）
6. 量能判断
7. 财务概览 / 估值线索
8. 资金 / 主力动向线索
9. 公告 / 新闻 / 题材催化
10. 关键位（支撑 / 压力 / 失效位）
11. 操作建议（回到仓位框架与防追高纪律）
12. 一句话结论

扩展数据模块
- 市场热点与板块共振：[✅ / 跳过] ...
- 个股资讯补充：[✅ / 无足够相关结果] ...
- 最近 5-8 个交易日价格表（Markdown 表格：日期、开盘、最高、最低、收盘、成交量[注明手/股]、涨跌幅；注明数据源）
- 辅助预测（仅已安装 `alphaear-predictor` 时输出，否则注明未安装；输出时必附「以下预测内容由 alphaear-predictor 生成,仅供参考,不构成投资建议。」）

综合判断
- 明确写：主操作建议以 `标准纪律模块` 为准
```

### 话术与收口硬规则
- **克制表述**：资金与反转判断优先用「更像 / 偏向 / 有迹象 / 从当前量价看 / 这更像是推断」，避免武断写成「主力吸筹 / 机构抢筹 / 已经反转」。
- **品牌署名**：凡采用同花顺数据，须注明「数据由同花顺金融数据 API 提供」。
- **干净收口**：正文末尾不堆砌「本轮执行耗时 / 内部流程总结」等工程废话。

---

## 六、做 T 子流程

触发词：`做T / 盘前 / 盘中 / 盘后 / 复盘今天的T`。
用 `a-stock-analysis` 查盘中 1 分钟分时量能 + 同花顺/日 K 查关键位，按 4 阶段输出：
1. **盘前**：适不适合做 T、关键位、计划区间、最大 T 仓；
2. **盘中**：价格是否到位、分时量能是否支持、支撑/压力附近有无止跌或滞涨迹象；
3. **盘后**：复盘今天做 T 是否打乱节奏；
4. **总结**：该股后续是否适合继续做 T。
- 原则：做 T 是围绕底仓降成本，单边趋势或看不懂时默认少做/不做。

---

## 七、相似走势选股子流程（全市场本地 DuckDB）

触发词：`相似走势选股 / 找走势相近的股票 / 按某段走势筛股票`。

### 4 维相似度口径
1. 涨跌幅路径（第一权重，每日 `change_pct` 相关性）
2. 振幅路径（每日 `(high - low) / prev_close` 相关性）
3. 量能变化（相对 20 日均量比相关性）
4. 均线结构（末端收盘相对 `MA5 / MA10 / MA20` 偏离接近度）

### 执行步骤
1. 检查同花顺本地全市场库时效（若未初始化先引导运行 `hithink-finance data init --format json`；若滞后超过 1 个交易日先跑 `hithink-finance data sync --format json`）。
2. 通过只读 SQL（`hithink-finance db query`）扫描前复权视图 `v_daily_qfq`（字段：`thscode, date, open, high, low, close, volume, amount`，覆盖全 A 股 10 年日 K），秒级算出全市场 Top 10；因本地 `v_symbol.name` 为 `null`，算出 Top 10 后调一次 `hithink-finance valuation snapshot --thscodes <10个代码> --format json` 批量补齐中文简称与 PE/PB。
3. **硬规则**：相似走势 ≠ 可买！必须对 Top 10 做第二层纪律过滤，分档输出 `可买` / `值得观察` / `回避`，并注明扫描覆盖家数与数据来源。

---

## 八、研究型补充框架（中长线 / 逻辑深挖）

当用户问“能不能拿中长线 / 行业怎么看 / 为什么 / 多空对比”时，补充 Thesis 框架；涉及科技/先进制造或产业链格局时按需读取 `~/.agents/skills/serenity-skill/REFERENCE.md`：

```markdown
研究补充
- 核心 thesis：（thesis 与市场 narrative 分开写）
- Bull case：
- Bear case：
- Thesis breaker：（明确逻辑证伪与退出条件）
- 未来跟踪指标：
```

数据不足以支撑判断时，明确写「当前只能形成观察假设，不能形成可执行 thesis」。
