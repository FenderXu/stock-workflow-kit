# Stock Workflow Kit（单一入口 AI 股票投研技能包）

一套面向 **Claude Code / Codex / Antigravity / OpenClaw** 等 AI Agent 的**单一入口**股票分析与量化研究 Skill 组合包。内部分为基本面与情绪博弈两条研究轨道，规则是否可用以回测为准。

只向 Agent 暴露 **1 个顶层入口 Skill（`stock-workflow`）**，其余底层能力全部收口为内部 `REFERENCE.md` 按需加载——既不浪费每次对话的系统提示词 Token，又避免多个股票 Skill 互相抢路由。

> **免责声明**：本项目及内置数据工具仅用于金融数据整理、个人投研辅助与技术交流，不构成任何投资建议或收益承诺。

---

## 核心能力架构

`stock-workflow` 内部分 4 层，个人账户信息只在最外层、且不进仓库：

| 层 | 内容 | 说明 |
| :-- | :-- | :-- |
| 第 3 层 个人外挂（可选，不进仓库） | `~/.config/stock-workflow/profile.json` + 执行清单 | 只能**收紧**（如个股仓位设为 0、某类分析只复盘），在报告末尾补一段"个人适配提醒"；没有它就是纯通用版；解析失败按最严格处理 |
| 第 2 层 规则登记表 | `references/rules_registry.json` | 每条规则标 已验证 / 待验证 / 仅观察 / 已否定，附回测证据；只有"已验证"能写进操作建议，"已否定"的写法会被 `verify_report.py` 拦截 |
| 第 1 层 研究引擎（两条轨道） | 见下表 | 只输出客观事实（JSON 证据包） |
| 第 0 层 数据 | 同花顺官方 CLI + 本地 10 年 DuckDB；`a-stock-data` 等作补充 | 脚本只用 Python 标准库 |

**两条研究轨道**（同一个入口，由 `scripts/route.py` 按问题自动路由；两轨结论分开写、各标周期，不合成一个评分）：

| 轨道 | 关注 | 脚本 |
| :-- | :-- | :-- |
| 轨道一：基本面质量 / 估值趋势（6 个月以上） | 利润来源排雷（主业 vs 投资收益、公允价值变动）、三条硬指标、近 1 年公告/质押/限售解禁自动扫雷、近 60 日密集成交区客观锚点、温斯坦四阶段、持仓跨期跟踪、红利 ETF 对照 | `precheck.py`、`risk_scan.py`、`market_stage.py`、`track_position.py` |
| 轨道二：情绪 / 题材 / 资金博弈（1–10 个交易日，**只做盘后复盘**） | 涨跌停与炸板、连板与晋级率、赚钱效应及 10 年分位、题材梯队、龙虎榜、热榜、过热防接盘红灯与舆论脉冲自检 | `sentiment.py`、`stock_role.py`、`snapshot_daily.py`（每日归档） |
| 通用 | 路由、报告防编数与纪律校验、个人外挂、发布前隐私检查 | `route.py`、`verify_report.py`、`profile.py`、`privacy_scan.py` |

其他内置后端：

| 模块 | 作用 | 是否需要 Key |
| :--- | :--- | :---: |
| 同花顺官方 CLI (`@hithink-tech/hithink-finance-cli`) | 行情快照、日 K、估值、财报、涨跌停/连板、龙虎榜、热榜、异动 + 本地 10 年全 A 股 DuckDB | 同花顺账号 OAuth 免费登录 |
| `a-stock-data`（16 层 / 37 源） | 筹码分布、融资融券、大宗、可转债、ETF 期权、统计局宏观及多源备胎 | 零鉴权 |
| `serenity-skill` | 行业扫描、供应链瓶颈定位、公司逻辑证伪与同行对比 | 零鉴权 |
| `a-stock-analysis` | 新浪 1 分钟分时成交分布与本地持仓盈亏 | 零鉴权 |
| 可选：东方财富妙想 `mx-*` / `alphaear-*` | 港美股财报与研报深搜、热点新闻；Kronos 5 日预测默认不跑、不作买卖依据 | 可选 |

---

## 规则状态与回测结论（2026-12）

所有回测都是**参数事先写定、全 A 股逐时点、样本外检验**，详情见 `references/rules_registry.json`、`references/discipline.md` 第五节、`references/track2.md` 第四节。

| 规则 | 状态 | 依据（摘要） |
| :-- | :-- | :-- |
| 红利 ETF（510880）作为个股规则的对照基准 | 已验证 | 6 个月平均 +4.10%、胜率 78.9%、平均最大回撤 -10.5% |
| 三条硬指标选股 | 待验证 | 持有 6 个月 +5.80%，股票池等权 +4.28%，跑赢的时点只有 55%；保留作排雷工具 |
| 269 卖出规则（-10% 止损、60 日时间止损、+30% 卖一半） | 已否定 | 同样的选股，按此卖出每 6 个月 +0.47%，直接持有 +5.80% |
| 269 越涨越加（2→6→9 成加仓） | 已否定 | 2019–2026 无止损对照：拿满 6 个月组合 +2.46%（单票 +1.94%），大幅跑输 100% 一次性建仓（+5.80% / 单票 +4.67%） |
| 趋势技术卖出法（密集成交区破位 / MA20 破 2 日 / 日线 EMA 多头 1:2 止盈止损） | 已否定 | 2019–2026 预登记补测（3,591 笔）：单票 6 个月平均仅 -0.06%～+0.44%（收益/回撤 0.006–0.054），全线大幅跑输红利 ETF（+4.10% / 0.390）与直接持有；近 60 日密集成交区仅保留作关键位观察锚点 |
| 低估逆向、越跌越加（PE ≤ 15、3 年分位 ≤ 30%） | 已否定 | 跑赢股票池的时点 41–43%；价值陷阱单票亏 17–41% |
| 首板 / 2 板 / 3 板次日开盘买入 | 已否定 | 2017–2026 含退市股，扣成本前就为负，10 年每年都亏 |
| 情绪冰点后买入全市场 | 已否定 | 开发期 47 个独立事件超额约 0，封存期也为负 |
| 首板次日高开 >5% / 5日暴涨放量过热避坑红灯 | 已验证（负向避坑） | 2017–2026 含退市股开发期与封存期均为显著负收益，用于防追高提醒，不作买入信号 |
| Qlib Alpha158 低频滚动轮动（10日/20日） | 已否定 | 2019–2026 四组模型均大幅跑输红利 ETF（+113.1%） |
| 温斯坦阶段、情绪指标分位、题材梯队 | 仅观察 | 只描述位置，不作择时或买卖依据 |

**数据边界**：
- 日线级数据，没有盘中封单和逐笔数据，所以轨道二不提供盘中打板信号。
- 涨停池、龙虎榜、热榜接口只保留一年，要靠 `snapshot_daily.py` 每天归档积累。
- 本地日线库不含已退市股（回测另用 Baostock 补齐），也没有历史 ST 标记。
- 主板 ST 涨跌幅 2026-07-06 起由 5% 改为 10%，脚本已按日期区分。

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
- **个股分析**：「帮我看下 600519」/「宁德时代基本面怎么样，能不能拿长线」——意图不明确时先做基本面体检，命中情绪特征（大涨大跌、亏损股、进了涨停池或龙虎榜等）才展开轨道二
- **情绪复盘**：「今天市场情绪怎么样，涨停多不多」/「这只连板股在题材里是什么位置」
- **大盘与行业阶段**：「帮我看看大盘」
- **持仓体检**：「看看我的持仓相比上期有没有变坏」
- **相似走势选股**：「以某只股票最近 20 个交易日走势为样本，做全市场相似走势选股」
- **中长线深度投研**：「用 Serenity 产业链瓶颈框架深挖下某公司」

脚本也可以直接运行：

```bash
S=~/.agents/skills/stock-workflow/scripts
python3 $S/route.py --question "看下 600519"          # 走哪条轨道
python3 $S/precheck.py 600519                         # 买前体检（自动联动公告/质押/解禁扫雷，--json 输出证据包）
python3 $S/risk_scan.py 600519                        # 近 1 年公告/质押/90日解禁扫雷（无同花顺 Key 时自动降级巨潮官方信披）
python3 $S/market_stage.py                            # 大盘 + 全 A 宽度 + 90 行业四阶段
python3 $S/sentiment.py                               # 市场情绪温度（需先有归档）
python3 $S/stock_role.py 600519                       # 单票在情绪博弈中的位置
python3 $S/verify_report.py --evidence ev.json --report report.md --check-structure
```

### 每日归档（轨道二需要，建议收盘后运行）

```bash
python3 ~/.agents/skills/stock-workflow/scripts/snapshot_daily.py          # 补齐一年内所有缺的交易日，已存的跳过
python3 ~/.agents/skills/stock-workflow/scripts/snapshot_daily.py --status # 看覆盖情况
```

数据存到 `~/.agents/stock-workflow-data/archive/`，不会进仓库。可以用 cron / launchd 设成每个交易日收盘后运行。

### 个人外挂（可选）

把 `skills/stock-workflow/references/profile.example.json` 复制到 `~/.config/stock-workflow/profile.json` 再按自己的情况改（字段说明见示例与 `scripts/profile.py`）。它只会在报告末尾追加提醒、收紧建议，不会改变前面的客观分析。分享或二次发布前，运行 `python3 ~/.agents/skills/stock-workflow/scripts/privacy_scan.py <目录>` 检查有没有混入个人信息。

---

## 上游项目与开源致谢

本工具包站在以下优秀开源项目之上，内置组件均完整保留原始 `LICENSE`：
- [Hithink-Tech-Org/Financial-API](https://github.com/Hithink-Tech-Org/Financial-API)（MIT）— 同花顺官方金融数据 API 与 CLI
- [simonlin1212/a-stock-data](https://github.com/simonlin1212/a-stock-data)（Apache-2.0）— A 股 16 层 / 37 源零鉴权全栈数据工具包
- [muxuuu/serenity-skill](https://github.com/muxuuu/serenity-skill)（MIT）— Serenity 风格供应链瓶颈深度投研方法论
- `a-stock-analysis` — 新浪 A 股实时行情与 1 分钟分时量能分析脚本
