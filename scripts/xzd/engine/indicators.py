"""纯 Python 客观技术指标、贝叶斯阈值收缩与影子观测因子。"""
from __future__ import annotations

import datetime
import math
from typing import Any, Dict, List, Optional, Tuple


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def sma(vals: List[float], n: int) -> Optional[float]:
    if len(vals) < n or n <= 0:
        return None
    return sum(vals[-n:]) / float(n)


def ema_series(vals: List[float], n: int) -> List[float]:
    if not vals:
        return []
    k = 2.0 / (n + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def rsi_wilder(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas[:period]]
    losses = [max(-d, 0.0) for d in deltas[:period]]
    avg_g = sum(gains) / period
    avg_l = sum(losses) / period
    for d in deltas[period:]:
        avg_g = (avg_g * (period - 1) + max(d, 0.0)) / period
        avg_l = (avg_l * (period - 1) + max(-d, 0.0)) / period
    if avg_l == 0:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - 100.0 / (1.0 + rs), 2)


def macd(closes: List[float], fast: int = 12, slow: int = 26,
         signal: int = 9) -> Optional[Tuple[float, float, float]]:
    if len(closes) < slow + signal:
        return None
    e_fast = ema_series(closes, fast)
    e_slow = ema_series(closes, slow)
    dif_series = [f - s for f, s in zip(e_fast, e_slow)]
    dea_series = ema_series(dif_series, signal)
    dif = dif_series[-1]
    dea = dea_series[-1]
    hist = (dif - dea) * 2.0
    return round(dif, 4), round(dea, 4), round(hist, 4)


def bollinger_pct_b(closes: List[float], period: int = 20,
                    k: float = 2.0) -> Optional[Tuple[float, float, float, float]]:
    if len(closes) < period:
        return None
    win = closes[-period:]
    mid = sum(win) / period
    var = sum((x - mid) ** 2 for x in win) / period
    std = math.sqrt(var)
    upper = mid + k * std
    lower = mid - k * std
    if upper == lower:
        pct_b = 0.5
    else:
        pct_b = (closes[-1] - lower) / (upper - lower)
    return round(upper, 2), round(mid, 2), round(lower, 2), round(pct_b, 4)


def percentile(vals: List[float], p: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return float(s[0])
    idx = (len(s) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = min(len(s) - 1, lo + 1)
    frac = idx - lo
    return float(s[lo] + (s[hi] - s[lo]) * frac)


def percentile_rank(hist: List[float], cur: float) -> Optional[float]:
    if not hist:
        return None
    return round(100.0 * sum(1 for v in hist if v <= cur) / len(hist), 1)


def shrunk_thresholds(
    hist_si: List[float],
    prior: Tuple[float, float, float] = (30.0, 70.0, 80.0),
    min_n: int = 20,
    full_n: int = 120,
    window: int = 250,
    guardrails: Optional[Dict[str, List[float]]] = None,
) -> Dict[str, Any]:
    """小样本贝叶斯向先验收缩标定 + 护栏（防样本过少或单边市导致 P85 < 70 漂移）。"""
    sample = [float(x) for x in hist_si if x is not None][-window:]
    n = len(sample)
    p15_0, hot_0, p85_0 = prior

    if n < min_n:
        return {
            "p15": round(p15_0, 2),
            "hot": round(hot_0, 2),
            "p85": round(p85_0, 2),
            "calibrated": False,
            "samples": n,
            "shrinkage_w": 0.0,
            "note": f"绝对先验阈值（同口径有效样本 {n} < {min_n}，启用 30/70/80 先验）",
        }

    emp_p15 = percentile(sample, 15) or p15_0
    emp_hot = percentile(sample, 70) or hot_0
    emp_p85 = percentile(sample, 85) or p85_0

    w = clamp((n - min_n) / float(max(1, full_n - min_n)), 0.0, 1.0)
    p15 = (1.0 - w) * p15_0 + w * emp_p15
    hot = (1.0 - w) * hot_0 + w * emp_hot
    p85 = (1.0 - w) * p85_0 + w * emp_p85

    g = guardrails or {"p15": [22.0, 38.0], "hot": [60.0, 75.0], "p85": [72.0, 86.0]}
    p15 = clamp(p15, g["p15"][0], g["p15"][1])
    hot = clamp(hot, g["hot"][0], g["hot"][1])
    p85 = clamp(p85, g["p85"][0], g["p85"][1])

    # 强制严格单调有序与最小间距
    hot = max(hot, p15 + 15.0)
    p85 = max(p85, hot + 5.0)

    calibrated = n >= full_n
    tag = "完全经验标定" if calibrated else f"贝叶斯收缩标定(w={w:.2f})"
    return {
        "p15": round(p15, 2),
        "hot": round(hot, 2),
        "p85": round(p85, 2),
        "calibrated": calibrated,
        "samples": n,
        "shrinkage_w": round(w, 2),
        "note": f"{tag}（近{n}日 v2.0-open 样本；P15={p15:.1f}/HOT={hot:.1f}/P85={p85:.1f}）",
    }


def compute_weekly_ma5(daily_bars: List[Dict[str, Any]], target_date: str) -> Dict[str, Any]:
    """补充 G-2 周线 MA5 影子指标：只取已收完的完整自然周（周五收盘后更新）。"""
    bars = sorted((b for b in daily_bars if b["date"] <= target_date), key=lambda x: x["date"])
    if not bars:
        return {"status": "未取得", "weighted": False}

    # 按 ISO (year, week) 聚合每周 OHLC
    weeks: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
    for b in bars:
        dt = datetime.datetime.strptime(b["date"], "%Y-%m-%d").date()
        yw = dt.isocalendar()[:2]
        weeks.setdefault(yw, []).append(b)

    ordered_keys = sorted(weeks.keys())
    # 若最后一个自然周的末日与 target_date 相等且不是周五（weekday!=4），则该周未收完，剔除
    last_yw = ordered_keys[-1]
    last_bar_date = datetime.datetime.strptime(weeks[last_yw][-1]["date"], "%Y-%m-%d").date()
    partial_dropped = False
    if weeks[last_yw][-1]["date"] == target_date and last_bar_date.weekday() < 4:
        ordered_keys = ordered_keys[:-1]
        partial_dropped = True

    if len(ordered_keys) < 6:
        return {"status": "样本不足", "weighted": False}

    wk_rows = []
    for yw in ordered_keys:
        wb = weeks[yw]
        wk_rows.append({
            "week_end": wb[-1]["date"],
            "close": wb[-1]["close"],
            "high": max(x["high"] for x in wb),
            "low": min(x["low"] for x in wb),
        })

    def _wma5(idx: int) -> float:
        return sum(wk_rows[j]["close"] for j in range(idx - 4, idx + 1)) / 5.0

    cur_wma5 = _wma5(len(wk_rows) - 1)
    prev_wma5 = _wma5(len(wk_rows) - 2)
    cur_close = wk_rows[-1]["close"]
    prev_close = wk_rows[-2]["close"]

    above_now = cur_close > cur_wma5
    above_prev = prev_close > prev_wma5
    consec = 0
    for idx in range(len(wk_rows) - 1, 3, -1):
        if wk_rows[idx]["close"] > _wma5(idx):
            consec += 1
        else:
            break

    highs_5w = [round(r["high"], 2) for r in wk_rows[-5:]]
    lower_highs = all(highs_5w[i] < highs_5w[i - 1] for i in range(1, len(highs_5w)))
    slope = round(cur_wma5 - prev_wma5, 2)
    dist_pct = round((cur_close / cur_wma5 - 1.0) * 100.0, 2)

    return {
        "status": "有效站上" if consec >= 2 else ("初站上待确认" if above_now else "位于下方"),
        "week_end_date": wk_rows[-1]["week_end"],
        "partial_week_dropped": partial_dropped,
        "week_close": round(cur_close, 2),
        "wma5": round(cur_wma5, 2),
        "dist_pct": dist_pct,
        "above": above_now,
        "above_2w": bool(above_now and above_prev),
        "consecutive_weeks_above": consec,
        "slope": slope,
        "highs_5w": highs_5w,
        "lower_highs": lower_highs,
        "weighted": False,
    }


def compute_z_factor(qz_bars: List[Dict[str, Any]], sh_bars: List[Dict[str, Any]],
                     target_date: str) -> Dict[str, Any]:
    """Z 因子（影子）：中金公司 sh601995 收盘跌幅 <= -9.5% → 第二轮反弹观察窗口。"""
    qz = sorted((b for b in (qz_bars or []) if b["date"] <= target_date), key=lambda x: x["date"], reverse=True)
    if len(qz) < 5 or qz[0]["date"] != target_date:
        return {
            "status": "未取得", "z": None, "code": "sh601995", "name": "中金公司",
            "weighted": False,
            "note": f"缺 {target_date} 中金公司 K 线（首根={qz[0]['date'] if qz else None}），因子未计算",
        }
    hits = []
    for i in range(len(qz) - 1):
        cur, prev = qz[i], qz[i + 1]
        if prev["close"] <= 0:
            continue
        pct = (cur["close"] / prev["close"] - 1.0) * 100.0
        if pct <= -9.5:
            hits.append({"date": cur["date"], "pct": round(pct, 2), "close": cur["close"], "days_ago": i})

    if not hits:
        return {
            "status": "无信号", "z": 0.0, "code": "sh601995", "name": "中金公司",
            "close": qz[0]["close"], "limitdown_events": 0, "last": None, "weighted": False,
            "note": f"近 {len(qz)} 个交易日中金公司无收盘跌停（≤-9.5%）",
        }

    hit = hits[0]
    sh_map = {b["date"]: b["close"] for b in (sh_bars or [])}
    qz_gain = round((qz[0]["close"] / hit["close"] - 1.0) * 100.0, 2)
    sh_base = sh_map.get(hit["date"])
    sh_cur = sh_map.get(target_date)
    sh_gain = round((sh_cur / sh_base - 1.0) * 100.0, 2) if (sh_base and sh_cur) else None
    n_days = hit["days_ago"]
    if n_days <= 5:
        status, z_val = "强窗口", 1.0
    elif n_days <= 10:
        status, z_val = "窗口内", 0.5
    else:
        status, z_val = "已过期", 0.0

    sh_txt = f"、上证同期 {sh_gain:+.2f}%" if sh_gain is not None else ""
    note = (
        f"中金公司 {hit['date']} 收盘跌停 {hit['pct']:+.2f}%，距今 T+{n_days}；"
        f"中金自跌停收 {qz_gain:+.2f}%{sh_txt} → {status}"
    )
    return {
        "status": status, "z": z_val, "code": "sh601995", "name": "中金公司",
        "close": qz[0]["close"], "limitdown_events": len(hits),
        "last": hit["date"], "last_pct": hit["pct"], "days_since": n_days,
        "qz_gain": qz_gain, "sh_gain": sh_gain, "weighted": False, "note": note,
    }


def compute_style_spread(klines: Dict[str, List[Dict[str, Any]]], target_date: str) -> Optional[Dict[str, Any]]:
    """行业投顾增强（影子）：大盘（沪深300）vs 小微盘（中证1000）剪刀差。"""
    large = [b for b in (klines.get("sh000300") or klines.get("sh000001") or []) if b["date"] <= target_date]
    small = [b for b in (klines.get("sh000852") or klines.get("sz399006") or []) if b["date"] <= target_date]
    if len(large) < 6 or len(small) < 6 or large[-1]["date"] != target_date or small[-1]["date"] != target_date:
        return None
    l_1d = large[-1].get("pct") or 0.0
    s_1d = small[-1].get("pct") or 0.0
    l_5d = (large[-1]["close"] / large[-6]["close"] - 1.0) * 100.0
    s_5d = (small[-1]["close"] / small[-6]["close"] - 1.0) * 100.0
    diff_1d = round(s_1d - l_1d, 2)
    diff_5d = round(s_5d - l_5d, 2)

    if diff_1d <= -1.2:
        regime = "权重护盘/小盘承压"
    elif diff_1d >= 1.2:
        regime = "小盘成长占优"
    elif l_1d > 0.3 and s_1d > 0.3:
        regime = "大小盘共振走强"
    elif l_1d < -0.5 and s_1d < -0.5:
        regime = "全面偏弱"
    else:
        regime = "风格均衡"
    return {
        "large_name": "沪深300" if "sh000300" in klines else "上证指数",
        "small_name": "中证1000" if "sh000852" in klines else "创业板指",
        "large_1d": round(l_1d, 2),
        "small_1d": round(s_1d, 2),
        "spread_1d": diff_1d,
        "spread_5d": diff_5d,
        "regime": regime,
        "weighted": False,
    }


# ---------------------------------------------------------------------------
# v3.0 机构级量化引擎：波动率/ATR、双锚市场体制(3日迟滞)、广义券商出清、四维配置
# ---------------------------------------------------------------------------

def compute_realized_vol(bars: List[Dict[str, Any]], window: int = 20) -> Optional[float]:
    """计算近 window 日年化已实现波动率（小数形式，如 0.346 表示 34.6%）。"""
    if not bars or len(bars) < window + 1:
        return None
    sub = bars[-(window + 1):]
    rets: List[float] = []
    for i in range(1, len(sub)):
        p0, p1 = sub[i - 1].get("close"), sub[i].get("close")
        if p0 and p1 and p0 > 0:
            rets.append(p1 / p0 - 1.0)
    if len(rets) < max(5, window // 2):
        return None
    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    return round(math.sqrt(var) * math.sqrt(243.0), 4)


def compute_atr(bars: List[Dict[str, Any]], period: int = 14,
                trailing_mult: float = 1.8) -> Optional[Dict[str, Any]]:
    """计算 ATR(14) 及波动率归一化移动止盈/止损参考（解决固定百分比负凸性问题）。"""
    if not bars or len(bars) < period + 1:
        return None
    trs: List[float] = []
    sub = bars[-(period + 1):]
    for i in range(1, len(sub)):
        hi, lo, prev_c = sub[i]["high"], sub[i]["low"], sub[i - 1]["close"]
        tr = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        trs.append(tr)
    atr = sum(trs) / len(trs)
    cur_c = sub[-1]["close"]
    if cur_c <= 0:
        return None
    atr_pct = atr / cur_c * 100.0
    trailing_pct = round(clamp(atr_pct * trailing_mult, 3.0, 14.0), 2)
    stop_half = round(clamp(atr_pct * 2.0, 4.0, 10.0), 2)
    stop_clear = round(clamp(atr_pct * 3.0, 6.0, 12.0), 2)
    return {
        "atr": round(atr, 3),
        "atr_pct": round(atr_pct, 2),
        "trailing_stop_pct": trailing_pct,
        "stop_half_pct": stop_half,
        "stop_clear_pct": stop_clear,
    }


def compute_dual_anchor_regime(klines: Dict[str, List[Dict[str, Any]]], target_date: str,
                               hysteresis_days: int = 3) -> Dict[str, Any]:
    """v3.0 横轴 T：双锚市场体制（价值锚沪深300 + 成长锚创业板 vs MA60/MA20）+ N日迟滞确认防鞭打。"""
    val_bars = [b for b in (klines.get("sh000300") or klines.get("sh000001") or []) if b["date"] <= target_date]
    grow_bars = [b for b in (klines.get("sz399006") or klines.get("sh000688") or []) if b["date"] <= target_date]
    val_name = "沪深300" if klines.get("sh000300") else "上证指数"
    grow_name = "创业板指" if klines.get("sz399006") else "科创50"

    if len(val_bars) < 65 or val_bars[-1]["date"] != target_date:
        # 历史不足 65 日时的降级判定（用 MA20 近似）
        if len(val_bars) >= 25 and val_bars[-1]["date"] == target_date:
            vc = [b["close"] for b in val_bars]
            ma20 = sma(vc, 20) or vc[-1]
            reg = 1 if vc[-1] > ma20 * 1.01 else (-1 if vc[-1] < ma20 * 0.99 else 0)
            code = {1: "BULL", 0: "RANGE", -1: "BEAR"}[reg]
            label = {1: "牛市右侧", 0: "震荡箱体", -1: "熊市下行"}[reg]
            return {
                "regime": reg, "raw_regime": reg, "code": code, "label": label,
                "streak_days": hysteresis_days, "hysteresis_days": hysteresis_days,
                "pending_flip": False, "val_name": val_name, "grow_name": grow_name,
                "val_above_ma60": bool(vc[-1] > ma20), "grow_above_ma60": None,
                "summary": f"{label}（样本<65日，MA20降级判定）",
            }
        return {
            "regime": 0, "raw_regime": 0, "code": "RANGE", "label": "震荡箱体",
            "streak_days": 0, "hysteresis_days": hysteresis_days, "pending_flip": False,
            "val_name": val_name, "grow_name": grow_name,
            "val_above_ma60": None, "grow_above_ma60": None,
            "summary": "震荡箱体（K线不足，默认中性体制）",
        }

    val_map = {b["date"]: b["close"] for b in val_bars}
    grow_map = {b["date"]: b["close"] for b in grow_bars}
    if len(grow_bars) >= 65:
        common_dates = sorted(val_map.keys() & grow_map.keys())
        use_dual = bool(common_dates and common_dates[-1] == target_date and len(common_dates) >= 65)
    else:
        common_dates = []
        use_dual = False
    if not use_dual:
        common_dates = [b["date"] for b in val_bars]

    vc = [val_map[d] for d in common_dates]
    gc = [grow_map[d] for d in common_dates] if use_dual else vc

    def _raw_at(idx: int) -> Tuple[int, bool, bool]:
        v_ma20 = sum(vc[idx - 19:idx + 1]) / 20.0
        v_ma20_p5 = sum(vc[idx - 24:idx - 4]) / 20.0
        v_ma60 = sum(vc[idx - 59:idx + 1]) / 60.0
        v_up = (vc[idx] > v_ma60) and (v_ma20 >= v_ma20_p5)
        v_dn = (vc[idx] < v_ma60 * 0.99) and (vc[idx] < v_ma20)

        g_ma20 = sum(gc[idx - 19:idx + 1]) / 20.0
        g_ma60 = sum(gc[idx - 59:idx + 1]) / 60.0
        g_up = (gc[idx] > g_ma60) and (gc[idx] > g_ma20)
        g_dn = (gc[idx] < g_ma60 * 0.98) and (gc[idx] < g_ma20)

        if v_up or g_up:
            return 1, vc[idx] > v_ma60, gc[idx] > g_ma60
        if v_dn and g_dn:
            return -1, vc[idx] > v_ma60, gc[idx] > g_ma60
        return 0, vc[idx] > v_ma60, gc[idx] > g_ma60

    start_i = max(64, len(common_dates) - 45)
    confirmed, _, _ = _raw_at(start_i)
    cand = confirmed
    streak = hysteresis_days
    last_v60, last_g60 = False, False
    last_raw = confirmed

    for idx in range(start_i + 1, len(common_dates)):
        raw, v60, g60 = _raw_at(idx)
        last_raw, last_v60, last_g60 = raw, v60, g60
        if raw == cand:
            streak += 1
        else:
            cand = raw
            streak = 1
        if streak >= hysteresis_days:
            confirmed = cand

    code_map = {1: "BULL", 0: "RANGE", -1: "BEAR"}
    lbl_map = {1: "牛市右侧", 0: "震荡箱体", -1: "熊市下行"}
    pending = (last_raw != confirmed)
    pend_txt = f"（切向{lbl_map[last_raw]}确认中 {streak}/{hysteresis_days}日）" if pending else f"（已稳定确认 {streak} 日）"
    anchor_txt = f"{val_name}{'高于' if last_v60 else '低于'}MA60" + (
        f" · {grow_name}{'高于' if last_g60 else '低于'}MA60" if use_dual else ""
    )
    return {
        "regime": confirmed,
        "raw_regime": last_raw,
        "code": code_map[confirmed],
        "label": lbl_map[confirmed],
        "streak_days": streak,
        "hysteresis_days": hysteresis_days,
        "pending_flip": pending,
        "val_name": val_name,
        "grow_name": grow_name if use_dual else val_name,
        "val_above_ma60": bool(last_v60),
        "grow_above_ma60": bool(last_g60) if use_dual else None,
        "summary": f"{lbl_map[confirmed]}{pend_txt}｜{anchor_txt}",
    }


def compute_broker_flush(broker_bars: List[Dict[str, Any]], sh_bars: List[Dict[str, Any]],
                         target_date: str) -> Dict[str, Any]:
    """v3.0 广义券商出清因子（证券ETF 512880 单日<=-6% 或 3日<=-9%，弥补单股中金样本过少缺陷）。"""
    bars = [b for b in (broker_bars or []) if b["date"] <= target_date]
    if len(bars) < 6 or bars[-1]["date"] != target_date:
        return {"status": "未取得", "z": None, "code": "sh512880", "name": "证券ETF", "note": "缺证券ETF日K"}

    hits = []
    for i in range(3, len(bars)):
        c0 = bars[i]["close"]
        p1 = bars[i - 1]["close"]
        p3 = bars[i - 3]["close"]
        r1 = (c0 / p1 - 1.0) * 100.0 if p1 > 0 else 0.0
        r3 = (c0 / p3 - 1.0) * 100.0 if p3 > 0 else 0.0
        if r1 <= -6.0 or r3 <= -9.0:
            hits.append({"date": bars[i]["date"], "r1": round(r1, 2), "r3": round(r3, 2), "days_ago": len(bars) - 1 - i})
    if not hits:
        return {
            "status": "无信号", "z": 0.0, "code": "sh512880", "name": "证券ETF",
            "note": f"近 {len(bars)} 日证券ETF无极端出清（单日≤-6%或3日≤-9%）",
        }
    hit = hits[-1]
    n = hit["days_ago"]
    status, z_val = ("强窗口", 1.0) if n <= 5 else (("窗口内", 0.5) if n <= 10 else ("已过期", 0.0))
    return {
        "status": status, "z": z_val, "code": "sh512880", "name": "证券ETF",
        "last": hit["date"], "days_since": n, "r1": hit["r1"], "r3": hit["r3"],
        "note": f"证券ETF {hit['date']} 极端出清(1D {hit['r1']:+.1f}%/3D {hit['r3']:+.1f}%)，距今 T+{n} → {status}",
    }


def compute_four_dim_allocation(
    regime_code: str,
    equity_cap_pct: int,
    klines: Dict[str, List[Dict[str, Any]]],
    target_date: str,
    prev_alloc: Optional[Dict[str, Any]] = None,
    v3_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """v3.0 完整四维配置引擎：权益（波动率限额双创 + 宽基 + 红利低波）+ 10Y国债 + 趋势黄金 + 现金底线 + 10%调仓死区。"""
    v3_cfg = v3_cfg or {}
    vol_budget = float(v3_cfg.get("cyb_vol_budget", 0.16))
    deadband_pct = float(v3_cfg.get("rebalance_deadband_pct", 10.0))
    eq = max(0, min(80, int(equity_cap_pct)))

    hs_bars = [b for b in (klines.get("sh000300") or klines.get("sh000001") or []) if b["date"] <= target_date]
    cyb_bars = [b for b in (klines.get("sz399006") or klines.get("sh000688") or []) if b["date"] <= target_date]
    div_bars = [b for b in (klines.get("sh512890") or []) if b["date"] <= target_date]
    gold_bars = [b for b in (klines.get("sh518880") or []) if b["date"] <= target_date]

    def _r20(bars: List[Dict[str, Any]]) -> float:
        if len(bars) >= 21 and bars[-21]["close"] > 0:
            return (bars[-1]["close"] / bars[-21]["close"] - 1.0) * 100.0
        return 0.0

    r20_hs = _r20(hs_bars)
    r20_cyb = _r20(cyb_bars)
    r20_div = _r20(div_bars) if div_bars else r20_hs
    vol_cyb = compute_realized_vol(cyb_bars, 20) or 0.30
    vol_hs = compute_realized_vol(hs_bars, 20) or 0.18

    # 1) 权益腿拆解（含高波双创波动率预算限额）
    if eq == 0:
        w_div = w_hs = w_cyb = 0
    elif regime_code == "BEAR":
        w_div = int(round(eq * 0.60))
        w_cyb = int(round(eq * 0.15))
        w_hs = max(0, eq - w_div - w_cyb)
    else:
        raw_cyb_share = 0.45 if r20_cyb > r20_hs else 0.18
        vol_cap_share = clamp(vol_budget / max(0.18, vol_cyb), 0.12, 0.50)
        cyb_share = min(raw_cyb_share, vol_cap_share)
        div_share = 0.30 if r20_div > r20_hs else 0.20
        hs_share = max(0.0, 1.0 - cyb_share - div_share)
        w_cyb = int(round(eq * cyb_share))
        w_div = int(round(eq * div_share))
        w_hs = max(0, eq - w_cyb - w_div)

    # 2) 防御压舱石腿拆解（现金底线 ≥15%~20%，余下按黄金趋势分配十年国债与黄金ETF）
    rem = 100 - (w_div + w_hs + w_cyb)
    gold_above_ma20 = True
    if len(gold_bars) >= 20:
        g_ma20 = sum(b["close"] for b in gold_bars[-20:]) / 20.0
        gold_above_ma20 = gold_bars[-1]["close"] >= g_ma20

    if rem <= 20:
        w_cash, w_bond, w_gold = rem, 0, 0
    else:
        w_cash = max(15, min(25, int(round(rem * 0.25))))
        def_invest = rem - w_cash
        gold_ratio = 0.42 if gold_above_ma20 else 0.20
        w_gold = int(round(def_invest * gold_ratio))
        w_bond = max(0, def_invest - w_gold)

    weights = {
        "div_low": w_div,     # 红利低波ETF 512890
        "broad_core": w_hs,   # 沪深300/A500宽基
        "growth_cap": w_cyb,  # 限额双创/创业板
        "bond_10y": w_bond,   # 十年国债ETF 511260
        "gold_etf": w_gold,   # 黄金ETF 518880
        "cash": w_cash,       # 现金/货基选择权
    }

    # 3) 10% L1 调仓死区判定（落实第 5 条少操作）
    turnover_pct = None
    deadband_hold = False
    if prev_alloc and isinstance(prev_alloc.get("weights"), dict):
        pw = prev_alloc["weights"]
        turnover_pct = round(sum(abs(weights[k] - int(pw.get(k, 0))) for k in weights) / 2.0, 1)
        if turnover_pct < deadband_pct:
            deadband_hold = True

    action_note = (
        f"相对前日组合变动仅 {turnover_pct:.1f}% < {deadband_pct:.0f}% 调仓死区 → 按第5条保持现有仓位不动"
        if deadband_hold
        else (
            f"相对前日组合变动 {turnover_pct:.1f}% ≥ {deadband_pct:.0f}% 死区 → 建议按目标四维比例再平衡"
            if turnover_pct is not None
            else f"按当前体制（{regime_code}）与波动率预算生成四维目标配置（创业板20日年化波动 {vol_cyb*100:.1f}%）"
        )
    )
    return {
        "equity_total": w_div + w_hs + w_cyb,
        "defensive_total": w_bond + w_gold + w_cash,
        "weights": weights,
        "vol_cyb_pct": round(vol_cyb * 100.0, 1),
        "vol_hs_pct": round(vol_hs * 100.0, 1),
        "gold_above_ma20": gold_above_ma20,
        "turnover_pct": turnover_pct,
        "deadband_pct": deadband_pct,
        "deadband_hold": deadband_hold,
        "action_note": action_note,
    }
