# 数据契约与五道质量闸门（Data Contracts & Quality Gates）

## 1. 统一日频快照契约（`DailyMarketSnapshot`）

位置：`data/snapshots/<YYYY-MM-DD>.json`（由 `scripts/xzd/schema.py` 规范化与校验）

```json
{
  "date": "2026-11-18",
  "captured_at": "2026-11-19T06:00:00+08:00",
  "source_mode": "public_http | mcp | hybrid | migrated",
  "is_intraday": false,
  "indices": {
    "sh000001": {"name": "上证指数", "close": 3587.83, "pct": -0.45, "amount": 6.5e11, "date": "2026-11-18", "source": "..."},
    "sz399001": {}, "sz399006": {}, "sh000688": {}, "bj899050": {}, "csi931643": {}
  },
  "idx_notes": [],
  "breadth": {
    "up_count": 2242, "down_count": 3148, "flat_count": 189, "total_count": 5579,
    "up_ratio": 40.19, "ratio_updown": 0.71, "new_high20": 312, "new_low20": 35,
    "date": "2026-11-18", "source": "westock_updown | em_ulist"
  },
  "limit_pool": {
    "uplimit": 41, "dnlimit": 40,
    "zt_rows": [], "dt_rows": [],
    "uplimit_source": "em_zt_pool", "dnlimit_source": "em_dt_pool",
    "date": "2026-11-18"
  },
  "klines": {"sh000001": [], "sz399001": [], "sh601995": [], "sh000300": [], "sh000852": []},
  "margin": {
    "date": "2026-11-18", "balance_tn": 2.208, "buy_yi": 1082.8,
    "leverage_ratio_pct": 2.52, "rank_1y": 72.1, "chg5_pct": -1.2, "chg20_pct": 3.4,
    "from_high_pct": -4.5, "leverage_rank_1y": 64.0,
    "buy_ratio_pct": 6.8, "buy_ratio_rank_55d": 35.0, "buy_ratio_ma5_vs_ma20_pct": -4.2,
    "series_60d": [], "source": "em_rzrq"
  },
  "etf_basket": {
    "date": "2026-11-18", "days": 1, "dates": ["2026-11-18"],
    "baskets": {}, "day_total": {}, "grand_total_yi": null,
    "etf_overview": [], "unsettled": true, "note": "..."
  },
  "sector_position": {"date": "2026-11-18", "high_kill": [], "low_start": [], "industry_top": [], "source": "..."},
  "intraday_etf": {"code": "sh510300", "date": "2026-11-18", "cross": 2, "close_pos": 54.0, "amplitude": 1.1},
  "global_news": {"mode": "LITE", "date": "2026-11-18", "items": [], "note": "..."},
  "audit": {"skipped_sources": [], "warnings": [], "completeness": {}}
}
```

---

## 2. 双轨数据源策略

### 轨道 A：MCP 快照注入（兼容一代 `_mcp_snapshot_<D>.json`）
- 适用于已连接 `westock-mcp` / `wind-tools` / `eastmoney-mcp` 的对话会话。
- 命令：`python scripts/cli.py ingest-mcp --date D --snapshot <path>`。
- 可再执行 `fetch --date D --source hybrid`，自动保留 MCP 独有的完整广度（`updown`），同时用公开源补齐 `双创50`、800 日 K 线、涨跌停池质量、东财全市场两融余额/买入额、上交所 ETF 官方份额与板块历史 K 线。

### 轨道 B：零鉴权公开 HTTP 直连（`public_http.py`）
| 维度 | 公开接口 | 时态校验方式 | 已知限制与防坑 |
|---|---|---|---|
| 6 大指数 + 影子 K 线 | 东财 `push2his.eastmoney.com/api/qt/stock/kline/get` | 截断 `bar.date <= target_date`，15:05 前剔除当日未收盘柱 | `lmt=800` 支持 3 年回测与 500 日量能分位 |
| 涨停 / 跌停股池 | 东财 `push2ex.eastmoney.com/getTopic{ZT,DT}Pool` | 入参 `date=YYYYMMDD` 返回指定日池；忽略仅回显查询日的 `data.qdate` | 历史保留窗口约 20~30 天；超窗回退缓存或 `updown` |
| 两融余额 / 买入 / 杠杆率 | 东财 `datacenter-web.eastmoney.com` (`RPTA_RZRQ_LSHJ`) | 过滤 `DIM_DATE[:10] <= target_date`，滞后 1 日显式标注 T+1 | 含全市场日频余额、买入额与流通市值占比，1 次拉 260 日 |
| 宽基 ETF 份额 | 上交所 `query.sse.com.cn` + 深交所 `szse.cn` (`CATALOGID=1945`) | 核对 `STAT_DATE` / `cols.dqgm` 内日历日 `== target_date` | 上交所支持历史查询；深交所仅最新 T 日且需缓存前日；未披露一律标 `null` |
| 板块位置（规则 1） | 东财板块列表 + `push2his` 板块 K 线（`90.BKxxxx`） | 历史日用板块 K 线按 `<= target_date` 切片自算 20D/5D/1D 涨幅与回撤 | 绝不用无日期的实时排行冒充昨日收盘 |
| 全市场涨跌家数（广度） | 东财 `ulist.np/get`（`1.000001`+`0.399001`+`0.899050` `f104/f105/f106`） | 必须核对 `f124` Unix 时间戳日期 `== target_date` 且收盘后 | 盘中时段运行补抓昨日收盘时无法获取昨日广度，H-1 闸门自动拦截并提示 |
| ETF 分时拉锯 | 腾讯 `web.ifzq.gtimg.cn/appstock/app/minute/query` | 校验 `data.date == target_date` | 仅当日有效；非目标日设为 `None`，严禁虚构「无拉锯」 |
| 7x24 要闻 | 东财 `np-listapi.eastmoney.com/comm/web/getFastNewsList` | 按新闻时间戳过滤 | 默认 LITE 模式，无打分时明确标注「未评分」 |

---

## 3. 五道数据质量闸门（`scripts/xzd/gates.py`）

1. **H-1 日历与时态闸门**：
   - 自动根据 K 线日历与北京时间判断最近完整收盘日：若今日有交易且 `now < 15:05`，今日 K 线与实时快照不得用于收盘出卡。
   - 任何带时间戳/日期字段的下游数据，若与 `target_date` 不一致，非明确允许 T+1 的项（如两融）一律拒收或标记 `None`。
2. **H-2 缺失 ≠ 零**：
   - `etf_basket` 中若全部 `net_yi` 为 `0` 或未披露，一律洗为 `None` 并设 `unsettled = True`，渲染显示「待结算 / —」。
   - `breadth.up_ratio` 缺失默认 `fail-closed` 报错停止，不以 `50%` 静默代入。
3. **H-3 跨日同源锁死与变更自曝**：
   - `signals.json` 每条记录保存 `uplimit_source`、`dnlimit_source`、`algo`。只要与前一日任一不同，`why` 自动注入显式口径切换警示，严禁将口径跳变解释为情绪冷暖变化。
4. **H-4 栏目标注数据驱动**：
   - 标题栏右注（`etf_head`、`gn_head`）及数据就绪度徽章完全由当前快照真实状态生成。
5. **H-5 空卡即事故**：
   - 卡片 6 大主渲染函数独立 `try/catch` 降级；`card_shot.js --strict` 校验 8 个关键 DOM 节点均非空且 `pageerror == 0`、`console.error == 0`，否则以退出码 3 阻止交付。
