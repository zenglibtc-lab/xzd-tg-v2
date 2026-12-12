"""v3.2 中长期（3个月 / 6个月 / 12个月）实证持仓指标与资产配置建议引擎。

核心实证基础（2020–2026 沪深 300 1675 交易日 + 12 大行业 ETF 实测）：
- 3 个月（60日）：绝对 ERP (IC=+0.231) + 季度均值回归 (-mom60 IC=+0.232 / -ma60_bias IC=+0.189) + 体制趋势 T
- 6 个月（120日）：绝对 ERP (IC=+0.308) + 低波体制 (-vol60 IC=+0.192) + MA120 趋势；行业端 mom120/mom240 (IC=+0.218)
- 12 个月（250日）：绝对 ERP (IC=+0.553) + 5年 ERP 分位 (IC=+0.437) + 年内回撤安全边际 DD250
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from xzd.engine.indicators import clamp


def _asset_metrics(bars: List[Dict[str, Any]], code: str, name: str, role: str) -> Optional[Dict[str, Any]]:
    if not bars or len(bars) < 62:
        return None
    closes = [float(b["close"]) for b in bars if b.get("close") and float(b["close"]) > 0]
    if len(closes) < 62:
        return None
    c = closes[-1]
    ma60 = sum(closes[-60:]) / 60.0
    ma120 = sum(closes[-120:]) / 120.0 if len(closes) >= 120 else ma60
    ma250 = sum(closes[-250:]) / 250.0 if len(closes) >= 250 else sum(closes) / len(closes)

    ret60 = (c / closes[-61] - 1.0) * 100.0
    ret120 = (c / closes[-121] - 1.0) * 100.0 if len(closes) >= 121 else ret60
    ret240 = (c / closes[-241] - 1.0) * 100.0 if len(closes) >= 241 else (c / closes[0] - 1.0) * 100.0

    b60 = (c / ma60 - 1.0) * 100.0
    b120 = (c / ma120 - 1.0) * 100.0
    b250 = (c / ma250 - 1.0) * 100.0

    win_hi = max(closes[-250:]) if len(closes) >= 250 else max(closes)
    dd250 = (c / win_hi - 1.0) * 100.0 if win_hi > 0 else 0.0

    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(max(1, len(closes) - 60), len(closes))]
    if len(rets) >= 20:
        mu = sum(rets) / len(rets)
        var = sum((r - mu) ** 2 for r in rets) / len(rets)
        vol60 = math.sqrt(var) * math.sqrt(252.0) * 100.0
    else:
        vol60 = 18.0

    if b60 > 0 and b120 > 0 and b250 > 0:
        trend_tag, trend_tone = "多头趋势", "good"
    elif b250 > 0 and b60 <= 0:
        trend_tag, trend_tone = "长牛回踩", "info"
    elif b60 < -1.5 and b120 < -1.5 and b250 < -1.5:
        trend_tag, trend_tone = "空头磨底", "danger"
    else:
        trend_tag, trend_tone = "震荡整固", "mute"

    return {
        "code": code,
        "name": name,
        "role": role,
        "close": round(c, 3),
        "ret_3m": round(ret60, 1),
        "ret_6m": round(ret120, 1),
        "ret_12m": round(ret240, 1),
        "ma60_bias": round(b60, 1),
        "ma120_bias": round(b120, 1),
        "ma250_bias": round(b250, 1),
        "dd250": round(dd250, 1),
        "vol60": round(vol60, 1),
        "trend_tag": trend_tag,
        "trend_tone": trend_tone,
    }


def _map_linear(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
    if abs(x1 - x0) < 1e-9:
        return (y0 + y1) / 2.0
    t = clamp((x - x0) / (x1 - x0), 0.0, 1.0)
    return y0 + t * (y1 - y0)


def _fmt_hist_ref(erp: Dict[str, Any], h_key: str) -> str:
    hs = (erp.get("history_stats") or {}).get(h_key)
    if not isinstance(hs, dict) or not hs.get("n_obs"):
        return ""
    win = hs.get("win_rate_pct")
    mean = hs.get("mean_ret_pct")
    med = hs.get("median_ret_pct")
    bkt = erp.get("erp_bucket_label") or ""
    if win is None or mean is None:
        return ""
    med_s = f" / 中位数{med:+.1f}%" if med is not None else ""
    return f"近6年同ERP区间({bkt})历史胜率 {win:.0f}%（均收益 {mean:+.1f}%{med_s}）"


def compute_horizon_advice(
    snapshot: Dict[str, Any],
    signal: Dict[str, Any],
    decision: Dict[str, Any],
    mode: str = "personal",
) -> Optional[Dict[str, Any]]:
    """计算 3个月 / 6个月 / 12个月 中长期持仓指标与落地建议。"""
    erp = snapshot.get("erp") or signal.get("erp") or decision.get("erp") or {}
    klines = snapshot.get("klines") or {}
    radar = snapshot.get("sector_radar") or decision.get("sector_radar") or {}
    regime = signal.get("regime") or decision.get("regime") or {}

    erp_pct = erp.get("erp_pct")
    erp_rk = erp.get("rank_5y")
    if erp_pct is None or erp_rk is None:
        return None
    erp_pct = float(erp_pct)
    erp_rk = float(erp_rk)

    # 1) 5 大核心资产中长期健康度体检（复用已有 K 线，零额外请求）
    asset_specs = [
        ("sh000300", "510300", "沪深300", "大盘宽基"),
        ("sz399006", "159915", "创业板", "成长弹性"),
        ("sh512890", "512890", "红利低波", "价值底仓"),
        ("sh511260", "511260", "十年国债", "避险压舱"),
        ("sh518880", "518880", "黄金ETF", "抗通胀对冲"),
    ]
    assets: Dict[str, Dict[str, Any]] = {}
    asset_list: List[Dict[str, Any]] = []
    for k, code, name, role in asset_specs:
        m = _asset_metrics(klines.get(k) or [], code, name, role)
        if m:
            assets[code] = m
            asset_list.append(m)

    hs_stats = erp.get("hs300_stats") or {}
    a_300 = assets.get("510300") or {}
    a_cyb = assets.get("159915") or {}
    a_div = assets.get("512890") or {}
    a_bnd = assets.get("511260") or {}
    a_gld = assets.get("518880") or {}

    ma60_bias = float(hs_stats.get("ma60_bias", a_300.get("ma60_bias", 0.0)))
    ma120_bias = float(hs_stats.get("ma120_bias", a_300.get("ma120_bias", 0.0)))
    ma250_bias = float(hs_stats.get("ma250_bias", a_300.get("ma250_bias", 0.0)))
    dd250 = float(hs_stats.get("dd250", a_300.get("dd250", 0.0)))
    vol60 = float(hs_stats.get("vol60", a_300.get("vol60", 18.0)))

    # 2) 基础分项（严格映射 2020–2026 实证有效因子）
    erp_abs_score = _map_linear(erp_pct, 3.8, 6.8, 12.0, 94.0)
    erp_rk_score = clamp(erp_rk, 5.0, 95.0)
    erp_blend = 0.60 * erp_abs_score + 0.40 * erp_rk_score

    # 波动率体制分（实证 -vol60 对 6M/12M IC=-0.19，低波胜率显著高于高波）
    vol_score = _map_linear(vol60, 32.0, 12.0, 18.0, 88.0)

    # 体制趋势 T 分
    rc = regime.get("code") or "RANGE"
    regime_score = {"BULL": 82.0, "RANGE": 50.0, "BEAR": 24.0}.get(rc, 50.0)
    if a_div and a_div.get("ma60_bias", 0.0) > 0:
        regime_score = min(90.0, regime_score + 6.0)

    # 季度乖离安全垫（实证 -ma60_bias 对 3M IC=+0.189，但熊市/高波时限幅防接飞刀）
    mean_rev_raw = _map_linear(ma60_bias, 10.0, -8.0, 18.0, 82.0)
    if rc == "BEAR" or vol60 >= 28.0:
        mean_rev_score = min(mean_rev_raw, 55.0)
    else:
        mean_rev_score = mean_rev_raw

    # 半年趋势分（MA120 位置 + 红利低波托底）
    tr120_300 = _map_linear(ma120_bias, -15.0, 10.0, 28.0, 82.0)
    tr120_div = _map_linear(float(a_div.get("ma120_bias", 0.0)), -10.0, 8.0, 30.0, 85.0) if a_div else 55.0
    trend_120_score = 0.60 * tr120_300 + 0.40 * tr120_div

    # 年度回撤安全边际（仅当估值不贵 ERP>=4.8% 时，深回调才加分）
    if erp_pct >= 4.8:
        dd_safety_score = _map_linear(dd250, -2.0, -25.0, 38.0, 88.0)
    else:
        dd_safety_score = 35.0

    # 3) 12 大行业中长期标的筛选（直接复用雷达 260D 数据）
    radar_rows = [r for r in (radar.get("rows") or []) if isinstance(r, dict)]
    # 3M 行业：偏重实证 mom20 + 位置安全，排除短线高危回避
    sec_3m_cands = [
        r for r in radar_rows
        if r.get("bucket") != "avoid" and r.get("code") not in ("512890", "518880")
    ]
    sec_3m_cands.sort(key=lambda r: (
        0 if r.get("bucket") == "strong" else (1 if r.get("bucket") == "low_start" else 2),
        -(float(r.get("score") or 50.0)),
    ))
    picks_3m = [f"{r['name']}({r['code']})" for r in sec_3m_cands[:2]]

    # 6M 行业：实证 6M 最强为 mom120/mom240 (IC=+0.218)，剔除极端高波(>48%)与深度破位(ma120<-10%)
    sec_6m_cands = [
        r for r in radar_rows
        if r.get("chg120") is not None
        and float(r.get("ma120_bias") or 0.0) > -8.0
        and float(r.get("vol60") or 25.0) <= 48.0
    ]
    sec_6m_cands.sort(
        key=lambda r: -(0.50 * float(r.get("chg120") or 0.0) + 0.50 * float(r.get("chg240") or r.get("chg120") or 0.0))
    )
    picks_6m = [f"{r['name']}({r['code']})" for r in sec_6m_cands[:3]]

    # 12M 年度景气卫星：优先 12M 趋势居前且非极端高波的 2 个行业
    sec_12m_cands = [
        r for r in radar_rows
        if r.get("chg240") is not None
        and r.get("code") not in ("512890", "518880")
        and float(r.get("vol60") or 25.0) <= 45.0
    ]
    sec_12m_cands.sort(key=lambda r: -(float(r.get("chg240") or 0.0)))
    picks_12m = [f"{r['name']}({r['code']})" for r in sec_12m_cands[:2]]

    # 4) 风格判断（红利价值 vs 成长弹性）
    div_6m = float(a_div.get("ret_6m", 0.0)) if a_div else 0.0
    cyb_6m = float(a_cyb.get("ret_6m", 0.0)) if a_cyb else 0.0
    cyb_vol = float(a_cyb.get("vol60", 30.0)) if a_cyb else 30.0
    if div_6m - cyb_6m >= 8.0 or cyb_vol >= 35.0:
        style_6m = f"红利价值明显占优（红利半年{div_6m:+.1f}% vs 创业板{cyb_6m:+.1f}%，成长仅小仓低吸）"
        style_short = "红利价值占优"
    elif cyb_6m - div_6m >= 8.0 and float(a_cyb.get("ma120_bias", 0.0)) > 0:
        style_6m = f"成长弹性占优（创业板半年{cyb_6m:+.1f}%领跑红利{div_6m:+.1f}%，主抓科技成长）"
        style_short = "成长弹性占优"
    else:
        style_6m = "价值与成长均衡（红利与宽基/成长对半打底）"
        style_short = "价值成长均衡"

    # 识别弱势破位核心资产（提醒中短期回避）
    weak_assets = [
        f"{a['name']}({a['code']})"
        for a in asset_list
        if a["ma60_bias"] <= -6.0 and a["ma120_bias"] <= -8.0
    ]
    avoid_3m_txt = "、".join(weak_assets[:2]) if weak_assets else "高位短线超涨板块"

    # 5) 合成 3M / 6M / 12M 三个独立期限建议卡片
    # --- 3 个月（季度战术）---
    score_3m = round(clamp(0.40 * erp_blend + 0.30 * mean_rev_score + 0.30 * regime_score, 5.0, 95.0), 1)
    if score_3m >= 68:
        eq_3m, stance_3m, tone_3m = "60%–75%", "偏积极布局", "good"
        act_3m = "趋势与估值共振，逢回踩分批把仓位提至目标中上沿"
    elif score_3m >= 52:
        eq_3m, stance_3m, tone_3m = "45%–60%", "稳健震荡·高抛低吸", "info"
        act_3m = "估值有支撑但大盘仍在均线下方磨合，守稳红利+国债底仓，只做低位波段"
    elif score_3m >= 38:
        eq_3m, stance_3m, tone_3m = "35%–50%", "防御为主·轻仓轮动", "warn"
        act_3m = "季度趋势偏弱，控回撤优先，红利与国债占大头，不追单日阳线"
    else:
        eq_3m, stance_3m, tone_3m = "20%–35%", "严控回撤·现金为王", "danger"
        act_3m = "估值或趋势承压，优先持有国债与货币基金，等待季度趋势拐头"

    strong_core_3m = [f"{a['name']}({a['code']})" for a in asset_list if a["ma60_bias"] >= 0]
    core_3m_txt = " + ".join(strong_core_3m[:2]) if strong_core_3m else "十年国债(511260) + 红利低波(512890)"
    if picks_3m:
        core_3m_txt += f"；弹性盯 {' / '.join(picks_3m)}"

    h3 = {
        "key": "3m",
        "title": "3 个月 · 季度战术",
        "days_label": "约60交易日",
        "score": score_3m,
        "equity_range": eq_3m,
        "stance": stance_3m,
        "tone": tone_3m,
        "action": act_3m if mode != "compliant" else f"参考定位：{stance_3m}，季度维度权益参考区间 {eq_3m}。",
        "core_picks": core_3m_txt,
        "avoid_note": f"暂避破位/过热：{avoid_3m_txt}",
        "key_metric": f"沪深300 偏离MA60 {ma60_bias:+.1f}% · 体制[{regime.get('label', '震荡')}] · 60日波动 {vol60:.1f}%",
        "hist_ref": _fmt_hist_ref(erp, "3m"),
        "cadence": "每 2–4 周复核一次，标的跌破 60 日线或触发 ATR 止盈线执行减仓",
    }

    # --- 6 个月（半年度周期）---
    score_6m = round(clamp(0.50 * erp_blend + 0.25 * vol_score + 0.25 * trend_120_score, 5.0, 95.0), 1)
    if score_6m >= 68:
        eq_6m, stance_6m, tone_6m = "65%–80%", "景气顺风·偏多持有", "good"
        act_6m = "估值低波共振，半年维度胜率占优，可围绕主线拿稳底仓"
    elif score_6m >= 52:
        eq_6m, stance_6m, tone_6m = "55%–65%", "均衡稳进·价值打底", "info"
        act_6m = "半年胜率已偏向多头，以红利/宽基稳住下限，逢跌逐步承接主线"
    elif score_6m >= 38:
        eq_6m, stance_6m, tone_6m = "40%–55%", "守正待时·红利债打底", "warn"
        act_6m = "半年趋势尚未走强，维持股债平衡结构，靠票息与股息熬过磨底期"
    else:
        eq_6m, stance_6m, tone_6m = "25%–40%", "偏贵防守·降低暴露", "danger"
        act_6m = "未来半年赔率偏低，建议将风险资产压缩至防御下沿"

    core_6m_txt = f"核心：红利低波(512890) + 沪深300(510300) + 十年国债(511260)"
    if picks_6m:
        core_6m_txt += f"；半年强主线：{' / '.join(picks_6m)}"

    h6 = {
        "key": "6m",
        "title": "6 个月 · 半年度周期",
        "days_label": "约120交易日",
        "score": score_6m,
        "equity_range": eq_6m,
        "stance": stance_6m,
        "tone": tone_6m,
        "action": act_6m if mode != "compliant" else f"参考定位：{stance_6m}，半年度权益参考区间 {eq_6m}。",
        "core_picks": core_6m_txt,
        "avoid_note": f"风格罗盘：{style_6m}",
        "key_metric": f"ERP {erp_pct:.2f}%（5年{erp_rk:.0f}%分位）· 偏离MA120 {ma120_bias:+.1f}% · 风格[{style_short}]",
        "hist_ref": _fmt_hist_ref(erp, "6m"),
        "cadence": "每月复盘一次，大类比例偏离目标 ≥10% 再平衡，不因单周波动乱换仓",
    }

    # --- 12 个月（年度战略）---
    score_12m = round(clamp(0.50 * erp_abs_score + 0.30 * erp_rk_score + 0.20 * dd_safety_score, 5.0, 95.0), 1)
    if score_12m >= 76:
        eq_12m, stance_12m, tone_12m, dca = "75%–85%", "黄金坑战略区", "good", "1.5× 加倍定投"
        act_12m = "1年期股债性价比极高，历史大概率有可观正收益，坚定逢跌加倍定投攒筹码"
    elif score_12m >= 60:
        eq_12m, stance_12m, tone_12m, dca = "65%–75%", "高赔率攒筹区", "good", "1.2× 逢跌定投"
        act_12m = "拉长到 1 年估值赔率友好且已充分回调，不必被短线吓走，按计划分批建至目标底仓"
    elif score_12m >= 45:
        eq_12m, stance_12m, tone_12m, dca = "50%–65%", "中性合理区", "info", "1.0× 正常定投"
        act_12m = "年度估值不贵不便宜，按标准股债均衡比例正常定投即可"
    elif score_12m >= 30:
        eq_12m, stance_12m, tone_12m, dca = "35%–50%", "偏贵减速区", "warn", "0.5× 减缓定投"
        act_12m = "1年期赔率开始变差，减缓定投并逐步把超额盈利转向国债/现金"
    else:
        eq_12m, stance_12m, tone_12m, dca = "20%–35%", "过热兑现区", "danger", "暂停定投·分批止盈"
        act_12m = "历史极贵区 1 年胜率骤降，停止新增权益，分批兑现锁定收益"

    core_12m_txt = "省心底仓：红利低波(512890) + 沪深300(510300) + 十年国债(511260)"
    if picks_12m:
        core_12m_txt += f"；年度卫星：{' / '.join(picks_12m)}"

    h12 = {
        "key": "12m",
        "title": "12 个月 · 年度战略",
        "days_label": "约250交易日",
        "score": score_12m,
        "equity_range": eq_12m,
        "stance": stance_12m,
        "tone": tone_12m,
        "dca_pace": dca,
        "action": act_12m if mode != "compliant" else f"参考定位：{stance_12m}（{dca}），年度底仓参考区间 {eq_12m}。",
        "core_picks": core_12m_txt,
        "avoid_note": f"定投节奏：{dca}（拉长周期用时间平滑短期回撤）",
        "key_metric": f"ERP {erp_pct:.2f}%（PE {erp.get('pe_hs300', '—')} / 国债 {erp.get('cgb10y_pct', '—')}%）· 距年高回撤 {dd250:+.1f}%",
        "hist_ref": _fmt_hist_ref(erp, "12m"),
        "cadence": "每季度再平衡一次，忽略日内/单周情绪噪音，赚估值修复与复利的钱",
    }

    # 6) 一句话总览（把短期战术仓位 vs 3/6/12M 中长期目标打通）
    short_cap = decision.get("position_cap")
    summary = (
        f"短线纪律上限 {short_cap}%（防眼下震荡） → "
        f"3个月看 {eq_3m}（{stance_3m}）｜6个月看 {eq_6m}（{stance_6m}）｜12个月看 {eq_12m}（{dca}）"
    )

    return {
        "date": snapshot.get("date"),
        "summary": summary,
        "style_6m": style_short,
        "erp_pct": erp_pct,
        "erp_rank_5y": erp_rk,
        "horizons": [h3, h6, h12],
        "assets": asset_list,
        "model_note": "基于 2020–2026 沪深300(1600+日)与12行业实证：3M看估值+季度乖离+趋势，6M看ERP+低波+半年景气，12M看绝对ERP赔率(IC=+0.553)+回撤安全垫",
    }
