"""v4.1 组合级 20 交易日滚动模拟账本与回撤熔断器（Paper Trading Ledger & Drawdown Circuit Breaker）。

设计目的（CIO 评审 Q3/Q4）：
1. 零人工录入：自动用近 20 个交易日真实面板，回放系统每日实际会发出的「三船温区过滤精选信号」，
   严格按 T+1 真实开盘价建仓、按各船最优离场规则逐日盯市，统计实时组合净值、胜率与当前回撤；
2. 账户级硬熔断红线：
   - 正常态（回撤 > -6.0%）：按温区上限正常运作；
   - 一级熔断（-10.0% < 回撤 <= -6.0%）：总权益上限硬砍半、单票上限减半，严控二次伤害；
   - 二级熔断（回撤 <= -10.0%）：全部船只强制停航休整 5 个交易日，保护本金。
"""
from __future__ import annotations

from typing import Any, Dict, List

import numpy as np
import pandas as pd

from xzd.quant import backtest as qbt
from xzd.quant.boats import BOATS
from xzd.quant.temperature import limit_thresholds

LEVEL1_DD_PCT = -6.0   # 单月/20日回撤达 -6% 触发一级熔断（权益上限减半）
LEVEL2_DD_PCT = -10.0  # 回撤达 -10% 触发二级熔断（全船停航休整）


def compute_rolling_ledger(
    panel: Dict[str, pd.DataFrame],
    F: Dict[str, pd.DataFrame],
    U: pd.DataFrame,
    IR: pd.DataFrame,
    temp_df: pd.DataFrame,
    cal_boats: Dict[str, Any],
    run_date: str,
    window_days: int = 20,
    max_per_day: int = 3,
) -> Dict[str, Any]:
    """回放截至 run_date 前 window_days 个交易日的精选模拟交易，输出滚动净值曲线、胜率与熔断等级。"""
    close_df = panel["close"]
    dates = [str(d) for d in close_df.index if str(d) <= run_date]
    if len(dates) < 25:
        return _empty_ledger(window_days)

    eval_dates = dates[-(window_days + 1):-1]  # 信号日（至少有 T+1 开盘价可成交）
    date_to_idx = {str(d): i for i, d in enumerate(close_df.index)}
    zone_map = {str(d): str(z) for d, z in temp_df["zone"].items()}
    th_map = limit_thresholds(close_df.columns).to_dict()

    # 预先生成所有通过实证的信号掩码与得分（只在近 30 日计算，极快）
    tail_idx = close_df.index[-(window_days + 5):]
    F_sub = {k: v.loc[tail_idx] for k, v in F.items() if isinstance(v, pd.DataFrame)}
    U_sub = U.loc[tail_idx]
    IR_sub = IR.loc[tail_idx]

    sig_maps: Dict[str, tuple[pd.DataFrame, pd.DataFrame, dict]] = {}
    for sid, meta in BOATS.items():
        cb = cal_boats.get(sid) or {}
        if not cb.get("survived"):
            continue
        cond, score = meta["fn"](F_sub, U_sub, IR_sub)
        sig_maps[sid] = (cond, score, cb)

    trades: List[Dict[str, Any]] = []
    daily_pnl: Dict[str, List[float]] = {d: [] for d in dates[-window_days:]}
    last_idx = date_to_idx[run_date]
    # 真实资金账本约束：同只股票持仓期内不重复加仓，且同时在仓上限 5 只（总权益敞口 <= 50%）
    open_until_by_code: Dict[str, int] = {}
    open_intervals: List[tuple[int, int]] = []

    for d_sig in eval_dates:
        z = zone_map.get(d_sig, "未知")
        ti = date_to_idx.get(d_sig)
        if ti is None or ti + 1 > last_idx:
            continue
        buy_i = ti + 1
        active_cnt = sum(1 for s_i, e_i in open_intervals if s_i <= buy_i <= e_i)
        if active_cnt >= 5:
            continue
        day_picks: List[tuple[float, str, str, dict]] = []
        for sid, (cond, score, cb) in sig_maps.items():
            if z not in (cb.get("good_zones") or []):
                continue
            if d_sig not in cond.index:
                continue
            row_s = score.loc[d_sig].where(cond.loc[d_sig]).dropna().sort_values(ascending=False)
            for code, sc in row_s.head(2).items():
                day_picks.append((float(sc), sid, str(code), cb))
        day_picks.sort(key=lambda x: -x[0])

        used_codes = set()
        picked = 0
        for _, sid, code, cb in day_picks:
            if code in used_codes or picked >= max_per_day or active_cnt >= 5:
                continue
            if open_until_by_code.get(code, -1) >= buy_i:
                continue  # 该标的仍在持仓期内，绝不重复买入叠加杠杆
            used_codes.add(code)
            picked += 1
            o_arr = panel["open"][code].to_numpy(dtype=np.float64)[: last_idx + 1]
            h_arr = panel["high"][code].to_numpy(dtype=np.float64)[: last_idx + 1]
            l_arr = panel["low"][code].to_numpy(dtype=np.float64)[: last_idx + 1]
            c_arr = panel["close"][code].to_numpy(dtype=np.float64)[: last_idx + 1]
            p = (cb.get("best_exit") or {}).get("params") or {}
            ma_key = p.get("ma")
            ma_arr = F[ma_key][code].to_numpy(dtype=np.float64)[: last_idx + 1] if ma_key in F else None
            lim = float(th_map.get(code, 9.7))
            sim = qbt._sim_trade_exit_rule(
                o_arr, h_arr, l_arr, c_arr, ma_arr, ti,
                max_hold=int(p.get("max_hold", 10)),
                lim_pct=lim,
                stop_loss=float(p.get("sl", -0.10)),
                trail_activate=float(p.get("ta", 0.12)),
                trail_dd=float(p.get("td", 0.06)),
                take_profit=p.get("tp"),
                use_ma_exit=(ma_key is not None),
            )
            if sim is None:
                continue
            ret_pct, hdays, reason = sim
            exit_i = min(buy_i + hdays, last_idx)
            open_until_by_code[code] = exit_i
            open_intervals.append((buy_i, exit_i))
            active_cnt += 1
            is_open = (exit_i == last_idx and reason == "到期卖出" and (exit_i - buy_i) < int(p.get("max_hold", 10)))
            trades.append({
                "signal_date": d_sig,
                "code": code[-6:],
                "signal_id": sid,
                "ret_pct": round(ret_pct, 2),
                "hold_days": hdays,
                "status": "持仓盯市" if is_open else reason,
            })
            # 按逐日收益近似归属到平仓日/盯市日，用于合成 20 日净值曲线与回撤
            # 单票按 10% 仓位权重贡献组合收益（W3 按 8%）
            w = 0.08 if sid == "W3" else 0.10
            # 逐日路径：T+1 开盘到收盘，及后续每日收盘到收盘，直至 exit_i
            b_open = o_arr[buy_i]
            if np.isfinite(b_open) and b_open > 0:
                for k in range(buy_i, exit_i + 1):
                    dk = str(close_df.index[k])
                    if dk not in daily_pnl:
                        continue
                    prev_p = b_open if k == buy_i else c_arr[k - 1]
                    cur_p = c_arr[k]
                    if np.isfinite(prev_p) and prev_p > 0 and np.isfinite(cur_p) and cur_p > 0:
                        dr = (cur_p / prev_p - 1.0) * 100.0
                        if k == exit_i:
                            dr -= qbt.ROUND_TRIP_COST * 100.0
                        daily_pnl[dk].append(dr * w)

    # 合成 20 日组合净值曲线与最大/当前回撤
    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    curve = []
    for dk in dates[-window_days:]:
        # 单日组合变动按等权叠加（上限截断防极端）
        day_chg = float(sum(daily_pnl.get(dk) or []))
        day_chg = max(-8.0, min(8.0, day_chg))
        nav *= (1.0 + day_chg / 100.0)
        if nav > peak:
            peak = nav
        dd = (nav / peak - 1.0) * 100.0
        if dd < max_dd:
            max_dd = dd
        curve.append({"date": dk, "nav": round(nav, 4), "dd_pct": round(dd, 2)})

    cur_dd = round((nav / peak - 1.0) * 100.0, 2) if peak > 0 else 0.0
    cum_ret = round((nav - 1.0) * 100.0, 2)
    rets = [t["ret_pct"] for t in trades]
    win_rate = round(float(np.mean([r > 0 for r in rets]) * 100.0), 1) if rets else 0.0
    mean_ret = round(float(np.mean(rets)), 2) if rets else 0.0

    # 熔断状态判定
    if cur_dd <= LEVEL2_DD_PCT:
        cb_level, cb_label, cb_tone, cap_mult = 2, "二级熔断 · 全船停航休整5日", "danger", 0.0
    elif cur_dd <= LEVEL1_DD_PCT:
        cb_level, cb_label, cb_tone, cap_mult = 1, "一级熔断 · 总仓与单票上限砍半", "warn", 0.5
    else:
        cb_level, cb_label, cb_tone, cap_mult = 0, "风控正常 · 未触发回撤熔断", "good", 1.0

    return {
        "window_days": window_days,
        "trade_count": len(trades),
        "win_rate": win_rate,
        "mean_trade_ret": mean_ret,
        "cum_ret_pct": cum_ret,
        "cur_dd_pct": cur_dd,
        "max_dd_pct": round(max_dd, 2),
        "circuit_breaker_level": cb_level,
        "circuit_breaker_label": cb_label,
        "circuit_breaker_tone": cb_tone,
        "cap_multiplier": cap_mult,
        "thresholds": {"level1_pct": LEVEL1_DD_PCT, "level2_pct": LEVEL2_DD_PCT},
        "curve": curve,
        "recent_trades": trades[-8:],
    }


def _empty_ledger(window_days: int) -> Dict[str, Any]:
    return {
        "window_days": window_days,
        "trade_count": 0,
        "win_rate": 0.0,
        "mean_trade_ret": 0.0,
        "cum_ret_pct": 0.0,
        "cur_dd_pct": 0.0,
        "max_dd_pct": 0.0,
        "circuit_breaker_level": 0,
        "circuit_breaker_label": "样本积累中 · 风控正常",
        "circuit_breaker_tone": "good",
        "cap_multiplier": 1.0,
        "thresholds": {"level1_pct": LEVEL1_DD_PCT, "level2_pct": LEVEL2_DD_PCT},
        "curve": [],
        "recent_trades": [],
    }
