# 小纵队投顾决策系统 v2（xzd-tg-v2）

> A 股个人/合规双模式投顾决策与市场体感日报技能。
> 核心为 `v2.0-open` 纯客观、可复算、可回测的六因子 SI 情绪指数 + 十条交易铁律。

[![version](https://img.shields.io/badge/version-v2.0--open-blue)](#)
[![python](https://img.shields.io/badge/python-3.10%2B-green)](#)
[![tests](https://img.shields.io/badge/tests-24%2F24-brightgreen)](#)

---

## 这是什么

一个**每日收盘后自动产出「市场体感卡片」**的决策辅助系统：抓取公开行情数据 → 计算六因子情绪指数 SI →
按十条铁律核定仓位上限 → 渲染 HTML/PNG 长图 → 可选推送到微信。

它不预测涨跌，只回答一个问题：**当下这个位置，我的仓位和买卖动作该不该做、能做到多少。**

### v2.0 核心演进

- **去黑盒评分**：升级为 `v2.0-open` 纯客观可回测六因子 SI（S1–S6 加权，权重见 `config.json`）。
- **双轨抗断源**：MCP 注入 + 零鉴权公开 HTTP（东财 / 腾讯 / 上交所 / 深交所）兜底。
- **单一真相规则引擎**：消除双写与自相矛盾的四态结论。
- **贝叶斯小样本分位收缩**：阈值随样本量向先验收缩，并设安全护栏。
- **动态色带仪表盘**：因子归因条 + 6 指数 + ETF 表 + 两融走势 + 新闻。
- **个人 / 合规双话术**：`personal`（个人实盘纪律）vs `compliant`（持牌投顾中性表达 + 免责横幅）。
- **零硬编码路径**：所有配置收敛在 `config.json`。

---

## 四态与仓位映射

| 状态 | 含义 | 仓位上限 |
|---|---|---|
| `DIDI` | 滴滴滴 · 看多翻转 | 80%（需 2 日确认，短线 +5~8% 走） |
| `NORMAL` | 正常 | 80%（强背离/向下收敛压制到 70%） |
| `HOT` | 过热 | 60%（高危杠杆叠加压至 40%） |
| `BIBI` | 哔哔哔 · 看空 | 30%（趋势确认）/ 40%（未确认） |

> 永远留 ≥ 20% 现金，80% 为硬上限。

---

## 五大场景路由

| 场景 | 触发意图 | 执行入口 |
|---|---|---|
| 1. 每日体感日报出卡 | 日报、出卡、今日情绪、推微信 | `python scripts/cli.py run --strict` |
| 2. 盘中卖点与异动快诊 | 盘中看下、拉锯了吗、能不能抄底 | `python scripts/cli.py intraday`（**只读不落库**） |
| 3. 交易前十条铁律安检 | 想买/加仓/卖某板块或宽基 | 先跑最新收盘信号 + 按 `references/compliance_and_review.md` 安检 |
| 4. 外部观点/研报核验 | 帮我看这篇观点/某大 V 说得对不对 | 按 G-1 三问（可复算 / 可证伪 / 时态正确）逐条打分 |
| 5. 历史回测与实盘复盘 | 回测 Z 因子/周线 MA5、记录/统计操作 | `python scripts/cli.py backtest --years 3` / `journal` |

---

## 快速开始

```bash
# 依赖（仅 requests；回测另需 pandas / pyarrow）
pip install -r requirements.txt

# 0. 环境与数据源体检
python scripts/cli.py doctor

# 1. 一键出卡（自动判定最近完整收盘日：取数→算 SI→铁律→出 HTML/PNG→--strict 审计）
python scripts/cli.py run --strict

# 出卡审计通过后推送长图至微信
python scripts/cli.py run --strict --push-wechat

# 合规话术模式
python scripts/cli.py run --date YYYY-MM-DD --mode compliant --strict

# 2. 分步执行 / MCP 混合注入
python scripts/cli.py ingest-mcp --date YYYY-MM-DD --snapshot data/raw/_mcp_snapshot_YYYY-MM-DD.json
python scripts/cli.py fetch   --date YYYY-MM-DD --source hybrid
python scripts/cli.py compute --date YYYY-MM-DD [--allow-partial-breadth]
python scripts/cli.py render  --date YYYY-MM-DD [--mode personal|compliant] --strict

# 3. 盘中快诊 / 回测 / 复盘日志
python scripts/cli.py intraday
python scripts/cli.py backtest --years 3
python scripts/cli.py journal add --action BUY --symbol 510300 --reason "DIDI+杠杆出清" --si 28.5 --cap 70
```

> **缺广度日处理（H-1 严格保护）**：盘中时段（09:30–15:00）用公开源补昨日收盘时，全市场涨跌家数仅反映当日盘中实时值，
> 会被 H-1 闸门拒收。此时 `compute` 默认 **fail-closed 拒算**并给出指引；仅在明确认可降级展示时才传
> `--allow-partial-breadth`（S2 标记未计入且不参与分位校准）。

---

## 五道数据质量闸门

- **H-1 时态优先**：宁留空不用盘中冒充收盘；15:05 前不得把当日 K 线/广度写入当日收盘卡。
- **H-2 缺失 ≠ 零**：ETF 份额未结算/全 0 记 `null`（显示「待结算」/「—」），绝不按 0 计。
- **H-3 跨日同源锁死**：涨跌停数据源/模型版本切换必须在卡片 `why` 显式自曝，禁止把口径跳变解读为情绪升温或降温。
- **H-4 栏目标注数据驱动**：模板禁止硬编码结论性副标题。
- **H-5 空卡即事故**：HTML 六栏独立 `try/catch` 降级，`card_shot.js --strict` 审计 8 大容器非空且零 JS 运行时错误才允许交付。

---

## 目录结构

```
xzd-tg-v2/
├── SKILL.md                    # 技能主文档（场景路由 / 命令清单 / 纪律摘要）
├── config.json                 # 全部配置：因子权重、阈值、指数/ETF 池、渲染参数
├── requirements.txt
├── scripts/
│   ├── cli.py                  # 统一入口（run / fetch / compute / render / backtest / journal …）
│   ├── card_shot.js            # 长图截图 + --strict 空卡审计
│   └── xzd/                    # 核心包
│       ├── adapters/           # 数据源适配（东财 / 腾讯 / 交易所 / MCP）
│       ├── engine/             # SI 六因子、铁律引擎、闸门
│       ├── quant/              # 回测、因子、截面数据
│       ├── render/             # HTML/PNG 渲染
│       ├── gates.py            # 五道数据质量闸门
│       ├── schema.py           # 快照/信号数据结构
│       ├── store.py            # 落库与读写
│       └── config.py
├── templates/                  # 卡片 HTML 模板（体感卡 / 选股卡）
├── references/                 # 方法论、交易铁律、数据契约、合规核验
├── docs/                       # 产品与策略设计评审书
├── tests/                      # 单元测试
├── data/                       # (运行时生成) 行情缓存、快照、量化库
└── outputs/                    # (运行时生成) 出卡 PNG、回测结果
```

> **`data/` 与 `outputs/` 不入库**：这两个目录全部由 `fetch` / `compute` / `render` 生成，
> clone 后不存在是正常的。首次运行 `python scripts/cli.py run --strict` 会自动按需创建并补齐数据。
> 如需把数据放到仓库外，可用环境变量 `XZD_DATA_DIR` / `XZD_OUTPUT_DIR` 重定向。

---

## 测试

```bash
python -m unittest discover -s tests -v
```

预期 `24/24` 全绿。

---

## 免责声明

本项目为个人研究与记录用途的**决策辅助工具**，所有输出均为基于公开数据的客观统计口径，
**不构成任何投资建议**。`compliant` 模式仅为话术中性化与免责横幅展示，不代表持牌投顾资质。
据此操作，风险自负。

---

## License

[MIT](./LICENSE)
