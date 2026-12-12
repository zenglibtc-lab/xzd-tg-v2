"""三条船（短线 / 波段 / 中线）共 8 个候选信号层。每个信号 = 条件掩码 + 排序得分。

所有条件只用 T 日收盘前已知数据；T+1 开盘成交（或 14:50 盘中版用当日价成交）。
信号是否真正「上船」，由回测按 温区 × 持有期 的胜率盈亏比 决定，而不是拍脑袋。
"""
from __future__ import annotations

from typing import Callable, Dict, List, Tuple

import numpy as np
import pandas as pd

Signal = Tuple[pd.DataFrame, pd.DataFrame]


def _r(df: pd.DataFrame) -> pd.DataFrame:
    return df.rank(axis=1, pct=True)


def _nz(df: pd.DataFrame, fill: float = 0.5) -> pd.DataFrame:
    return df.fillna(fill)


# ----------------------------- 短线船（1~5 日） -----------------------------

def s_breakout(F, U, IR) -> Signal:
    """放量突破：收盘创20日新高、量比≥1.8、涨3%~(涨停-1%)、收在日内高位、未过度透支。"""
    c = F["ma5"] * 0 + 1  # shape helper
    close_hi = (F["ret3"].notna())
    cond = (
        U
        & (F["ma20"] > F["ma60"])
        & (F["pct"] >= 3.0) & (F["pct"] < F["limit_th"] - 1.0)
        & (F["vr5"] >= 1.8)
        & (F["rangepos"] >= 0.7)
        & (F["ret60"] < 45.0)
        & close_hi
    )
    cond &= (F["_close"] > F["hh20_prev"])
    score = 0.5 * _nz(_r(F["vr5"].where(cond))) + 0.5 * _nz(IR)
    return cond, score


def s_pullback(F, U, IR) -> Signal:
    """强势回踩：20日涨≥15%，缩量回踩到MA10附近（±3%），仍在MA20上方，叠加基本面防暴雷护栏（剔除业绩腰斩或深度亏损股）。"""
    dist10 = (F["_close"] / F["ma10"] - 1.0) * 100.0
    fund_ok = ((F["eps"] > 0.0) & (F["yoy_np"] > -40.0)) if ("eps" in F and "yoy_np" in F) else U
    cond = (
        U & fund_ok
        & (F["ret20"] >= 15.0) & (F["ret20"] < 60.0)
        & (dist10.abs() <= 3.0)
        & (F["_close"] > F["ma20"])
        & (F["vol3_20"] < 0.75)
        & (F["pct"] > -4.0) & (F["pct"] < 2.5)
    )
    score = 0.5 * _nz(_r(F["ret20"].where(cond))) + 0.3 * _nz(1 - _r(F["vol3_20"].where(cond))) + 0.2 * _nz(IR)
    return cond, score


def s_first_board(F, U, IR) -> Signal:
    """低位首板：今日涨停、昨日未涨停、60日涨幅<25%、成交额≥2亿（次日一字板自动放弃）。"""
    cond = (
        U
        & F["is_uplimit"] & (~F["prev_uplimit"])
        & (F["ret60"] < 25.0)
        & (F["_amount"] >= 2e8)
    )
    score = 0.5 * _nz(_r(F["_amount"].where(cond))) + 0.5 * _nz(IR)
    return cond, score


# ----------------------------- 波段船（3~20 日） -----------------------------

def w_trend(F, U, IR) -> Signal:
    """趋势动量：均线多头(MA20>MA60>MA120)、贴近120日高点、60日动量前20%、波动不过高。"""
    mom_rk = _r(F["ret60"].where(U))
    vol_rk = _r(F["vol20"].where(U))
    cond = (
        U
        & (F["ma20"] > F["ma60"]) & (F["ma60"] > F["ma120"])
        & (F["_close"] > F["ma20"])
        & (F["_close"] >= 0.90 * F["hh120"])
        & (mom_rk >= 0.80) & (vol_rk <= 0.85)
        & (F["ret5"] < 15.0)
    )
    score = 0.6 * _nz(mom_rk.where(cond)) + 0.4 * _nz(IR)
    return cond, score


def w_bottom(F, U, IR) -> Signal:
    """底部启动：距250日高点回撤≥35%，近8日内刚重新站上MA60，5日/20日放量≥1.5。"""
    cond = (
        U
        & (F["dd250"] <= -35.0)
        & (F["_close"] > F["ma60"]) & (F["below60_recent"] >= 1.0)
        & (F["amt5_20"] >= 1.5)
        & (F["pct"] > 0)
        & (F["ret5"] < 20.0)
    )
    score = 0.6 * _nz(_r(F["amt5_20"].where(cond))) + 0.4 * _nz(IR)
    return cond, score


def w_oversold(F, U, IR) -> Signal:
    """超跌反弹：5日跌≥12%、RSI6≤20、当日收阳反包、流动性居前50%。"""
    amt_rk = _r(F["amt20"].where(U))
    cond = (
        U
        & (F["ret5"] <= -12.0)
        & (F["rsi6"] <= 22.0)
        & (F["pct"] > 0) & (F["_close"] > F["_open"])
        & (amt_rk >= 0.5)
    )
    score = _nz(1 - _r(F["ret5"].where(cond)))
    return cond, score


# ----------------------------- 中线船（1~3 月） -----------------------------

def m_quality(F, U, IR) -> Signal:
    """质量成长+趋势：真实盈利(EPS>0)且10%≤年化ROE≤60%(剔除未盈利-U及净资产极小失真假高ROE)、营收同比≥10%、净利同比≥15%、站上MA120且MA60>MA120、120日动量前40%、低波。"""
    if "roe_ann" not in F:
        return U & False, U.astype("float32") * 0
    mom_rk = _r(F["ret120"].where(U))
    vol_rk = _r(F["vol60"].where(U))
    eps_ok = (F["eps"] > 0.0) if "eps" in F else U
    cond = (
        U & eps_ok
        & (F["roe_ann"] >= 10.0) & (F["roe_ann"] <= 60.0)
        & (F["yoy_rev"] >= 10.0) & (F["yoy_np"] >= 15.0)
        & (F["_close"] > F["ma120"]) & (F["ma60"] > F["ma120"])
        & (mom_rk >= 0.60) & (vol_rk <= 0.70)
    )
    score = 0.4 * _nz(_r(F["yoy_np"].clip(upper=200).where(cond))) + 0.3 * _nz(mom_rk.where(cond)) + 0.3 * _nz(_r(F["roe_ann"].where(cond)))
    return cond, score


def m_turnaround(F, U, IR) -> Signal:
    """业绩拐点+突破：最新净利同比≥30%且上期为负（拐点）或≥50%，股价距250日高点5%以内、MA60向上。"""
    if "yoy_np" not in F:
        return U & False, U.astype("float32") * 0
    turn = ((F["yoy_np"] >= 30.0) & (F["yoy_np_prev"] < 0)) | (F["yoy_np"] >= 50.0)
    cond = (
        U & turn
        & (F["_close"] >= 0.95 * F["hh250"])
        & (F["ma20"] > F["ma60"])
        & (F["ret20"] < 30.0)
    )
    score = 0.6 * _nz(_r(F["yoy_np"].clip(upper=300).where(cond))) + 0.4 * _nz(IR)
    return cond, score


def s_oversold_snap(F, U, IR) -> Signal:
    """短线错杀反抽：3日急跌≤-7% 或 RSI6≤22，当日止跌缩量收阳(或收在下影上方)，大趋势仍在MA120上方且ROE>0防踩雷。"""
    roe_ok = (F["roe_ann"] > 0.0) if "roe_ann" in F else U
    cond = (
        U & roe_ok
        & ((F["ret3"] <= -7.0) | (F["rsi6"] <= 22.0))
        & (F["_close"] > F["ma120"])
        & (F["pct"] > -1.0) & (F["pct"] < 5.0)
        & (F["rangepos"] >= 0.55)
        & (F["vr5"] <= 1.3)
    )
    score = 0.5 * _nz(1.0 - _r(F["ret3"].where(cond))) + 0.3 * _nz(IR) + 0.2 * _nz(_r(F["rangepos"].where(cond)))
    return cond, score


def w_lowvol_quality(F, U, IR) -> Signal:
    """低波质量波段：ROE≥8%且净利正增长，站上MA60且60日波动率最低35%，20日涨幅温和(-5%~+10%绝不追暴涨)，叠加低拥挤行业。"""
    if "roe_ann" not in F:
        return U & False, U.astype("float32") * 0
    vol_rk = _r(F["vol60"].where(U))
    cond = (
        U
        & (F["roe_ann"] >= 8.0) & (F["yoy_np"] >= 5.0)
        & (F["_close"] > F["ma60"]) & (F["ma60"] > F["ma120"])
        & (vol_rk <= 0.35)
        & (F["ret20"] >= -5.0) & (F["ret20"] <= 10.0)
        & (F["ret5"] < 6.0)
    )
    score = 0.4 * _nz(1.0 - vol_rk.where(cond)) + 0.35 * _nz(IR) + 0.25 * _nz(_r(F["roe_ann"].where(cond)))
    return cond, score


def m_lowvol_value(F, U, IR) -> Signal:
    """低波质优中线：ROE≥12%、营收与净利双正增长、60日低波(前30%)、距年高回撤≤22%且趋势稳健。"""
    if "roe_ann" not in F:
        return U & False, U.astype("float32") * 0
    vol_rk = _r(F["vol60"].where(U))
    cond = (
        U
        & (F["roe_ann"] >= 12.0) & (F["yoy_rev"] >= 0.0) & (F["yoy_np"] >= 5.0)
        & (vol_rk <= 0.30)
        & (F["dd250"] >= -22.0)
        & (F["_close"] > F["ma250"])
    )
    score = 0.45 * _nz(_r(F["roe_ann"].where(cond))) + 0.35 * _nz(1.0 - vol_rk.where(cond)) + 0.20 * _nz(IR)
    return cond, score


BOATS: Dict[str, Dict] = {
    "S1": {"boat": "短线船", "name": "放量突破", "fn": s_breakout, "family": "short"},
    "S2": {"boat": "短线船", "name": "强势回踩", "fn": s_pullback, "family": "short"},
    "S3": {"boat": "短线船", "name": "低位首板", "fn": s_first_board, "family": "short"},
    "S4": {"boat": "短线船", "name": "缩量错杀", "fn": s_oversold_snap, "family": "short"},
    "W1": {"boat": "波段船", "name": "趋势动量", "fn": w_trend, "family": "swing"},
    "W2": {"boat": "波段船", "name": "底部启动", "fn": w_bottom, "family": "swing"},
    "W3": {"boat": "波段船", "name": "超跌反弹", "fn": w_oversold, "family": "swing"},
    "W4": {"boat": "波段船", "name": "低波质量", "fn": w_lowvol_quality, "family": "swing"},
    "M1": {"boat": "中线船", "name": "质量成长", "fn": m_quality, "family": "mid"},
    "M2": {"boat": "中线船", "name": "业绩拐点", "fn": m_turnaround, "family": "mid"},
    "M3": {"boat": "中线船", "name": "低波质优", "fn": m_lowvol_value, "family": "mid"},
}

FAMILY_HORIZONS = {"short": (1, 2, 3, 5), "swing": (3, 5, 10, 20), "mid": (20, 40, 60)}


def pick_top(cond: pd.DataFrame, score: pd.DataFrame, k: int = 5) -> List[Tuple[str, str, float]]:
    s = score.where(cond)
    out = []
    for d, row in s.iterrows():
        row = row.dropna()
        if row.empty:
            continue
        top = row.nlargest(k)
        out.extend((d, code, float(v)) for code, v in top.items())
    return out
