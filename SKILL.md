---
name: xzd-tg-v2
displayName: 小纵队投顾决策系统 v2
description: >-
  A 股个人/合规双模式投顾决策与市场体感日报技能（v2.0-open 纯客观六因子 SI + 十条交易铁律）。
  支持五大场景路由：(1) 每日收盘体感卡片（HTML/PNG + 微信推送）；(2) 盘中卖点与分时拉锯快诊（只读不落库）；
  (3) 交易前十条铁律安检与仓位上限核定；(4) 外部观点/研报 G-1 三问硬核核验；(5) 3 年期 Z 因子/周线 MA5/SI 状态回测与实盘复盘日志。
  内置「MCP 注入 + 零鉴权公开 HTTP（东财/腾讯/上交所/深交所）」双轨取数，严格执行日历/时态闸门、缺失≠零、同源连续与 `--strict` 空卡审计。
  触发词：小纵队、体感日报、今日日报、出卡、SI 情绪指数、十条铁律、仓位上限、盘中快诊、买卖前安检、核验观点、回测、复盘、xzd-tg、xzd-tg-v2。
version: 2.0.0
---

# xzd-tg-v2：小纵队投顾决策系统

> **v2.0 核心演进**：去黑盒评分（升级为 `v2.0-open` 纯客观可回测六因子 SI）、双轨抗断源（MCP + 公开 HTTP 兜底）、单一真相规则引擎（消除双写与自相矛盾）、贝叶斯小样本分位收缩、动态色带仪表盘 + 因子归因条、个人/合规双话术模式，零硬编码路径。

## 五大场景路由（按用户意图选择工作流）

| 场景 | 触发意图 | 执行入口 / SOP | 数据落库规则 |
|---|---|---|---|
| **1. 每日体感日报出卡** | 日报、出卡、今日情绪、推微信 | `python scripts/cli.py run --strict [--date D] [--mode personal\|compliant]` | 只收最近完整收盘日（H-1 闸门），写快照与 `signals.json` |
| **2. 盘中卖点与异动快诊** | 盘中看下、拉锯了吗、能不能抄底 | `python scripts/cli.py intraday` | **只读不落库**，严禁污染收盘数据库 |
| **3. 交易前十条铁律安检** | 想买/加仓/卖某板块或宽基 | 先跑最新收盘信号 + 按 [compliance_and_review.md](./references/compliance_and_review.md) 过十条铁律安检 | 可配合 `journal add` 记入复盘日志 |
| **4. 外部观点/研报核验** | 帮我看这篇观点/某大V说得对不对 | 按 G-1 三问（可复算/可证伪/时态正确）对照本地真实数据逐条打分留痕 | 不改 SI 权重与四态阈值 |
| **5. 历史回测与实盘复盘** | 回测 Z 因子/周线 MA5、记录/统计操作 | `python scripts/cli.py backtest --years 3` / `journal list\|stats` | 产出于 `outputs/backtest/` 与 `data/journal/` |

---

## 快速命令清单（统一入口 `scripts/cli.py`）

```bash
# 0. 环境与数据源体检
python scripts/cli.py doctor

# 1. 一键出卡（自动由交易日历与当前时间判定最近完整收盘日，取数→算SI→铁律→出HTML/PNG→--strict审计）
python scripts/cli.py run --strict
python scripts/cli.py run --strict --push-wechat        # 出卡审计通过后直接推送真实长图至个人微信
python scripts/cli.py run --date YYYY-MM-DD --mode compliant --strict
python scripts/cli.py push [--date YYYY-MM-DD]           # 单独推送已生成卡片至微信（wechat-clawbot-push）

# 2. 分步执行或 MCP 混合注入
python scripts/cli.py ingest-mcp --date YYYY-MM-DD --snapshot data/raw/_mcp_snapshot_YYYY-MM-DD.json
python scripts/cli.py fetch --date YYYY-MM-DD --source hybrid   # 用公开源补齐 MCP 缺口（如双创50/两融/涨跌停池）
python scripts/cli.py compute --date YYYY-MM-DD [--allow-partial-breadth]
python scripts/cli.py render --date YYYY-MM-DD [--card-date YYYY-MM-DD] [--mode personal|compliant] --strict

# 3. 盘中快诊 / 3年回测 / 复盘日志 / 一代迁移
python scripts/cli.py intraday
python scripts/cli.py backtest --years 3
python scripts/cli.py journal add --action BUY --symbol 510300 --reason "DIDI+杠杆出清" --si 28.5 --cap 70
python scripts/cli.py migrate --from ../xzd-tg
```

> **缺广度日处理原则（H-1 严格保护）**：盘中时段（09:30–15:00）调用公开源补昨日收盘时，全市场涨跌家数接口仅反映当日盘中实时值，会被 H-1 闸门拒收。此时默认 `compute` **严格拒算（fail-closed）**并给出明确指引（收盘后/次日开盘前抓数，或用 MCP 注入 `updown`）；仅在用户明确认可降级展示时才传 `--allow-partial-breadth`（S2 标记未计入且不参与分位校准）。

---

## 核心纪律与红线摘要（详见 `references/`）

1. **十条铁律最高约束**（[trading_rules.md](./references/trading_rules.md)）：
   - 原话逐字保留、编号只增不改；任何日报/盘前建议必须经过「位置→GJD→卖点→仓位→少操作→四态映射→融资余额→量能背离→融资买入占比→板块内部背离」十关。
   - **四态与仓位映射**：`DIDI`（80% 需2日确认、短线 +5~8% 走）/ `NORMAL`（80%，受强背离/向下收敛压制到 70%）/ `HOT`（60%，高危杠杆叠加压至 40%）/ `BIBI`（趋势确认 **30%**，未确认 **40%**）；永远留 ≥20% 现金（硬上限 80%）。
2. **五道数据质量闸门**（[data_contracts.md](./references/data_contracts.md)）：
   - **H-1 时态优先**：宁留空不用盘中冒充收盘；15:05 前不得把当日 K 线/广度写入当日收盘卡。
   - **H-2 缺失 ≠ 零**：ETF 份额未结算/全 0 记 `null`（显示「待结算」/「—」），绝不按 0 计。
   - **H-3 跨日同源锁死**：涨跌停数据源/模型版本切换必须在卡片 `why` 显式自曝，禁止把口径跳变解读为情绪升温或降温。
   - **H-4 栏目标注数据驱动**：模板禁止硬编码结论性副标题。
   - **H-5 空卡即事故**：HTML 六栏独立 `try/catch` 降级，`card_shot.js --strict` 审计 8 大容器非空且零 JS 运行时错误才允许交付。
3. **方法论与影子因子**（[si_methodology.md](./references/si_methodology.md)）：
   - `v2.0-open` 六因子完全可复算，不依赖黑盒整数分；阈值采用「小样本贝叶斯向先验收缩 + 安全护栏」；`Z 因子`、`周线 MA5`、`风格剪刀差`均为只展示不改四态的影子指标。
4. **双模式与外部核验**（[compliance_and_review.md](./references/compliance_and_review.md)）：
   - `personal`（默认个人实盘纪律）vs `compliant`（持牌投顾中性表达 + 合规免责横幅）；外部观点未过 G-1 三问不进模型。

---

## 交付前核验清单

1. 运行 `python -m unittest discover -s tests -v` 全绿。
2. `render` / `run` 必须带 `--strict`，确认输出 `errors 0 | empty 0`。
3. 如生成长图 PNG，需目检确认：① 仪表盘四段色带分界与 `DATA.thr` 一致、指针不遮挡 SI 数字；② 走势图红绿上涨占比柱体与四色圆点正常呈现；③ 六因子归因条、6 指数、ETF 表、操作提示（无自相矛盾）、两融走势小图与新闻均无截断空栏。
