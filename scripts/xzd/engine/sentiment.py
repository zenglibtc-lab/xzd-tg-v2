"""v2.0-open 纯客观六因子 SI 情绪指数计算与四态状态机。"""
from __future__ import annotations

import datetime
import math
from typing import Any, Dict, List, Optional, Tuple

from xzd import config, gates
from xzd.engine import indicators as ind
from xzd.schema import MissingRequiredDataError, TemporalGateError


def _s1_log_desaturated(uplimit: int, dnlimit: int, zt_rows: List[Dict[str, Any]],
                        s1_quality: float) -> Tuple[float, float]:
    """v3.0 对数去饱和涨停强度（修复 dnlimit=0 时 40家 vs 400家涨停无区分度问题）及封板质量分。"""
    ratio = (uplimit + 1.0) / (dnlimit + 1.0)
    r_score = (10.0 * ratio / (ratio + 1.0)) if uplimit > 0 else (2.0 if dnlimit > 5 else 5.0)
    log_up = ind.clamp(10.0 * math.log1p(max(0, uplimit)) / math.log1p(250.0), 0.0, 10.0)
    dn_pen = min(4.0, 2.0 * math.log1p(max(0, dnlimit)) / math.log1p(50.0))
    base = ind.clamp(0.50 * r_score + 0.50 * log_up - dn_pen, 0.0, 10.0)
    s1_log = round(ind.clamp(base * s1_quality, 0.0, 10.0), 3)

    if zt_rows:
        n = len(zt_rows)
        zha_rate = sum(1 for r in zt_rows if int(r.get("炸板次数") or 0) > 0) / n
        seal_score = round(ind.clamp((1.0 - zha_rate) * 10.0, 0.0, 10.0), 3)
    else:
        seal_score = s1_log
    return s1_log, seal_score


def _s1_limit_strength(uplimit: int, dnlimit: int, zt_rows: List[Dict[str, Any]]) -> Tuple[float, float, str]:
    ratio = (uplimit + 1.0) / (dnlimit + 1.0)
    if uplimit > 0:
        s1_base = 10.0 * ratio / (ratio + 1.0)
    else:
        s1_base = 2.0 if dnlimit > 5 else 5.0
    s1_base = ind.clamp(s1_base, 0.0, 10.0)

    if not zt_rows:
        return round(s1_base, 3), 1.0, "基础口径（缺当日 zt_pool 明细，质量因子=1.0）"

    n = len(zt_rows)
    max_lb = max(int(r.get("连板数") or 1) for r in zt_rows)
    zha_rate = sum(1 for r in zt_rows if int(r.get("炸板次数") or 0) > 0) / n
    late_rate = sum(1 for r in zt_rows if str(r.get("最后封板时间") or "").strip() >= "143000") / n
    q1 = 1.0 if max_lb >= 4 else (0.95 if max_lb == 3 else (0.90 if max_lb == 2 else 0.80))
    q2 = 1.1 if zha_rate < 0.20 else (1.0 if zha_rate < 0.40 else (0.9 if zha_rate < 0.60 else 0.8))
    q3 = 1.0 if late_rate < 0.10 else (0.95 if late_rate < 0.20 else 0.9)
    quality = ind.clamp(q1 * q2 * q3, 0.7, 1.1)
    s1 = ind.clamp(s1_base * quality, 0.0, 10.0)
    note = f"质量因子 {quality:.3f}（最高{max_lb}连板 · 炸板率{zha_rate*100:.0f}% · 尾盘板{late_rate*100:.0f}%）"
    return round(s1, 3), round(quality, 3), note


def _s3_volume(sh_bars: List[Dict[str, Any]], sz_bars: List[Dict[str, Any]],
               target_date: str) -> Tuple[float, Optional[float], str, Dict[str, float]]:
    sh_map = {b["date"]: b["amount"] for b in sh_bars if b["date"] <= target_date and (b.get("amount") or 0) > 0}
    sz_map = {b["date"]: b["amount"] for b in sz_bars if b["date"] <= target_date and (b.get("amount") or 0) > 0}
    common = sorted(sh_map.keys() & sz_map.keys())
    if not common or common[-1] != target_date:
        raise MissingRequiredDataError(f"{target_date} 缺失沪深两市匹配成交额序列")
    if len(common) < 21:
        raise MissingRequiredDataError(f"{target_date} 沪深两市成交额历史不足 21 日（当前 {len(common)} 日）")

    two_amt = {d: sh_map[d] + sz_map[d] for d in common}
    amt_today = two_amt[target_date]
    prior_dates = [d for d in common if d < target_date]
    ma20_prior = sum(two_amt[d] for d in prior_dates[-20:]) / 20.0

    if len(prior_dates) >= 200:
        win500 = [two_amt[d] for d in prior_dates[-500:]]
        pct = 100.0 * sum(1 for v in win500 if v <= amt_today) / len(win500)
        s3 = ind.clamp(1.0 + 9.0 * (pct - 10.0) / 80.0, 1.0, 10.0)
        mode = "PCT500"
        note = f"两市成交 {amt_today/1e8:.0f} 亿，近{len(win500)}日分位 {pct:.1f}% → S3={s3:.2f}"
        s3_pct = round(pct, 1)
    else:
        ratio = amt_today / ma20_prior if ma20_prior > 0 else 1.0
        s3 = ind.clamp(5.0 * ratio, 0.0, 10.0)
        mode = "MA20"
        note = f"两市成交 {amt_today/1e8:.0f} 亿 = {ratio:.2f}×MA20（历史 {len(prior_dates)} 日 < 200）→ S3={s3:.2f}"
        s3_pct = None

    meta = {
        "amount_yi": round(amt_today / 1e8, 2),
        "amount_sh_yi": round(sh_map[target_date] / 1e8, 2),
        "amount_sz_yi": round(sz_map[target_date] / 1e8, 2),
        "amount_ma20_yi": round(ma20_prior / 1e8, 2),
        "s3_mode": mode,
        "s3_note": note,
    }
    return round(s3, 3), s3_pct, mode, meta


def _s4_objective_trend(sh_bars: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any]]:
    closes = [b["close"] for b in sh_bars]
    if len(closes) < 25:
        raise MissingRequiredDataError(f"计算客观 S4 趋势需至少 25 根上证 K 线（当前 {len(closes)}）")
    c = closes[-1]
    ma5 = ind.sma(closes, 5) or c
    ma10 = ind.sma(closes, 10) or c
    ma20 = ind.sma(closes, 20) or c
    ma20_prev5 = ind.sma(closes[:-5], 20) or ma20

    align = (
        (1.25 if c > ma5 else 0.0)
        + (1.25 if ma5 > ma10 else 0.0)
        + (1.25 if ma10 > ma20 else 0.0)
        + (1.25 if c > ma20 else 0.0)
    )
    slope_pct = (ma20 / ma20_prev5 - 1.0) * 100.0 if ma20_prev5 > 0 else 0.0
    slope_score = ind.clamp(1.25 + slope_pct / 2.0 * 1.25, 0.0, 2.5)
    bias_pct = (c / ma20 - 1.0) * 100.0 if ma20 > 0 else 0.0
    bias_score = ind.clamp(1.25 + bias_pct / 5.0 * 1.25, 0.0, 2.5)

    s4 = round(ind.clamp(align + slope_score + bias_score, 0.0, 10.0), 3)
    return s4, {
        "ma5": round(ma5, 2),
        "ma10": round(ma10, 2),
        "ma20": round(ma20, 2),
        "above_ma20": bool(c > ma20),
        "ma20_slope5_pct": round(slope_pct, 2),
        "bias20_pct": round(bias_pct, 2),
    }


def _s5_objective_technical(sh_bars: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any]]:
    closes = [b["close"] for b in sh_bars]
    if len(closes) < 35:
        raise MissingRequiredDataError(f"计算客观 S5 技术面需至少 35 根上证 K 线（当前 {len(closes)}）")
    rsi14 = ind.rsi_wilder(closes, 14) or 50.0
    s_rsi = ind.clamp((rsi14 - 20.0) / 60.0 * 10.0, 0.0, 10.0)

    macd_res = ind.macd(closes) or (0.0, 0.0, 0.0)
    hist_pct = macd_res[2] / closes[-1] * 100.0 if closes[-1] > 0 else 0.0
    s_macd = ind.clamp(5.0 + hist_pct / 1.5 * 5.0, 0.0, 10.0)

    boll_res = ind.bollinger_pct_b(closes, 20, 2.0) or (closes[-1], closes[-1], closes[-1], 0.5)
    s_boll = ind.clamp(boll_res[3] * 10.0, 0.0, 10.0)

    s5 = round(ind.clamp(0.40 * s_rsi + 0.30 * s_macd + 0.30 * s_boll, 0.0, 10.0), 3)
    return s5, {
        "rsi14": rsi14,
        "macd_hist": macd_res[2],
        "boll_pct_b": boll_res[3],
    }


def _s6_objective_capital(snapshot: Dict[str, Any], sh_bars: List[Dict[str, Any]]) -> Tuple[float, str]:
    margin = snapshot.get("margin") or {}
    breadth = snapshot.get("breadth") or {}
    klines = snapshot.get("klines") or {}

    # 辅项：创20日新高占比 或 创业板5日动量
    nh20 = breadth.get("new_high20")
    tot = breadth.get("total_count")
    if nh20 is not None and tot and tot > 0:
        nh_pct = nh20 / tot * 100.0
        s_mom = ind.clamp(nh_pct / 10.0 * 10.0, 0.0, 10.0)
        mom_tag = f"NH20={nh20}/{tot}"
    else:
        cyb = [b for b in (klines.get("sz399006") or []) if b["date"] <= snapshot["date"]]
        if len(cyb) >= 6:
            c5 = (cyb[-1]["close"] / cyb[-6]["close"] - 1.0) * 100.0
        else:
            c5 = (sh_bars[-1]["close"] / sh_bars[-6]["close"] - 1.0) * 100.0 if len(sh_bars) >= 6 else 0.0
        s_mom = ind.clamp(5.0 + c5 / 6.0 * 5.0, 0.0, 10.0)
        mom_tag = f"5D动量={c5:+.1f}%"

    rk55 = margin.get("buy_ratio_rank_55d")
    if rk55 is not None:
        s_lev = ind.clamp(rk55 / 10.0, 0.0, 10.0)
        s6 = round(ind.clamp(0.60 * s_lev + 0.40 * s_mom, 0.0, 10.0), 3)
        return s6, f"OBJ_MARGIN(55D分位{rk55:.1f}% + {mom_tag})"

    # 两融买入缺失时的客观回退（绝不返回伪造数字，且明确标注）
    lp = snapshot.get("limit_pool") or {}
    ul = lp.get("uplimit") or 0
    s_ul = ind.clamp(ul / 10.0, 0.0, 10.0)
    s6 = round(ind.clamp(0.50 * s_mom + 0.50 * s_ul, 0.0, 10.0), 3)
    return s6, f"NO_MARGIN({mom_tag} + 涨停{ul})"


def compute_signal(
    snapshot: Dict[str, Any],
    prior_signals: Optional[List[Dict[str, Any]]] = None,
    cfg: Optional[Dict[str, Any]] = None,
    full_klines: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    allow_partial_breadth: bool = False,
) -> Dict[str, Any]:
    """计算单日 v2.0-open SI、四态状态机与全部审计/影子字段。"""
    cfg = cfg or config.load_config()
    algo_ver = cfg["algo_version"]
    W = cfg["weights"]
    target_date = snapshot["date"]

    klines = full_klines or (snapshot.get("klines") or {})
    sh_bars = [b for b in (klines.get("sh000001") or []) if b["date"] <= target_date]
    sz_bars = [b for b in (klines.get("sz399001") or []) if b["date"] <= target_date]
    qz_bars = [b for b in (klines.get("sh601995") or []) if b["date"] <= target_date]
    if not sh_bars or sh_bars[-1]["date"] != target_date:
        raise TemporalGateError(f"基准日 {target_date} 缺少上证收盘 K 线")

    limit_pool = snapshot.get("limit_pool") or {}
    if limit_pool.get("uplimit") is None or limit_pool.get("dnlimit") is None:
        raise MissingRequiredDataError(f"{target_date} 缺少涨跌停家数（uplimit/dnlimit），拒绝估算")
    uplimit = int(limit_pool["uplimit"])
    dnlimit = int(limit_pool["dnlimit"])
    zt_rows = limit_pool.get("zt_rows") or []

    breadth = snapshot.get("breadth") or {}
    up_ratio = breadth.get("up_ratio")
    degraded = False
    if up_ratio is None:
        if not allow_partial_breadth:
            raise MissingRequiredDataError(
                f"H-1/H-2 严格拒算：{target_date} 缺失市场广度（up_ratio）。"
                "原因：盘中时段公开广度接口仅返回今日盘中值且被 H-1 拦截。"
                "可选方案：(1) 收盘后(15:05+)或次日开盘前抓数；(2) 用 ingest-mcp 注入 updown；"
                "(3) 显式传 --allow-partial-breadth 降级出卡。"
            )
        degraded = True

    # ---- 六因子计算 ----
    S1, s1_quality, s1_quality_note = _s1_limit_strength(uplimit, dnlimit, zt_rows)
    s1_log, seal_score = _s1_log_desaturated(uplimit, dnlimit, zt_rows, s1_quality)
    real_zha = limit_pool.get("real_zha_rate_pct")
    promo_rate = limit_pool.get("promotion_rate_pct")
    if real_zha is not None:
        s_zha = ind.clamp((100.0 - float(real_zha)) / 10.0, 0.0, 10.0)
        if promo_rate is not None:
            s_promo = ind.clamp(float(promo_rate) / 30.0 * 10.0, 0.0, 10.0)
            seal_score = round(0.60 * s_zha + 0.40 * s_promo, 3)
        else:
            seal_score = round(s_zha, 3)
    S2 = round(ind.clamp(10.0 * float(up_ratio) / 100.0, 0.0, 10.0), 3) if not degraded else None
    S3, s3_pct, s3_mode, s3_meta = _s3_volume(sh_bars, sz_bars, target_date)
    S4, s4_meta = _s4_objective_trend(sh_bars)
    S5, s5_meta = _s5_objective_technical(sh_bars)
    S6, s6_mode = _s6_objective_capital(snapshot, sh_bars)

    # v3.0 纯高频情绪温度 E（彻底剥离慢变量 S4/S5，解决时间尺度混频污染）
    margin_snap = snapshot.get("margin") or {}
    rk55_flow = margin_snap.get("buy_ratio_rank_55d")
    s6_flow = round(ind.clamp(float(rk55_flow) / 10.0, 0.0, 10.0), 3) if rk55_flow is not None else S6
    s1_log_eff = min(s1_log, 6.0) if (S2 is not None and S2 < 3.0) else s1_log
    s6_flow_eff = min(s6_flow, 4.0) if (S2 is not None and S2 < 3.0) else s6_flow
    if degraded:
        emotion_e = round(
            10.0 * (0.25 * s1_log_eff + 0.15 * S3 + 0.20 * s6_flow_eff + 0.10 * seal_score) / 0.70, 2
        )
    else:
        emotion_e = round(
            10.0 * (0.25 * s1_log_eff + 0.30 * S2 + 0.15 * S3 + 0.20 * s6_flow_eff + 0.10 * seal_score), 2
        )
    emotion_band = (
        "ICE" if emotion_e <= 25.0 else (
            "EXTREME" if emotion_e >= 85.0 else (
                "HOT" if emotion_e >= 70.0 else "NEUTRAL"
            )
        )
    )

    S1_raw, S6_raw = S1, S6
    s2_suppression_applied = False
    narrow_euphoria = False
    if S2 is not None and S2 < 3.0:
        s2_suppression_applied = True
        S1 = min(S1, 6.0)
        S6 = min(S6, 4.0)
        narrow_euphoria = bool(S6_raw >= 8.0)

    if degraded:
        # S2 缺失降级：对其余五因子按 0.80 权重重归一化
        w_sum = W["S1"] + W["S3"] + W["S4"] + W["S5"] + W["S6"]
        SI = 10.0 * (
            W["S1"] * S1 + W["S3"] * S3 + W["S4"] * S4 + W["S5"] * S5 + W["S6"] * S6
        ) / w_sum
        factor_contrib = {
            "S1": round(10.0 * W["S1"] * S1 / w_sum, 2),
            "S2": None,
            "S3": round(10.0 * W["S3"] * S3 / w_sum, 2),
            "S4": round(10.0 * W["S4"] * S4 / w_sum, 2),
            "S5": round(10.0 * W["S5"] * S5 / w_sum, 2),
            "S6": round(10.0 * W["S6"] * S6 / w_sum, 2),
        }
    else:
        SI = 10.0 * (
            W["S1"] * S1 + W["S2"] * S2 + W["S3"] * S3 + W["S4"] * S4 + W["S5"] * S5 + W["S6"] * S6
        )
        factor_contrib = {
            "S1": round(10.0 * W["S1"] * S1, 2),
            "S2": round(10.0 * W["S2"] * S2, 2),
            "S3": round(10.0 * W["S3"] * S3, 2),
            "S4": round(10.0 * W["S4"] * S4, 2),
            "S5": round(10.0 * W["S5"] * S5, 2),
            "S6": round(10.0 * W["S6"] * S6, 2),
        }

    # P0-6 结构分化影子校正
    div_corr = 0.0
    if S2 is not None and S1_raw >= 7.0 and S2 <= 3.0:
        div_corr = round(3.0 + 5.0 * ind.clamp((S1_raw - S2 - 4.0) / 6.0, 0.0, 1.0), 2)
    si_corrected = round(SI - div_corr, 2)

    # ---- 趋势确认 & 非同源极值确认 ----
    close_today = sh_bars[-1]["close"]
    ma20 = s4_meta["ma20"]
    above_ma20 = s4_meta["above_ma20"]
    trend_confirmed = bool(S4 >= 6.0 or above_ma20)
    trend_reason = f"S4={S4:.1f}{'≥6' if S4 >= 6 else '<6'} · 收盘{close_today:.2f}{'高于' if above_ma20 else '低于'}MA20({ma20:.2f})"

    prior = sorted(
        (
            s for s in (prior_signals or [])
            if s.get("date", "") < target_date
            and s.get("algo") == algo_ver
            and not s.get("degraded")
            and not s.get("intraday")
            and s.get("si") is not None
        ),
        key=lambda x: x["date"],
    )
    hist_si = [float(s["si"]) for s in prior]
    calib = cfg["calibration"]
    prior_thr = cfg["prior_thresholds"]
    thr = ind.shrunk_thresholds(
        hist_si,
        prior=(prior_thr["p15"], prior_thr["hot"], prior_thr["p85"]),
        min_n=calib["min_samples"],
        full_n=calib["full_samples"],
        window=calib["window_days"],
        guardrails=calib["guardrails"],
    )

    hist_breadth = [float(s["up_ratio"]) for s in prior if s.get("up_ratio") is not None]
    if len(hist_breadth) >= 20:
        breadth_thr = ind.percentile(hist_breadth, 90) or 80.0
        breadth_note = f"宽度P90={breadth_thr:.1f}%（样本{len(hist_breadth)}日）"
    else:
        breadth_thr = 80.0
        breadth_note = f"宽度绝对线 80.0%（样本{len(hist_breadth)}<20）"
    breadth_extreme = bool(up_ratio is not None and up_ratio >= breadth_thr)
    vol_extreme = bool(s3_pct is not None and s3_pct >= 90.0)
    dual_ok = bool(breadth_extreme or vol_extreme)

    # ---- 四态状态机 ----
    if SI <= thr["p15"]:
        state = "DIDI"
        state_reason = f"SI {SI:.1f} ≤ 滴滴滴线 {thr['p15']:.1f}"
    elif SI >= thr["p85"] and trend_confirmed and dual_ok:
        state = "BIBI"
        state_reason = f"SI {SI:.1f} ≥ 哔哔哔线 {thr['p85']:.1f} 且趋势确认且极值确认"
    elif SI >= thr["hot"]:
        state = "HOT"
        miss = []
        if SI < thr["p85"]:
            miss.append(f"SI {SI:.1f} < 到顶线 {thr['p85']:.1f}")
        if not trend_confirmed:
            miss.append(f"趋势未确认（{trend_reason}）")
        if not dual_ok:
            miss.append(f"极值未确认（{breadth_note} 且量能分位<90）")
        state_reason = "情绪偏热未构成到顶：" + "；".join(miss)
    else:
        state = "NORMAL"
        state_reason = f"SI {SI:.1f} 位于 {thr['p15']:.1f}~{thr['hot']:.1f} 中性区间"

    prev_trade_date = sh_bars[-2]["date"] if len(sh_bars) >= 2 else None
    prev_entry = prior[-1] if prior else None
    is_adjacent_prev = bool(
        prev_entry and (prev_trade_date is None or prev_entry.get("date") == prev_trade_date)
    )
    prev_state = prev_entry.get("state") if is_adjacent_prev else None
    consecutive_confirmed = bool(state != "NORMAL" and prev_state == state)

    # 30日观察回撤/回升
    win30 = [float(s["si"]) for s in prior[-30:]] + [SI]
    max30, min30 = max(win30), min(win30)
    drawdown30 = round(max30 - SI, 2)
    runup30 = round(SI - min30, 2)

    # A4-1 宽度动量（仅在连续相邻交易日有效时计算，跨日断档禁止冒充环比）
    up_ratio_prev = prev_entry.get("up_ratio") if is_adjacent_prev else None
    delta_up = round(float(up_ratio) - float(up_ratio_prev), 2) if (up_ratio is not None and up_ratio_prev is not None) else None

    # 影子观察因子 & v3.0 体制/广义券商出清/ATR波动率
    v3_cfg = cfg.get("v3_strategy") or {}
    z_factor = ind.compute_z_factor(qz_bars, sh_bars, target_date)
    broker_flush = ind.compute_broker_flush(klines.get("sh512880") or [], sh_bars, target_date)
    wma5 = ind.compute_weekly_ma5(sh_bars, target_date)
    style = ind.compute_style_spread(klines, target_date)
    regime = ind.compute_dual_anchor_regime(
        klines, target_date, hysteresis_days=int(v3_cfg.get("hysteresis_days", 3))
    )
    atr_mult = float(v3_cfg.get("atr_trailing_mult", 1.8))
    atr_sh = ind.compute_atr(sh_bars, 14, trailing_mult=atr_mult)
    cyb_bars = [b for b in (klines.get("sz399006") or []) if b["date"] <= target_date]
    atr_cyb = ind.compute_atr(cyb_bars, 14, trailing_mult=atr_mult) if cyb_bars else None

    sh_pct = sh_bars[-1].get("pct")
    if sh_pct is None and len(sh_bars) >= 2:
        sh_pct = round((sh_bars[-1]["close"] / sh_bars[-2]["close"] - 1.0) * 100.0, 2)

    cur_entry: Dict[str, Any] = {
        "date": target_date,
        "si_date": target_date,
        "algo": algo_ver,
        "strategy_version": v3_cfg.get("version", "v3.0-matrix"),
        "degraded": degraded,
        "s2_missing": degraded,
        "si": round(SI, 2),
        "si10": round(SI / 10.0, 2),
        "state": state,
        "emotion_e": emotion_e,
        "emotion_band": emotion_band,
        "s1_log": round(s1_log, 2),
        "seal_score": round(seal_score, 2),
        "real_zha_rate_pct": real_zha,
        "promotion_rate_pct": promo_rate,
        "erp": snapshot.get("erp"),
        "regime": regime,
        "broker_flush": broker_flush,
        "atr_sh": atr_sh,
        "atr_cyb": atr_cyb,
        "trend_confirmed": trend_confirmed,
        "consecutive_confirmed": consecutive_confirmed,
        "confirmed": consecutive_confirmed,  # 向后兼容别名，rules.py 严格区分两者
        "factors": {
            "S1": round(S1, 2), "S2": round(S2, 2) if S2 is not None else None,
            "S3": round(S3, 2), "S4": round(S4, 2), "S5": round(S5, 2), "S6": round(S6, 2),
        },
        "factor_contrib": factor_contrib,
        "s1_raw": round(S1_raw, 2),
        "s6_raw": round(S6_raw, 2),
        "s1_quality": s1_quality,
        "s1_quality_note": s1_quality_note,
        "s2_suppression_applied": s2_suppression_applied,
        "narrow_euphoria": narrow_euphoria,
        "divergence_correction": div_corr,
        "si_corrected": si_corrected,
        "s3_pct": s3_pct,
        "s3_mode": s3_mode,
        "s4_meta": s4_meta,
        "s5_meta": s5_meta,
        "s6_mode": s6_mode,
        **s3_meta,
        "thr": {"p15": thr["p15"], "hot": thr["hot"], "p85": thr["p85"]},
        "thr_note": thr["note"],
        "threshold_calibrated": thr["calibrated"],
        "calib_samples": thr["samples"],
        "shrinkage_w": thr["shrinkage_w"],
        "state_reason": state_reason,
        "trend_reason": trend_reason,
        "ma20_close": ma20,
        "above_ma20": above_ma20,
        "dual_ok": dual_ok,
        "breadth_thr": round(breadth_thr, 2),
        "breadth_extreme": breadth_extreme,
        "vol_extreme": vol_extreme,
        "breadth_note": breadth_note,
        "drawdown30": drawdown30,
        "runup30": runup30,
        "sh_close": round(close_today, 2),
        "sh_pct": round(float(sh_pct or 0.0), 2),
        "up_ratio": round(float(up_ratio), 2) if up_ratio is not None else None,
        "up_ratio_prev": up_ratio_prev,
        "delta_up_ratio": delta_up,
        "ratio_updown": breadth.get("ratio_updown"),
        "uplimit": uplimit,
        "dnlimit": dnlimit,
        "uplimit_source": limit_pool.get("uplimit_source", "unknown"),
        "dnlimit_source": limit_pool.get("dnlimit_source", "unknown"),
        "z_factor": z_factor,
        "weekly_ma5": wma5,
        "style_spread": style,
        "intraday": False,
        "ts": gates.now_cst().strftime("%Y-%m-%d %H:%M:%S"),
    }
    cur_entry["source_discontinuity_note"] = gates.detect_source_discontinuity(cur_entry, prev_entry)
    return cur_entry
