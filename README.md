# Stock Workflow Kit（单一入口 AI 股票投研技能包）

一套面向 **Claude Code / Codex / Antigravity / OpenClaw** 等 AI Agent 的**单一入口**股票分析与量化研究 Skill 组合包。

只向 Agent 暴露 **1 个顶层入口 Skill（`stock-workflow`）**，其余底层能力全部收口为内部 `REFERENCE.md` 按需加载——既不浪费每次对话的系统提示词 Token，又避免多个股票 Skill 互相抢路由。

> **免责声明**：本项目及内置数据工具仅用于金融数据整理、个人投研辅助与技术交流，不构成任何投资建议或收益承诺。

---

## 核心能力架构

| 层级 | 模块 | 作用 | 是否需要 Key |
| :--- | :--- | :--- | :---: |
| **唯一入口 / 纪律大脑** | `stock-workflow`（含 `references/discipline.md` + 4 个纯标准库脚本） | 标准 12 项个股纪律分析、成文版 `A+B / 269 / 三条硬指标` 规则、买前体检（`precheck.py`）、温斯坦四阶段秒扫（`market_stage.py`）、持仓跨期体检跟踪（`track_position.py`）、报告防编数校验（`verify_report.py`）、做 T 子流程、全市场相似走势选股、多空 Thesis 研究框架 | 免 |
| **A 股主力数据 + 本地全市场库** | 同花顺官方 CLI (`@hithink-tech/hithink-finance-cli`) | 0.2s 级盘中快照、前复权日 K、估值、财报指标、涨跌停/连板、龙虎榜、异动解读 + **本地 10 年全 A 股 DuckDB（0.5 秒扫全市场相似走势）** | 同花顺账号 OAuth 免费登录 |
| **A 股能力补全 + 备胎（已内置）** | `a-stock-data`（16 层 / 37 源） | 补齐筹码分布、融资融券、大宗、可转债、ETF 期权、统计局宏观（CPI/PPI/GDP/M2/Shibor）及多源备胎 | 零鉴权 |
| **产业链瓶颈深度投研（已内置）** | `serenity-skill` | 行业扫描、供应链瓶颈定位、公司核心逻辑证伪与同行横向对比 | 零鉴权 |
| **盘中分时量能与持仓（已内置）** | `a-stock-analysis` | 新浪 1 分钟分时成交分布（早尾盘放量占比、放量 TOP10 分钟）与本地持仓盈亏分析 | 零鉴权 |
| **可选扩展** | 东方财富妙想 `mx-*` / `alphaear-predictor` | 港美股财报与研报深搜、主力资金净流入、本地 Kronos 5 日预测（未装时自动跳过，不影响主流程） | 可选 |

---

## 方式一：直接让你的 AI 助手帮你一键安装（最省事）

把下面这段话直接发给你的 **Claude Code / Codex / Antigravity / OpenClaw**（无需手动解压）：

```text
请帮我安装 https://github.com/FenderXu/stock-workflow-kit 里的股票 Skill：
1. 克隆该仓库到临时目录并运行 bash install.sh，将 skills/ 安装到 ~/.agents/skills/（确保对外只暴露 stock-workflow 这 1 个 SKILL.md，其余后端以 REFERENCE.md 存在）。
2. 检查我本机 Node.js 版本（需要 Node 22.13+ 或 24+）；如果满足，全局安装同花顺官方 CLI：
   npm install -g @hithink-tech/hithink-finance-cli
   并运行 hithink-finance skills remove --agent universal（保持股票 Skill 单一入口不重复暴露）。
3. 发起同花顺 OAuth 授权登录（hithink-finance auth login --method oauth --background --no-browser），把授权链接发给我扫码登录。
4. 我登录完成后，验证 hithink-finance symbol search --q 600519 --limit 1 --format json，并询问我是否需要顺便初始化全 A 股 10 年本地 DuckDB 库（hithink-finance data init --format json，约 175MB）。
```

---

## 方式二：手动 3 步安装

### 1. 安装 Skill 文件
```bash
bash install.sh
# 如你的客户端使用自定义技能目录，可指定目标目录：
# bash install.sh --target ~/.claude/skills
```

### 2. 安装同花顺官方 CLI 并登录（强烈推荐，需 Node 22.13+ 或 24+）
```bash
npm install -g @hithink-tech/hithink-finance-cli

# 取消同花顺独立 Skill 暴露，保持 stock-workflow 单一入口
hithink-finance skills remove --agent universal --format json

# 使用自己的同花顺账号浏览器 OAuth 授权登录
hithink-finance auth login --method oauth

# 验证连接
hithink-finance symbol search --q 600519 --limit 1 --format json
```

### 3. （可选）初始化全 A 股 10 年本地 DuckDB（支持 0.5 秒全市场相似走势选股）
```bash
# 首次全量下载约 175 MiB，耗时约 1-2 分钟
hithink-finance data init --format json

# 以后每个交易日盘后增量同步只需一行
hithink-finance data sync --format json
```

> 盘中分时脚本 `a-stock-analysis` 使用 `uv run` 运行，如未安装 `uv` 可通过 `brew install uv` 或 `pip install uv` 安装。

---

## 日常怎么用（示例口令）

装好并新开会话后，直接用自然语言对话即可：
- **完整个股分析**：「按股票工作流分析一下 华鲁恒升」 / 「帮我看下 600519」
- **A 股一键买前体检**（纯标准库 + 同花顺 CLI）：`python3 ~/.agents/skills/stock-workflow/scripts/precheck.py 600519`（支持 `--json`，自动拆解主业营业利润 vs 非主业利润、校验三条硬指标与 269 不买信号，附温斯坦阶段参考）
- **大盘与 90 行业温斯坦四阶段全景**：`python3 ~/.agents/skills/stock-workflow/scripts/market_stage.py`（约 5 秒扫完四大宽基、全 A 宽度与 90 个二级行业；单票加 `--stock 600519`）
- **持仓跨期体检跟踪**：`python3 ~/.agents/skills/stock-workflow/scripts/track_position.py check 600519`（记录跨期 `↑/↓/→` 变化与基本面红线警示）
- **报告防编数与纪律红线校验**：`python3 ~/.agents/skills/stock-workflow/scripts/verify_report.py --evidence ev.json --report report.md --check-structure`
- **盘中分时与做 T**：「看下 600426 今天适不适合做 T」
- **A 股全市场相似走势选股**：「以天齐锂业最近 20 个交易日走势为样本，帮我做 A 股全市场相似走势选股」
- **中长线深度投研 / 多空对比**：「用 Serenity 产业链瓶颈框架深挖下建滔集团，对比下华鲁恒升能不能拿中长线」
- **盘后短线情绪复盘**：「看下今天的涨停封板率、连板天梯和昨日龙虎榜」

---

## 上游项目与开源致谢

本工具包站在以下优秀开源项目之上，内置组件均完整保留原始 `LICENSE`：
- [Hithink-Tech-Org/Financial-API](https://github.com/Hithink-Tech-Org/Financial-API)（MIT）— 同花顺官方金融数据 API 与 CLI
- [simonlin1212/a-stock-data](https://github.com/simonlin1212/a-stock-data)（Apache-2.0）— A 股 16 层 / 37 源零鉴权全栈数据工具包
- [muxuuu/serenity-skill](https://github.com/muxuuu/serenity-skill)（MIT）— Serenity 风格供应链瓶颈深度投研方法论
- `a-stock-analysis` — 新浪 A 股实时行情与 1 分钟分时量能分析脚本
