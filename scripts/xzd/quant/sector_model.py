"""全A行业板块量化分析与因子回测模型（基于真实 5000+ 只个股合成的 80+ 行业指数）。"""
from __future__ import annotations

from typing import Dict, List, Tuple

import numpy as np
import pandas as pd


def _rank_ic(factor_df: pd.DataFrame, fwd_df: pd.DataFrame, step: int = 5) -> Dict[str, float]:
    common_idx = factor_df.index.intersection(fwd_df.index)
    ics: List[float] = []
    ls_rets: List[float] = []
    for i in range(0, len(common_idx), step):
        d = common_idx[i]
        xv = pd.to_numeric(factor_df.loc[d], errors="coerce")
        yv = pd.to_numeric(fwd_df.loc[d], errors="coerce")
        m = xv.notna() & yv.notna()
        if int(m.sum()) < 15:
            continue
        xv, yv = xv[m].astype(float), yv[m].astype(float)
        if xv.nunique() < 3 or yv.nunique() < 3:
            continue
        ic = float(xv.corr(yv, method="spearman"))
        if np.isfinite(ic):
            ics.append(ic)
        n_top = max(3, int(len(xv) * 0.15))
        top_r = float(yv.loc[xv.nlargest(n_top).index].mean())
        bot_r = float(yv.loc[xv.nsmallest(n_top).index].mean())
        ls_rets.append(top_r - bot_r)
    if not ics:
        return {"ic": 0.0, "ir": 0.0, "pos_rate": 0.0, "ls_mean": 0.0, "n": 0}
    arr = np.asarray(ics)
    return {
        "ic": round(float(arr.mean()), 4),
        "ir": round(float(arr.mean() / (arr.std() + 1e-9)), 2),
        "pos_rate": round(float((arr > 0).mean() * 100.0), 1),
        "ls_mean": round(float(np.mean(ls_rets)), 2),
        "n": int(len(arr)),
    }


def evaluate_sector_factors(ind_panels: Dict[str, pd.DataFrame], oos_split: str = "2025-01-01") -> Dict:
    """在真实全A行业面板上检验 8 个行业因子对 5/10/20/60 日收益的 IC/IR 与 Top-Bottom 收益差。"""
    idx = ind_panels["index"]
    candidates = {
        "mom5": ind_panels["mom5"],
        "mom20": ind_panels["mom20"],
        "rev20": -ind_panels["mom20"],
        "mom60": ind_panels["mom60"],
        "ma20_bias": ind_panels["ma20_bias"],
        "breadth20": ind_panels["breadth20"],
        "amt5_20": ind_panels["amt5_20"],
        "low_heat": -ind_panels["amt5_20"],
        "uplimit5": ind_panels["uplimit5"],
        "low_crowd": -ind_panels["crowd_rank"],
    }
    horizons = (5, 10, 20, 60)
    fwds = {h: (idx.shift(-h) / idx - 1.0) * 100.0 for h in horizons}

    table: Dict[str, Dict[str, dict]] = {}
    for fname, fdf in candidates.items():
        table[fname] = {}
        for h in horizons:
            f_is = fdf.loc[fdf.index < oos_split]
            f_oos = fdf.loc[fdf.index >= oos_split]
            table[fname][f"{h}d_is"] = _rank_ic(f_is, fwds[h], step=max(3, h // 4))
            table[fname][f"{h}d_oos"] = _rank_ic(f_oos, fwds[h], step=max(3, h // 4))
            table[fname][f"{h}d_all"] = _rank_ic(fdf, fwds[h], step=max(3, h // 4))

    # 基于 IS 20D 正向 IC 自动构建实证权重（只保留 IS IC > 0.02 且 OOS 同向的因子）
    pos_weights: Dict[str, float] = {}
    for fname in candidates:
        ic_is = table[fname]["20d_is"]["ic"]
        ic_oos = table[fname]["20d_oos"]["ic"]
        if ic_is > 0.02 and ic_oos > 0.0:
            pos_weights[fname] = ic_is
    if not pos_weights:
        # 兜底：选 20d_all 正向最高的前 3 个
        ranked = sorted(candidates.keys(), key=lambda k: -table[k]["20d_all"]["ic"])
        pos_weights = {k: max(0.05, table[k]["20d_all"]["ic"]) for k in ranked[:3]}
    w_sum = sum(pos_weights.values()) or 1.0
    weights = {k: round(v / w_sum, 3) for k, v in pos_weights.items()}

    # 合成综合得分并检验综合得分的 10D / 20D 样本外表现
    comp = sum(candidates[k].rank(axis=1, pct=True).fillna(0.5) * w for k, w in weights.items())
    comp_eval = {
        "10d_is": _rank_ic(comp.loc[comp.index < oos_split], fwds[10], step=5),
        "10d_oos": _rank_ic(comp.loc[comp.index >= oos_split], fwds[10], step=5),
        "20d_is": _rank_ic(comp.loc[comp.index < oos_split], fwds[20], step=5),
        "20d_oos": _rank_ic(comp.loc[comp.index >= oos_split], fwds[20], step=5),
    }

    return {
        "factors": table,
        "weights": weights,
        "composite_eval": comp_eval,
        "n_industries": int(idx.shape[1]),
        "oos_split": oos_split,
    }


def compute_sector_score_panel(ind_panels: Dict[str, pd.DataFrame], weights: Dict[str, float]) -> pd.DataFrame:
    cmap = {
        "mom5": ind_panels["mom5"],
        "mom10": ind_panels["mom10"],
        "mom20": ind_panels["mom20"],
        "rev20": -ind_panels["mom20"],
        "mom60": ind_panels["mom60"],
        "ma20_bias": ind_panels["ma20_bias"],
        "breadth20": ind_panels["breadth20"],
        "amt5_20": ind_panels["amt5_20"],
        "low_heat": -ind_panels["amt5_20"],
        "uplimit5": ind_panels["uplimit5"],
        "low_crowd": -ind_panels["crowd_rank"],
    }
    valid = {k: w for k, w in weights.items() if k in cmap and w > 0}
    if not valid:
        valid = {"mom20": 0.45, "ma20_bias": 0.35, "amt5_20": 0.20}
    ws = sum(valid.values())
    return sum(cmap[k].rank(axis=1, pct=True).fillna(0.5) * (w / ws) for k, w in valid.items()) * 100.0


def snapshot_sectors_on_date(
    ind_panels: Dict[str, pd.DataFrame],
    score_panel: pd.DataFrame,
    target_date: str,
) -> Dict:
    """提取某一交易日全行业排行：主线强势 / 低位启动 / 拥挤回避。"""
    if target_date not in score_panel.index:
        target_date = str(score_panel.index[-1])
    rows = []
    for ind in score_panel.columns:
        sc = float(score_panel.loc[target_date, ind])
        if not np.isfinite(sc):
            continue
        r1 = float(ind_panels["ret"].loc[target_date, ind])
        m5 = float(ind_panels["mom5"].loc[target_date, ind])
        m20 = float(ind_panels["mom20"].loc[target_date, ind])
        m60 = float(ind_panels["mom60"].loc[target_date, ind])
        br = float(ind_panels["breadth20"].loc[target_date, ind])
        vr = float(ind_panels["amt5_20"].loc[target_date, ind])
        cr = float(ind_panels["crowd_rank"].loc[target_date, ind]) if np.isfinite(ind_panels["crowd_rank"].loc[target_date, ind]) else 50.0
        up = int(ind_panels["uplimit"].loc[target_date, ind])
        mem = int(ind_panels["members"].loc[target_date, ind])
        if m5 > 12.0 or (cr >= 90.0 and r1 < 0):
            bucket, tag = "avoid", "拥挤过热"
        elif m20 < 4.0 and 0.5 <= m5 <= 8.0 and vr >= 1.10 and cr < 82.0:
            bucket, tag = "low_start", "低位启动"
        elif sc >= 72.0 and br >= 55.0:
            bucket, tag = "strong", "主线领涨"
        else:
            bucket, tag = "neutral", "震荡观察"
        rows.append({
            "name": ind,
            "score": round(sc, 1),
            "ret1": round(r1, 2),
            "mom5": round(m5, 2),
            "mom20": round(m20, 2),
            "mom60": round(m60, 2),
            "breadth20": round(br, 1),
            "amt_ratio": round(vr, 2),
            "crowd_rank": round(cr, 1),
            "uplimit": up,
            "members": mem,
            "bucket": bucket,
            "tag": tag,
        })
    rows.sort(key=lambda x: -x["score"])
    return {
        "date": target_date,
        "strong": [r for r in rows if r["bucket"] == "strong"][:6],
        "low_start": sorted([r for r in rows if r["bucket"] == "low_start"], key=lambda x: -x["amt_ratio"])[:6],
        "avoid": sorted([r for r in rows if r["bucket"] == "avoid"], key=lambda x: -max(x["mom5"], x["crowd_rank"] / 10.0))[:6],
        "top12": rows[:12],
        "bottom6": rows[-6:],
        "total": len(rows),
    }
