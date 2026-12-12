"""可回放的大盘温度计（全A面板逐日重建，2022 起任意一天都能复算）。

六个分项（全部来自全A日K，避免依赖只有近期才有的数据源）：
  1 赚钱效应   上涨家数占比（5日均）
  2 趋势广度   站上MA20占比 与 站上MA60占比
  3 涨跌停     ln(涨停+1) - ln(跌停+1)
  4 新高新低   创60日新高占比 - 创60日新低占比
  5 量能       全A成交额 / 60日均额
  6 指数动能   全A等权指数 20日收益 / 60日波动
每个分项取过去 250 日滚动分位（0~100），加权得到温度 0~100。
温区：冰点 <20 · 低温 20~40 · 常温 40~60 · 偏热 60~80 · 过热 ≥80
趋势：等权指数相对 MA60 与 MA60 斜率 → 上升 / 震荡 / 下降
"""
from __future__ import annotations

from typing import Dict

import numpy as np
import pandas as pd

ZONES = [(0, 20, "冰点"), (20, 40, "低温"), (40, 60, "常温"), (60, 80, "偏热"), (80, 101, "过热")]
ZONE_ORDER = [z[2] for z in ZONES]

WEIGHTS = {
    "breadth": 0.20,
    "trend_breadth": 0.20,
    "limit": 0.15,
    "hilo": 0.15,
    "volume": 0.15,
    "momentum": 0.15,
}


def zone_of(t: float) -> str:
    if t is None or not np.isfinite(t):
        return "未知"
    for lo, hi, nm in ZONES:
        if lo <= t < hi:
            return nm
    return ZONES[-1][2]


def limit_thresholds(codes) -> pd.Series:
    th = []
    for c in codes:
        s = c[-6:]
        th.append(19.5 if s.startswith(("300", "301", "688", "689")) else 9.7)
    return pd.Series(th, index=codes, dtype="float32")


def _roll_pct(s: pd.Series, win: int = 250, minp: int = 120) -> pd.Series:
    return s.rolling(win, min_periods=minp).apply(lambda a: (a[:-1] < a[-1]).mean() * 100.0 + (a[:-1] == a[-1]).mean() * 50.0, raw=True)


def compute_components(panel: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    c = panel["close"]
    h = panel["high"]
    l = panel["low"]
    amt = panel["amount"]
    valid = c.notna()
    pct = c.pct_change(fill_method=None) * 100.0
    n_valid = valid.sum(axis=1).replace(0, np.nan)

    up_ratio = (pct > 0).sum(axis=1) / pct.notna().sum(axis=1).replace(0, np.nan) * 100.0
    ma20 = c.rolling(20, min_periods=15).mean()
    ma60 = c.rolling(60, min_periods=45).mean()
    above20 = (c > ma20).sum(axis=1) / ma20.notna().sum(axis=1).replace(0, np.nan) * 100.0
    above60 = (c > ma60).sum(axis=1) / ma60.notna().sum(axis=1).replace(0, np.nan) * 100.0

    th = limit_thresholds(c.columns)
    is_up_lim = pct.ge(th, axis=1) & (c >= h * 0.999)
    is_dn_lim = pct.le(-th, axis=1) & (c <= l * 1.001)
    n_up = is_up_lim.sum(axis=1)
    n_dn = is_dn_lim.sum(axis=1)

    hh60 = h.rolling(60, min_periods=40).max()
    ll60 = l.rolling(60, min_periods=40).min()
    new_hi = (h >= hh60).sum(axis=1) / hh60.notna().sum(axis=1).replace(0, np.nan) * 100.0
    new_lo = (l <= ll60).sum(axis=1) / ll60.notna().sum(axis=1).replace(0, np.nan) * 100.0

    tot_amt = amt.sum(axis=1, min_count=100)
    vol_ratio = tot_amt / tot_amt.rolling(60, min_periods=30).mean()

    # 全A等权指数（日收益截面均值，单日裁剪防坏点）
    ew_ret = pct.clip(-21, 21).mean(axis=1) / 100.0
    ew_idx = (1.0 + ew_ret.fillna(0)).cumprod()
    mom20 = ew_idx / ew_idx.shift(20) - 1.0
    vol60 = ew_ret.rolling(60, min_periods=40).std() * np.sqrt(20)
    mom_adj = mom20 / vol60.replace(0, np.nan)

    comp = pd.DataFrame({
        "up_ratio": up_ratio,
        "up_ratio_5": up_ratio.rolling(5, min_periods=3).mean(),
        "above_ma20": above20,
        "above_ma60": above60,
        "n_uplimit": n_up,
        "n_dnlimit": n_dn,
        "new_hi_pct": new_hi,
        "new_lo_pct": new_lo,
        "amount_yi": tot_amt / 1e8,
        "vol_ratio": vol_ratio,
        "ew_index": ew_idx,
        "ew_ret": ew_ret * 100.0,
        "mom20": mom20 * 100.0,
        "mom_adj": mom_adj,
        "n_stocks": n_valid,
    })
    return comp


def compute_temperature(comp: pd.DataFrame) -> pd.DataFrame:
    raw = pd.DataFrame({
        "breadth": comp["up_ratio_5"],
        "trend_breadth": 0.5 * comp["above_ma20"] + 0.5 * comp["above_ma60"],
        "limit": np.log1p(comp["n_uplimit"]) - np.log1p(comp["n_dnlimit"]),
        "hilo": comp["new_hi_pct"] - comp["new_lo_pct"],
        "volume": np.log(comp["vol_ratio"]),
        "momentum": comp["mom_adj"],
    })
    pctl = raw.apply(_roll_pct)
    temp = sum(pctl[k] * w for k, w in WEIGHTS.items())
    out = comp.copy()
    for k in WEIGHTS:
        out[f"p_{k}"] = pctl[k]
    out["temperature"] = temp
    out["temp_ma5"] = temp.rolling(5, min_periods=3).mean()
    out["zone"] = out["temperature"].map(zone_of)

    idx = comp["ew_index"]
    ma60 = idx.rolling(60, min_periods=45).mean()
    slope = ma60 / ma60.shift(10) - 1.0
    trend = np.where((idx > ma60) & (slope > 0.002), "上升",
                     np.where((idx < ma60) & (slope < -0.002), "下降", "震荡"))
    out["trend"] = pd.Series(trend, index=idx.index).where(ma60.notna(), "未知")
    out["ew_ma60_bias"] = (idx / ma60 - 1.0) * 100.0
    return out


def forward_index_returns(temp: pd.DataFrame, horizons=(1, 5, 10, 20)) -> pd.DataFrame:
    idx = temp["ew_index"]
    out = temp[["temperature", "zone", "trend"]].copy()
    for h in horizons:
        out[f"fwd{h}"] = (idx.shift(-h) / idx - 1.0) * 100.0
    return out
