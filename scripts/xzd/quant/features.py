"""个股/行业特征（全部为 T 日收盘可得，无未来函数）。"""
from __future__ import annotations

from typing import Dict, Optional

import numpy as np
import pandas as pd

from xzd.quant.temperature import limit_thresholds


def _rank_pct(df: pd.DataFrame) -> pd.DataFrame:
    return df.rank(axis=1, pct=True)


def rsi(close: pd.DataFrame, n: int = 6) -> pd.DataFrame:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    return 100.0 - 100.0 / (1.0 + up / dn.replace(0, np.nan))


def compute_features(panel: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
    o, h, l, c, v, a = (panel[k] for k in ("open", "high", "low", "close", "volume", "amount"))
    F: Dict[str, pd.DataFrame] = {}
    prev_c = c.shift(1)
    F["pct"] = (c / prev_c - 1.0) * 100.0
    for n in (3, 5, 10, 20, 60, 120, 250):
        F[f"ret{n}"] = (c / c.shift(n) - 1.0) * 100.0
    for n in (5, 10, 20, 60, 120, 250):
        F[f"ma{n}"] = c.rolling(n, min_periods=int(n * 0.8)).mean()
    F["vol_ma5_prev"] = v.shift(1).rolling(5, min_periods=4).mean()
    F["vr5"] = v / F["vol_ma5_prev"]
    F["amt20"] = a.rolling(20, min_periods=15).mean()
    F["amt5_20"] = a.rolling(5, min_periods=4).mean() / F["amt20"]
    F["vol3_20"] = v.rolling(3, min_periods=3).mean() / v.rolling(20, min_periods=15).mean()
    F["hh20_prev"] = h.shift(1).rolling(20, min_periods=15).max()
    F["hh120"] = h.rolling(120, min_periods=90).max()
    F["hh250"] = h.rolling(250, min_periods=180).max()
    F["dd250"] = (c / F["hh250"] - 1.0) * 100.0
    F["rsi6"] = rsi(c, 6)
    rng = (h - l).replace(0, np.nan)
    F["rangepos"] = ((c - l) / rng).fillna(0.5)
    dret = c.pct_change(fill_method=None)
    F["vol20"] = dret.rolling(20, min_periods=15).std() * np.sqrt(252) * 100.0
    F["vol60"] = dret.rolling(60, min_periods=45).std() * np.sqrt(252) * 100.0
    F["age"] = c.notna().cumsum()
    th = limit_thresholds(c.columns)
    F["is_uplimit"] = F["pct"].ge(th, axis=1) & (c >= h * 0.999)
    F["is_dnlimit"] = F["pct"].le(-th, axis=1) & (c <= l * 1.001)
    F["prev_uplimit"] = F["is_uplimit"].shift(1, fill_value=False)
    F["limit_th"] = pd.DataFrame(np.broadcast_to(th.values, c.shape), index=c.index, columns=c.columns)
    above60 = (c > F["ma60"]).astype("float32")
    F["below60_recent"] = (1.0 - above60).shift(1).rolling(8, min_periods=5).max()
    return F


def universe_mask(panel: Dict[str, pd.DataFrame], F: Dict[str, pd.DataFrame], names: Dict[str, str],
                  min_amt: float = 1e8, min_age: int = 120) -> pd.DataFrame:
    c = panel["close"]
    cols = c.columns
    st = pd.Series([("ST" in str(names.get(x, "")).upper()) or ("退" in str(names.get(x, ""))) for x in cols], index=cols)
    board_ok = pd.Series([not x[-6:].startswith(("8", "4", "92")) for x in cols], index=cols)
    keep = (~st) & board_ok
    m = c.notna() & (panel["volume"] > 0) & (F["age"] >= min_age) & (F["amt20"] >= min_amt) & (c >= 2.0)
    return m & pd.DataFrame(np.broadcast_to(keep.values, c.shape), index=c.index, columns=cols)


# ---------------------------------------------------------------------------
# PIT 基本面：按公告日生效、向前填充到交易日
# ---------------------------------------------------------------------------

def pit_fundamentals(fund: pd.DataFrame, dates: pd.Index, codes: pd.Index) -> Dict[str, pd.DataFrame]:
    from xzd.quant.data import to_tq_code
    out: Dict[str, pd.DataFrame] = {}
    if fund is None or fund.empty:
        return out
    f = fund.copy()
    f["code"] = f["SECURITY_CODE"].map(to_tq_code)
    f = f[f["code"].isin(codes)]
    f = f.dropna(subset=["NOTICE_DATE"]).sort_values(["code", "REPORTDATE", "NOTICE_DATE"])
    f = f.drop_duplicates(["code", "REPORTDATE"], keep="last")
    q = f["REPORTDATE"].str[5:7].map({"03": 4.0, "06": 2.0, "09": 4.0 / 3.0, "12": 1.0})
    f["roe_ann"] = pd.to_numeric(f["WEIGHTAVG_ROE"], errors="coerce") * q
    f["yoy_rev"] = pd.to_numeric(f["YSTZ"], errors="coerce")
    f["yoy_np"] = pd.to_numeric(f["SJLTZ"], errors="coerce")
    f["eps"] = pd.to_numeric(f.get("BASIC_EPS"), errors="coerce") if "BASIC_EPS" in f else np.nan
    f["gm"] = pd.to_numeric(f.get("XSMLL"), errors="coerce") if "XSMLL" in f else np.nan
    f = f.sort_values(["code", "REPORTDATE"])
    f["yoy_np_prev"] = f.groupby("code")["yoy_np"].shift(1)
    # 同一公告日可能披露多期：以最新报告期为准
    f = f.sort_values(["code", "NOTICE_DATE", "REPORTDATE"]).drop_duplicates(["code", "NOTICE_DATE"], keep="last")
    didx = pd.Index(dates)
    for col in ("roe_ann", "yoy_rev", "yoy_np", "yoy_np_prev", "eps", "gm"):
        pv = f.pivot_table(index="NOTICE_DATE", columns="code", values=col, aggfunc="last")
        # 公告日当天盘后才可用 → 次一交易日生效
        pv.index = pd.Index(pv.index)
        all_idx = pv.index.union(didx).sort_values()
        pv = pv.reindex(all_idx).ffill().shift(1)
        out[col] = pv.reindex(didx).reindex(columns=codes).astype("float32")
    return out


# ---------------------------------------------------------------------------
# 行业等权指数与行业特征
# ---------------------------------------------------------------------------

def industry_panels(F: Dict[str, pd.DataFrame], panel: Dict[str, pd.DataFrame], ind_map: Dict[str, str],
                    min_members: int = 8) -> Dict[str, pd.DataFrame]:
    c = panel["close"]
    pct = F["pct"].clip(-21, 21)
    base = (F["age"] >= 60) & c.notna()
    ind = pd.Series({k: ind_map.get(k) for k in c.columns}).dropna()
    groups = ind.groupby(ind).groups
    rets, breadth, upl, amt, mem = {}, {}, {}, {}, {}
    above20 = (c > F["ma20"])
    for name, codes in groups.items():
        codes = [x for x in codes if x in c.columns]
        if len(codes) < min_members:
            continue
        m = base[codes]
        r = pct[codes].where(m)
        rets[name] = r.mean(axis=1)
        breadth[name] = above20[codes].where(m).mean(axis=1) * 100.0
        upl[name] = F["is_uplimit"][codes].where(m).sum(axis=1)
        amt[name] = panel["amount"][codes].where(m).sum(axis=1)
        mem[name] = m.sum(axis=1)
    R = pd.DataFrame(rets)
    idx = (1.0 + R.fillna(0) / 100.0).cumprod()
    A = pd.DataFrame(amt)
    share = A.div(A.sum(axis=1), axis=0)
    out = {
        "ret": R,
        "index": idx,
        "breadth20": pd.DataFrame(breadth),
        "uplimit": pd.DataFrame(upl),
        "amount": A,
        "amt_share": share,
        "members": pd.DataFrame(mem),
    }
    for n in (5, 10, 20, 60, 120):
        out[f"mom{n}"] = (idx / idx.shift(n) - 1.0) * 100.0
    ma20 = idx.rolling(20, min_periods=15).mean()
    out["ma20_bias"] = (idx / ma20 - 1.0) * 100.0
    out["amt5_20"] = A.rolling(5, min_periods=4).mean() / A.rolling(20, min_periods=15).mean()
    sh3 = share.rolling(3, min_periods=2).mean()
    out["crowd_rank"] = sh3.rolling(120, min_periods=60).apply(lambda x: (x[:-1] <= x[-1]).mean() * 100.0, raw=True)
    out["uplimit_share"] = out["uplimit"] / out["members"].replace(0, np.nan) * 100.0
    out["uplimit5"] = out["uplimit_share"].rolling(5, min_periods=3).mean()
    return out


def stock_industry_rank(ind_score: pd.DataFrame, codes: pd.Index, ind_map: Dict[str, str]) -> pd.DataFrame:
    """把行业得分（日×行业，0~1 分位）映射到个股（日×股票）。"""
    rk = ind_score.rank(axis=1, pct=True)
    cols = {}
    for code in codes:
        nm = ind_map.get(code)
        if nm in rk.columns:
            cols[code] = rk[nm]
    df = pd.DataFrame(cols, index=ind_score.index).reindex(columns=codes)
    return df.astype("float32")
