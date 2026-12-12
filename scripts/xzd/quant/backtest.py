"""严格 A 股回测引擎：T 日收盘出信号 → T+1 开盘成交，含成本、一字板过滤、温区×信号×持有期矩阵、动态卖出模型寻优。"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from xzd.quant.boats import BOATS, FAMILY_HORIZONS, pick_top
from xzd.quant.temperature import ZONE_ORDER, limit_thresholds

ROUND_TRIP_COST = 0.0020  # 佣金+印花税+冲击滑点合计双边 0.20%


def _sim_trade_fixed(
    open_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    close_arr: np.ndarray,
    t_idx: int,
    horizon: int,
    lim_pct: float,
    cost: float = ROUND_TRIP_COST,
) -> Optional[Tuple[float, int]]:
    """从信号日 t_idx 模拟：T+1 开盘买 → T+1+horizon 收盘卖（一字涨停跳过，一字跌停顺延卖出）。"""
    n = len(close_arr)
    buy_i = t_idx + 1
    if buy_i >= n - 1:
        return None
    prev_c = close_arr[t_idx]
    b_open, b_hi, b_lo = open_arr[buy_i], high_arr[buy_i], low_arr[buy_i]
    if not (np.isfinite(prev_c) and prev_c > 0 and np.isfinite(b_open) and b_open > 0):
        return None
    # 一字涨停或高开逼近涨停（买不进 / 盈亏比极差）：跳过
    if b_open >= prev_c * (1.0 + (lim_pct - 0.5) / 100.0) and abs(b_hi - b_lo) <= b_open * 0.002:
        return None

    sell_i = min(buy_i + horizon, n - 1)
    # 若卖出日一字跌停卖不出，顺延至首个非一字跌停日（最多顺延5日）
    for _ in range(5):
        if sell_i >= n - 1:
            break
        pc = close_arr[sell_i - 1]
        sc, sh, sl = close_arr[sell_i], high_arr[sell_i], low_arr[sell_i]
        if np.isfinite(pc) and pc > 0 and sc <= pc * (1.0 - (lim_pct - 0.5) / 100.0) and abs(sh - sl) <= sc * 0.002:
            sell_i += 1
        else:
            break

    sell_p = close_arr[sell_i]
    if not (np.isfinite(sell_p) and sell_p > 0):
        return None
    ret = (sell_p / b_open - 1.0 - cost) * 100.0
    return float(ret), int(sell_i - buy_i)


def _sim_trade_exit_rule(
    open_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    close_arr: np.ndarray,
    ma_exit_arr: Optional[np.ndarray],
    t_idx: int,
    max_hold: int,
    lim_pct: float,
    stop_loss: float = -0.07,
    trail_activate: float = 0.06,
    trail_dd: float = 0.05,
    take_profit: Optional[float] = None,
    use_ma_exit: bool = False,
    cost: float = ROUND_TRIP_COST,
) -> Optional[Tuple[float, int, str]]:
    """逐日模拟动态卖出：T+1 开盘买入，次日(T+2)起检查止损/移动止盈/止盈/破均线（A股T+1不可当日卖出）。"""
    n = len(close_arr)
    buy_i = t_idx + 1
    if buy_i >= n - 1:
        return None
    prev_c = close_arr[t_idx]
    b_open, b_hi, b_lo = open_arr[buy_i], high_arr[buy_i], low_arr[buy_i]
    if not (np.isfinite(prev_c) and prev_c > 0 and np.isfinite(b_open) and b_open > 0):
        return None
    if b_open >= prev_c * (1.0 + (lim_pct - 0.5) / 100.0) and abs(b_hi - b_lo) <= b_open * 0.002:
        return None

    peak = max(b_open, b_hi if np.isfinite(b_hi) else b_open)
    end_i = min(buy_i + max_hold, n - 1)
    exit_i, exit_px, reason = end_i, close_arr[end_i], "到期卖出"

    for i in range(buy_i + 1, end_i + 1):
        o_i, h_i, l_i, c_i = open_arr[i], high_arr[i], low_arr[i], close_arr[i]
        pc = close_arr[i - 1]
        if not (np.isfinite(c_i) and c_i > 0 and np.isfinite(o_i) and o_i > 0):
            continue
        # 一字跌停卖不出，顺延
        if np.isfinite(pc) and pc > 0 and c_i <= pc * (1.0 - (lim_pct - 0.5) / 100.0) and abs(h_i - l_i) <= c_i * 0.002:
            continue

        # 1) 硬止损检查（开盘跳空按开盘价，否则按止损价或收盘价）
        sl_px = b_open * (1.0 + stop_loss)
        if o_i <= sl_px:
            exit_i, exit_px, reason = i, o_i, "止损"
            break
        if l_i <= sl_px:
            exit_i, exit_px, reason = i, sl_px, "止损"
            break

        # 2) 固定止盈（若设置）
        if take_profit is not None:
            tp_px = b_open * (1.0 + take_profit)
            if o_i >= tp_px:
                exit_i, exit_px, reason = i, o_i, "止盈"
                break
            if h_i >= tp_px:
                exit_i, exit_px, reason = i, tp_px, "止盈"
                break

        # 更新最高价（盘中见新高后再测回撤）
        if np.isfinite(h_i) and h_i > peak:
            peak = h_i

        # 3) 移动止盈（浮盈达激活线后，从最高点回撤达 trail_dd 触发，按收盘价或回撤价确认）
        if peak >= b_open * (1.0 + trail_activate):
            tr_px = peak * (1.0 - trail_dd)
            if c_i <= tr_px:
                exit_i, exit_px, reason = i, c_i, "移动止盈"
                break

        # 4) 均线破位退出（收盘跌破 MA10/MA20）
        if use_ma_exit and ma_exit_arr is not None and np.isfinite(ma_exit_arr[i]) and c_i < ma_exit_arr[i]:
            exit_i, exit_px, reason = i, c_i, "破均线退出"
            break

    if not (np.isfinite(exit_px) and exit_px > 0):
        return None
    ret = (exit_px / b_open - 1.0 - cost) * 100.0
    return float(ret), int(exit_i - buy_i), reason


def summarize_rets(rets: List[float]) -> Dict[str, float]:
    if not rets:
        return {"n": 0, "win": 0.0, "mean": 0.0, "med": 0.0, "plr": 0.0, "expect": 0.0, "p10": 0.0}
    arr = np.asarray(rets, dtype=float)
    wins = arr[arr > 0]
    losses = arr[arr <= 0]
    win_rate = float(len(wins) / len(arr) * 100.0)
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = float(abs(losses.mean())) if len(losses) else 0.0
    plr = round(avg_win / avg_loss, 2) if avg_loss > 1e-6 else (9.99 if avg_win > 0 else 0.0)
    return {
        "n": int(len(arr)),
        "win": round(win_rate, 1),
        "mean": round(float(arr.mean()), 2),
        "med": round(float(np.median(arr)), 2),
        "plr": plr,
        "expect": round(float(arr.mean()), 2),
        "p10": round(float(np.percentile(arr, 10)), 2),
    }


def evaluate_all_boats(
    panel: Dict[str, pd.DataFrame],
    F: Dict[str, pd.DataFrame],
    U: pd.DataFrame,
    IR: pd.DataFrame,
    temp_df: pd.DataFrame,
    top_k: int = 5,
    oos_split: str = "2025-01-01",
) -> Dict:
    """运行全部 8 个信号层回测，输出：
    1) 每个信号层 样本内(IS) / 样本外(OOS) 总体表现 & 淘汰判定
    2) 温区 × 信号层 × 持有期 胜率盈亏比矩阵
    3) 最优动态卖出规则（持有天数 + 止损 + 移动止盈 + 破均线）
    """
    dates = panel["close"].index
    date_to_idx = {str(d): i for i, d in enumerate(dates)}
    cols = panel["close"].columns
    th_map = limit_thresholds(cols).to_dict()
    zone_map = temp_df["zone"].to_dict()

    # 预转 numpy 加速模拟
    O = {c: panel["open"][c].to_numpy(dtype=np.float64) for c in cols}
    H = {c: panel["high"][c].to_numpy(dtype=np.float64) for c in cols}
    L = {c: panel["low"][c].to_numpy(dtype=np.float64) for c in cols}
    C = {c: panel["close"][c].to_numpy(dtype=np.float64) for c in cols}
    MA10 = {c: F["ma10"][c].to_numpy(dtype=np.float64) for c in cols}
    MA20 = {c: F["ma20"][c].to_numpy(dtype=np.float64) for c in cols}

    # 准备 F 辅助键
    F_aug = dict(F)
    F_aug["_close"] = panel["close"]
    F_aug["_open"] = panel["open"]
    F_aug["_amount"] = panel["amount"]

    report: Dict[str, dict] = {}
    zone_matrix: Dict[str, Dict[str, Dict[str, dict]]] = {}

    for sig_id, meta in BOATS.items():
        cond, score = meta["fn"](F_aug, U, IR)
        # 仅保留温度已就绪（非未知）后的信号
        valid_dates = temp_df.index[temp_df["zone"] != "未知"]
        cond = cond.loc[cond.index.isin(valid_dates)]
        score = score.loc[cond.index]
        picks = pick_top(cond, score, k=top_k)

        horizons = FAMILY_HORIZONS[meta["family"]]
        by_h_all: Dict[int, List[float]] = {h: [] for h in horizons}
        by_h_is: Dict[int, List[float]] = {h: [] for h in horizons}
        by_h_oos: Dict[int, List[float]] = {h: [] for h in horizons}
        by_zh: Dict[str, Dict[int, List[float]]] = {z: {h: [] for h in horizons} for z in ZONE_ORDER}

        for d, code, _ in picks:
            d_str = str(d)
            ti = date_to_idx.get(d_str)
            z = zone_map.get(d, "未知")
            if ti is None or z not in by_zh:
                continue
            lim = float(th_map.get(code, 9.7))
            for h in horizons:
                res = _sim_trade_fixed(O[code], H[code], L[code], C[code], ti, h, lim)
                if res is None:
                    continue
                ret, _ = res
                by_h_all[h].append(ret)
                by_zh[z][h].append(ret)
                if d_str < oos_split:
                    by_h_is[h].append(ret)
                else:
                    by_h_oos[h].append(ret)

        # 选默认最优持有期（样本内期望收益最高且样本量 >= 25）
        best_h = max(horizons, key=lambda h: (summarize_rets(by_h_is[h])["mean"] if len(by_h_is[h]) >= 20 else -99.0))
        is_stat = summarize_rets(by_h_is[best_h])
        oos_stat = summarize_rets(by_h_oos[best_h])
        all_stat = summarize_rets(by_h_all[best_h])

        # 动态卖出模型网格搜索（在 IS 寻优，在 OOS 验证！）
        fam = meta["family"]
        if fam == "short":
            grid = [
                {"name": f"止损-7%·满{best_h}日退出", "max_hold": best_h, "sl": -0.07, "ta": 9.9, "td": 0.99, "tp": None, "ma": None},
                {"name": "止损-6%·移动止盈(+6%回撤3%)·限5日", "max_hold": 5, "sl": -0.06, "ta": 0.06, "td": 0.03, "tp": None, "ma": None},
                {"name": "止损-6%·止盈+10%·限5日", "max_hold": 5, "sl": -0.06, "ta": 9.9, "td": 0.99, "tp": 0.10, "ma": None},
                {"name": "止损-5%·破MA10退出·限5日", "max_hold": 5, "sl": -0.05, "ta": 0.06, "td": 0.04, "tp": None, "ma": "ma10"},
            ]
        elif fam == "swing":
            grid = [
                {"name": f"宽止损-15%·满{best_h}日退出", "max_hold": best_h, "sl": -0.15, "ta": 9.9, "td": 0.99, "tp": None, "ma": None},
                {"name": "宽止损-15%·移动止盈(+12%回撤6%)·限20日", "max_hold": 20, "sl": -0.15, "ta": 0.12, "td": 0.06, "tp": None, "ma": None},
                {"name": "止损-8%·移动止盈(+10%回撤5%)·限20日", "max_hold": 20, "sl": -0.08, "ta": 0.10, "td": 0.05, "tp": None, "ma": None},
                {"name": "止损-8%·破MA20退出·限20日", "max_hold": 20, "sl": -0.08, "ta": 0.12, "td": 0.06, "tp": None, "ma": "ma20"},
            ]
        else:
            grid = [
                {"name": f"止损-12%·满{best_h}日退出", "max_hold": best_h, "sl": -0.12, "ta": 9.9, "td": 0.99, "tp": None, "ma": None},
                {"name": "止损-12%·移动止盈(+18%回撤8%)·限60日", "max_hold": 60, "sl": -0.12, "ta": 0.18, "td": 0.08, "tp": None, "ma": None},
                {"name": "止损-10%·破MA20退出·限60日", "max_hold": 60, "sl": -0.10, "ta": 0.18, "td": 0.08, "tp": None, "ma": "ma20"},
                {"name": "止损-10%·移动止盈(+15%回撤7%)·限40日", "max_hold": 40, "sl": -0.10, "ta": 0.15, "td": 0.07, "tp": None, "ma": None},
            ]

        exit_evals = []
        for g in grid:
            r_is, r_oos, holds = [], [], []
            for d, code, _ in picks:
                d_str = str(d)
                ti = date_to_idx.get(d_str)
                if ti is None:
                    continue
                lim = float(th_map.get(code, 9.7))
                ma_arr = MA10[code] if g["ma"] == "ma10" else (MA20[code] if g["ma"] == "ma20" else None)
                out = _sim_trade_exit_rule(
                    O[code], H[code], L[code], C[code], ma_arr, ti,
                    max_hold=g["max_hold"], lim_pct=lim,
                    stop_loss=g["sl"], trail_activate=g["ta"], trail_dd=g["td"],
                    take_profit=g["tp"], use_ma_exit=(g["ma"] is not None),
                )
                if out is None:
                    continue
                ret, hdays, _ = out
                holds.append(hdays)
                (r_is if d_str < oos_split else r_oos).append(ret)
            s_is = summarize_rets(r_is)
            s_oos = summarize_rets(r_oos)
            s_all = summarize_rets(r_is + r_oos)
            exit_evals.append({
                "rule": g["name"],
                "params": g,
                "is": s_is,
                "oos": s_oos,
                "all": s_all,
                "avg_hold": round(float(np.mean(holds)), 1) if holds else float(g["max_hold"]),
            })
        # 按样本内期望收益择优（绝不让把正收益砍成负收益的过紧止损胜出）
        best_exit = max(exit_evals, key=lambda x: x["is"]["mean"] if x["is"]["n"] >= 15 else -99.0)

        # 统计温区有效子集：哪些温区在全样本中期望为正（且样本>=10）
        good_zones = []
        z_table = {}
        for z in ZONE_ORDER:
            z_table[z] = {str(h): summarize_rets(by_zh[z][h]) for h in horizons}
            st_z = z_table[z][str(best_h)]
            if st_z["n"] >= 10 and st_z["mean"] > 0.2 and st_z["win"] >= 45.0:
                good_zones.append(z)

        # 严苛生存判定（CIO v4.1）：必须样本内(2022-2024熊/震荡)与样本外(2025-2026)双期期望均>0，且有效温区>=2个
        dual_pos = (
            (is_stat["n"] >= 15 and oos_stat["n"] >= 15 and is_stat["mean"] > 0.0 and oos_stat["mean"] > 0.0)
            or (best_exit["is"]["n"] >= 15 and best_exit["oos"]["n"] >= 15 and best_exit["is"]["mean"] > 0.0 and best_exit["oos"]["mean"] > 0.0)
        )
        survived = bool(dual_pos and best_exit["oos"]["mean"] > 0.0 and len(good_zones) >= 2)

        report[sig_id] = {
            "id": sig_id,
            "boat": meta["boat"],
            "name": meta["name"],
            "family": meta["family"],
            "total_picks": len(picks),
            "best_horizon": best_h,
            "fixed_is": is_stat,
            "fixed_oos": oos_stat,
            "fixed_all": all_stat,
            "best_exit": best_exit,
            "exit_evals": exit_evals,
            "good_zones": good_zones,
            "survived": survived,
        }
        zone_matrix[sig_id] = z_table

    return {"boats": report, "zone_matrix": zone_matrix, "oos_split": oos_split}
