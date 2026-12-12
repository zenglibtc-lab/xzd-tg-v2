# 小纵队情绪指数方法论规范（v2.0-open）

## 1. 升级动机：从黑盒整数分到纯客观可回测体系

`v1.8-P0` 存在两个系统性瓶颈：
1. **45% 权重绑定黑盒**：`S4(20%) + S5(15%) + S6(10%)` 依赖第三方私有 1~5 档离散打分，一档跳变即令 SI 产生 3~4 分非连续阶跃，且无法用历史客观行情回测验证。
2. **小样本阈值漂移**：在仅 20~36 日样本上直接取经验 P15/P85，单边市场中分位极易漂移（曾出现 P85 低至 65~69、而 HOT 反而高于 70 先验线的失真），且 UI 仪表盘与真实阈值脱节。

`v2.0-open` 保留经过实盘检验的 **六因子结构与权重**、**S2 交叉抑制**、**四态状态机与双重确认机制**，将 S4/S5/S6 全面替换为公开行情/两融数据可独立复算的连续指标，并引入贝叶斯向先验收缩标定。

---

## 2. 六因子定义与权重（总分 0~100）

$$
\text{SI} = 10 \times \left(0.20 S_1 + 0.20 S_2 + 0.15 S_3 + 0.20 S_4 + 0.15 S_5 + 0.10 S_6\right)
$$

### S1 涨停强度（权重 20%）
- 基础比率：$R = \frac{\text{uplimit} + 1}{\text{dnlimit} + 1}$
  - 当 `uplimit > 0`：$S_{1,\text{base}} = 10 \times \frac{R}{R + 1}$
  - 当 `uplimit == 0`：若 `dnlimit > 5` 取 `2.0`，否则 `5.0`
- P1 涨停质量乘数（存在 `zt_pool` 逐只数据时启用，缺失回退 `1.0`）：
  - `q1`（最高连板）：`>=4 -> 1.0`，`3 -> 0.95`，`2 -> 0.90`，`1 -> 0.80`
  - `q2`（炸板率 `zbc>0` 占比）：`<20% -> 1.1`，`20~40% -> 1.0`，`40~60% -> 0.9`，`>60% -> 0.8`
  - `q3`（尾盘板 `lbt>=14:30` 占比）：`<10% -> 1.0`，`10~20% -> 0.95`，`>20% -> 0.9`
  - $\text{quality} = \text{clamp}(q_1 \times q_2 \times q_3,\, 0.7,\, 1.1)$
- $S_1 = \text{clamp}(S_{1,\text{base}} \times \text{quality},\, 0,\, 10)$

### S2 市场宽度（权重 20%）
- $S_2 = \text{clamp}(10 \times \text{up\_ratio} / 100,\, 0,\, 10)$
- 默认**严格拒算（fail-closed）**；仅显式 `--allow-partial-breadth` 时按余下五因子权重（总和 0.80）等比例重归一化，且该条记录标记 `degraded=true` 并排除出阈值标定样本池。

### S3 量能温度（权重 15%）
- 两市成交额：`amount_today = amount(sh000001) + amount(sz399001)`。
- 若存在 $\ge 200$ 日严格早于当日的历史两市成交额序列（P2）：
  - 计算当日成交额在近 500 个历史交易日中的百分位 `s3_pct`（0~100）。
  - $S_3 = \text{clamp}\left(1 + 9 \times \frac{\text{s3\_pct} - 10}{80},\, 1,\, 10\right)$
- 历史序列不足 200 日时回退：`MA20_prior` 为**严格不含当日**的前 20 日均量，$S_3 = \text{clamp}(5 \times \text{amount\_today} / \text{MA20\_prior},\, 0,\, 10)$。

### S4 客观短中期趋势（权重 20%，替代黑盒 TREND_SHORT）
基于上证指数 `sh000001` 截至基准日收盘价序列计算三个可复算分项（总分 0~10）：
1. **均线排列分（0~5）**：
   - `close > MA5` (+1.25)，`MA5 > MA10` (+1.25)，`MA10 > MA20` (+1.25)，`close > MA20` (+1.25)
2. **MA20 五日斜率分（0~2.5）**：
   - 令 `slope_pct = (MA20_t / MA20_{t-5} - 1) * 100`
   - 线性映射 `clamp(1.25 + slope_pct / 2.0 * 1.25, 0.0, 2.5)`（即 ±2% 对应 0~2.5 分）
3. **价格偏离 MA20 乖离度（0~2.5）**：
   - 令 `bias_pct = (close_t / MA20_t - 1) * 100`
   - 线性映射 `clamp(1.25 + bias_pct / 5.0 * 1.25, 0.0, 2.5)`（即 ±5% 对应 0~2.5 分）
- $S_4 = \text{clamp}(\text{align} + \text{slope} + \text{bias},\, 0,\, 10)$

### S5 客观技术动能（权重 15%，替代黑盒 TECHNICAL_SCORE）
基于上证指数 `sh000001` 计算（总分 0~10）：
1. **Wilder RSI(14) 归一化（权重 40%）**：
   - `s_rsi = clamp((RSI14 - 20.0) / 60.0 * 10.0, 0.0, 10.0)`（RSI=20→0，50→5，80→10）
2. **MACD(12, 26, 9) 柱状动量（权重 30%）**：
   - 计算归一化柱值 `hist_pct = MACD_hist / close * 100`（%）
   - `s_macd = clamp(5.0 + hist_pct / 1.5 * 5.0, 0.0, 10.0)`（±1.5% 对应 0~10）
3. **Bollinger Bands(20, 2σ) %B 位置（权重 30%）**：
   - `%B = (close - lower) / (upper - lower)`
   - `s_boll = clamp(%B * 10.0, 0.0, 10.0)`
- $S_5 = \text{clamp}(0.40 \cdot s_{\text{rsi}} + 0.30 \cdot s_{\text{macd}} + 0.30 \cdot s_{\text{boll}},\, 0,\, 10)$

### S6 杠杆与广义情绪（权重 10%，替代黑盒 SENTIMENT_SCORE）
- 标准模式（近 55 日两融买入占比分位可用）：
  - `s_lev = buy_ratio_rank_55d / 10.0`（0~10）
  - 辅助强势信号 `s_mom`：若有 `new_high20 / total`，`clamp((nh20_pct / 10.0) * 10.0, 0, 10)`；若无，取 `clamp(5 + 创业板5日涨幅 / 6 * 5, 0, 10)`。
  - $S_6 = \text{clamp}(0.60 \cdot s_{\text{lev}} + 0.40 \cdot s_{\text{mom}},\, 0,\, 10)$
- 两融当日缺失降级（标注 `s6_mode="NO_MARGIN"`）：改用创业板/沪深动量 + 涨停数合成，不伪造杠杆分。

---

## 3. 交叉抑制、背离影子校正与贝叶斯收缩标定

### S2 交叉抑制（P0-8）与窄度狂热（P0-5）
- 保存抑制前 `S1_raw, S6_raw`；
- 若 `S2 < 3.0`（上涨股不足 30%）：强制 `S1 = min(S1, 6.0)`、`S6 = min(S6, 4.0)`（防止少数权重/妖股制造虚假情绪高分）；
- 若 `S6_raw >= 8.0 and S2 < 3.0`：标记 `narrow_euphoria = True`。
- 结构分化影子校正（P0-6，不改判定）：当 `S1_raw >= 7.0 and S2 <= 3.0`，计算 `divergence_correction` 与 `si_corrected`。

### 贝叶斯向先验收缩阈值标定
历史同口径（`algo == "v2.0-open"` 且 `degraded == False`）非盘中样本数记为 `n`（最多取近 250 日）：
- 先验阈值：`prior = (P15=30.0, HOT=70.0, P85=80.0)`。
- `n < 20`：直接采用先验阈值，`threshold_calibrated = False`。
- `20 <= n < 120`：线性收缩权重 $w = \frac{n - 20}{100}$：
  $$T = (1 - w) \cdot T_{\text{prior}} + w \cdot T_{\text{emp}}$$
- `n >= 120`：$w = 1.0$，$T = T_{\text{emp}}$，`threshold_calibrated = True`。
- **安全护栏（Guardrails）**：强制 `p15 ∈ [22, 38]`、`hot ∈ [60, 75]`、`p85 ∈ [72, 86]`，且维持单调间隔 `hot >= p15 + 15`、`p85 >= hot + 5`。

---

## 4. 四态状态机与双重确认分离

1. **趋势确认（`trend_confirmed`）**：`S4 >= 6.0 or close > MA20`
2. **极值非同源确认（`dual_ok`）**：`breadth_extreme (up_ratio >= breadth_p90) or vol_extreme (s3_pct >= 90.0)`
3. **四态判定**：
   - `SI <= p15` → **DIDI**（滴滴滴·看多翻转）
   - `SI >= p85 and trend_confirmed and dual_ok` → **BIBI**（哔哔哔·看空风险）
   - `SI >= hot` → **HOT**（过热·纪律防守）
   - 其余 → **NORMAL**（正常）
4. **连续两日确认（`consecutive_confirmed`）**：`state != "NORMAL" and prev_same_algo_state == state`（与 `trend_confirmed` 严格分列两个字段，彻底修复旧版混用 Bug）。

---

## 5. 影子观测体系（Shadow Signals，不直接修改 SI/四态）
- **Z 因子（中金公司 `sh601995`）**：收盘跌幅 `<= -9.5%` 计为跌停事件，`N <= 5` 强窗口（1.0）、`5 < N <= 10` 窗口内（0.5）、`>10` 已过期（0.0）。
- **周线 MA5（补充 G-2）**：严格仅统计已收完的完整自然周（周五或跨周交易日确认），计算 `wma5`、`dist_pct`、`above`、`consecutive_weeks_above`、`slope`、近 5 周高点是否单调下移 `lower_highs`。
- **大小盘风格剪刀差（行业投顾增强）**：计算大盘（沪深 300）与小盘/成长（中证 1000 / 创业板）当日与 5 日收益差，量化识别「权重护盘」「成长共振」「风格切小」等市场结构。
