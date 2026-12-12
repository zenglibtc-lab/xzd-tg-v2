"""十条交易铁律单一真相决策引擎（v3.0 二维体制×情绪矩阵 + GJD硬压制 + 四维配置，支持 personal / compliant 双模式）。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from xzd.engine import indicators as ind


def _sgn(v: Optional[float], unit: str = "", nd: int = 2) -> str:
    return f"{v:+.{nd}f}{unit}" if v is not None else "n/a"


def _kline_stats(snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    date = snapshot["date"]
    bars = [b for b in ((snapshot.get("klines") or {}).get("sh000001") or []) if b["date"] <= date]
    if len(bars) < 21 or bars[-1]["date"] != date:
        return None
    amts = [b["amount"] / 1e8 for b in bars]
    ma5 = sum(amts[-5:]) / 5.0
    ma20 = sum(amts[-20:]) / 20.0
    ma20_prior = sum(amts[-21:-1]) / 20.0
    hi20 = max(b["high"] for b in bars[-20:])
    close = bars[-1]["close"]
    chg3 = (close / bars[-4]["close"] - 1.0) * 100.0 if len(bars) >= 4 and bars[-4]["close"] > 0 else 0.0
    return {
        "close": close,
        "hi20": hi20,
        "dist_hi_pct": round((close / hi20 - 1.0) * 100.0, 2) if hi20 else 0.0,
        "ratio_5_20": round(ma5 / ma20, 3) if ma20 else 1.0,
        "day_ratio": round(amts[-1] / ma20_prior, 3) if ma20_prior else 1.0,
        "chg3": round(chg3, 2),
    }


def _growth_metrics(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    date = snapshot["date"]
    klines = snapshot.get("klines") or {}
    indices = snapshot.get("indices") or {}
    cyb_pct = (indices.get("sz399006") or {}).get("pct")
    kc_pct = (indices.get("sh000688") or {}).get("pct")

    def _prev_pct(sym: str) -> Optional[float]:
        bars = [b for b in (klines.get(sym) or []) if b["date"] <= date]
        return bars[-2].get("pct") if len(bars) >= 2 else None

    p_cyb = _prev_pct("sz399006")
    p_kc = _prev_pct("sh000688")
    cur_vals = [x for x in (cyb_pct, kc_pct) if x is not None]
    prev_vals = [x for x in (p_cyb, p_kc) if x is not None]
    growth_pct = min(cur_vals) if cur_vals else 0.0
    prev_growth = min(prev_vals) if prev_vals else None
    cum_2d = (
        round(((1.0 + growth_pct / 100.0) * (1.0 + prev_growth / 100.0) - 1.0) * 100.0, 2)
        if prev_growth is not None else None
    )

    sh_bars = [b for b in (klines.get("sh000001") or []) if b["date"] <= date]
    down_streak = 0
    for b in reversed(sh_bars):
        if (b.get("pct") or 0.0) < 0:
            down_streak += 1
        else:
            break
    return {
        "cyb_pct": cyb_pct,
        "kc_pct": kc_pct,
        "growth_pct": growth_pct,
        "prev_growth": prev_growth,
        "cum_2d": cum_2d,
        "down_streak": down_streak,
    }


def rule1_sector_position(snapshot: Dict[str, Any], mode: str) -> Dict[str, Any]:
    pos = snapshot.get("sector_position")
    if not pos or pos.get("unavailable"):
        return {
            "id": "rule1", "icon": "⛔", "title": "板块位置：数据缺失（第1条）",
            "text": "缺当日板块 20 日位置切片数据；<b>不凭印象推荐任何方向</b>。",
            "level": "mute", "triggered": False,
        }
    hk = pos.get("high_kill") or []
    ls = pos.get("low_start") or []
    ov = pos.get("overextended_rebound") or []
    ov_names = "、".join(f"{c['name']}(5日{c['chg5']:+.1f}%)" for c in ov[:3])
    ov_tail = f" ⚡ 超跌急拉(5日>8%，勿追高)：{ov_names}。" if ov else ""
    if hk:
        names = "、".join(f"{c['name']}({c.get('chg20', 0):+.1f}%/当日{c.get('chg1', 0):+.1f}%)" for c in hk[:3])
        tail = f" 低位轮动关注：{'、'.join(c['name'] for c in ls[:3])}。" if ls else ""
        action = "模型判定属于高位回撤风险区，禁止逆势低吸。" if mode == "compliant" else "高位涨过并在下山，<b>坚决不抄底、不摊薄</b>。"
        return {
            "id": "rule1", "icon": "🚫", "title": "板块位置：高位杀跌，禁抄底（第1条）",
            "text": f"{names} —— {action}{tail}{ov_tail}", "level": "warn", "triggered": True,
        }
    watch = [c for c in ls if "可关注" in (c.get("flag") or "")]
    obs = [c for c in ls if "可关注" not in (c.get("flag") or "")]
    if watch:
        txt = "、".join(f"{c['name']}(20日{c['chg20']:+.1f}%·5日{c['chg5']:+.1f}%)" for c in watch[:3])
        extra = f" 另 {len(obs)} 个处观察档（{'、'.join(c['name'] for c in obs[:2])}）。" if obs else ""
        tail = "符合「前期低位+5日温和启动(≤8%)」量化筛选，供观察参考。" if mode == "compliant" else "20日位置低、5日温和放量启动(≤8%)，<b>符合「买没涨过的」方向</b>。"
        return {
            "id": "rule1", "icon": "👀", "title": "板块位置：低位方向出现资金承接（第1条）",
            "text": f"{txt} —— {tail}{extra}{ov_tail}", "level": "info", "triggered": True,
        }
    if ov:
        return {
            "id": "rule1", "icon": "⚡", "title": "板块位置：仅超跌急拉，严防追高（第1条）",
            "text": f"20日虽处低位但5日已暴涨超8%（{ov_names}），按 v3.0 护栏<b>禁止当低位首阳追涨</b>，等回踩。",
            "level": "warn", "triggered": True,
        }
    if obs:
        return {
            "id": "rule1", "icon": "⚪", "title": "板块位置：仅低位回暖观察（第1条）",
            "text": f"{'、'.join(c['name'] for c in obs[:3])} 尚在观察区，未满足低位启动完整条件，继续观望。",
            "level": "mute", "triggered": False,
        }
    return {
        "id": "rule1", "icon": "➖", "title": "板块位置：暂无明确高低切换信号（第1条）",
        "text": "无高位杀跌且无明显低位放量启动板块，保持不动。",
        "level": "mute", "triggered": False,
    }


def rule2_gjd_etf(snapshot: Dict[str, Any], mode: str) -> Dict[str, Any]:
    basket = snapshot.get("etf_basket")
    date = snapshot["date"]
    if not basket:
        return {
            "id": "rule2", "icon": "⛔", "title": "GJD 信号：ETF 篮子未取得（第2条）",
            "text": "缺宽基 ETF 申赎份额数据，本项不给结论 —— 不估测、不按 0 计。",
            "level": "mute", "triggered": False,
        }
    day_total = basket.get("day_total") or {}
    tot = day_total.get(date) if isinstance(day_total, dict) else None
    if tot is None or basket.get("unsettled"):
        return {
            "id": "rule2", "icon": "⏳", "title": "GJD 信号：份额待结算（第2条）",
            "text": f"{date} 宽基 ETF 申赎份额未全部结算（或 T+1 披露前），严禁按 0 流入处理，待结算后再评估。",
            "level": "mute", "triggered": False,
        }

    baskets = basket.get("baskets") or {}
    dates = sorted(d for d in (basket.get("dates") or []) if d <= date)
    per = {}
    for k, b in baskets.items():
        v = ((b.get("daily") or {}).get(date) or {}).get("net_yi")
        if v is not None:
            per[b.get("name") or k] = v

    streak = 0
    for d in reversed(dates):
        val = day_total.get(d)
        if val is not None and val > 0:
            streak += 1
        else:
            break

    settled_vals_3d = [day_total.get(d) for d in dates[-3:] if day_total.get(d) is not None]
    sum_3d = round(sum(settled_vals_3d), 2) if len(settled_vals_3d) == 3 else None
    redemption_danger = bool(
        tot <= -100.0
        or (sum_3d is not None and sum_3d <= -150.0)
        or any(v <= -100.0 for v in per.values())
    )

    big_txt = "、".join(f"{k} {v:+.1f}亿" for k, v in sorted(per.items(), key=lambda x: -abs(x[1]))[:3])
    if tot >= 300.0:
        lv, tag = "good", f"强净申购 {tot:+.1f} 亿（≥300 亿强信号线）"
        act = "机构大额申购信号显著，遵循分批渐进观察。" if mode == "compliant" else "GJD 强托底信号，<b>跟买需分多批，勿一次打满</b>。"
    elif any(v >= 100.0 for v in per.values()):
        lv, tag = "good", f"单篮子大额净申购（合计 {tot:+.1f} 亿）"
        act = "宽基出现百亿级申购托底。" if mode == "compliant" else "出现百亿级托底申购，<b>分批关注</b>。"
    elif redemption_danger:
        extra_3d = f"（近3日累计 {sum_3d:+.1f} 亿）" if (sum_3d is not None and sum_3d <= -150.0) else ""
        lv, tag = "danger", f"宽基大额净赎回（当日 {tot:+.1f} 亿{extra_3d}）"
        act = "宽基资金呈大额净流出，模型已联动触发仓位上限硬压制。" if mode == "compliant" else "出现大额赎回信号，<b>卖出要跟得快（已硬压权益上限 -15%）</b>。"
    elif streak >= 3:
        lv, tag = "info", f"连续 {streak} 日净申购（当日 {tot:+.1f} 亿）"
        act = "资金持续温和净流入。" if mode == "compliant" else "连续温和托底，保持纪律。"
    else:
        lv, tag = "info" if tot > 0 else "mute", f"常规申赎（当日 {tot:+.1f} 亿）"
        act = "未触及百亿/三百亿核心异动阈值。"
    return {
        "id": "rule2", "icon": "🏦", "title": f"GJD 信号：{tag}（第2条）",
        "text": f"主要标的：{big_txt or '暂无'}。{act}", "level": lv,
        "triggered": lv in ("good", "warn", "danger"),
        "redemption_danger": redemption_danger,
    }


def rule3_sell_point(snapshot: Dict[str, Any], signal: Dict[str, Any],
                     ks: Optional[Dict[str, Any]], gm: Dict[str, Any], mode: str) -> Dict[str, Any]:
    sh_pct = float(signal.get("sh_pct") or 0.0)
    amt = signal.get("amount_yi")
    ma20_amt = signal.get("amount_ma20_yi")
    amt_ratio = round(amt / ma20_amt, 2) if (amt and ma20_amt) else None
    dist_hi = ks["dist_hi_pct"] if ks else None
    near_high = bool(dist_hi is not None and dist_hi > -8.0)
    vol_heavy = bool(amt_ratio is not None and amt_ratio >= 1.2)
    bigline_drop = bool(sh_pct <= -2.0 or gm["growth_pct"] <= -3.0)
    bigline_hit = bool(bigline_drop and near_high)

    intra = snapshot.get("intraday_etf")
    intra_cyb = snapshot.get("intraday_etf_cyb")
    saw_300 = bool(intra and intra.get("cross", 0) >= 3 and intra.get("close_pos", 100) < 60.0)
    saw_cyb = bool(intra_cyb and intra_cyb.get("cross", 0) >= 3 and intra_cyb.get("close_pos", 100) < 60.0)
    sawtooth_hit = bool(saw_300 or saw_cyb)
    intra_parts = []
    if intra:
        intra_parts.append(f"510300 分时穿越 {intra['cross']} 次、尾盘收在日内 {intra['close_pos']:.0f}% 位")
    if intra_cyb:
        intra_parts.append(f"159915 创业板ETF 穿越 {intra_cyb['cross']} 次、尾盘 {intra_cyb['close_pos']:.0f}% 位")
    if intra_parts:
        intra_txt = "；".join(intra_parts)
    else:
        intra_txt = "主力 ETF 分时拉锯数据未取得（非当日实时或未采集成交明细，不作「无拉锯」推定）"

    g_txt = f"成长端 {_sgn(gm['growth_pct'])}%（创业板 {_sgn(gm['cyb_pct'])}% / 科创50 {_sgn(gm['kc_pct'])}%），上证 {_sgn(sh_pct)}%"

    if bigline_hit and vol_heavy and sawtooth_hit:
        act = "触发高风险放量阴线叠加分时滞涨组合，模型提示分阶段降低敞口。" if mode == "compliant" else "<b>大阴线+放量+高位+分时拉锯四条件齐备，按规则减 1/3 → 次日无力再减 1/3</b>。"
        return {
            "id": "rule3", "icon": "🔴", "title": "卖点信号：完整触发（第3条）",
            "text": f"{g_txt}，量能 {amt_ratio:.2f}×MA20，距20日高点 {_sgn(dist_hi, '%', 1)}，{intra_txt}。{act}",
            "level": "danger", "triggered": True, "sell_full": True, "bigline_warn": True,
        }
    if bigline_hit and vol_heavy:
        act = "放量杀跌成立，建议严控下行风险并警惕反抽乏力。" if mode == "compliant" else "大阴线＋放量＋高位三条件齐备，<b>如次日反抽无力或破 MA20 即按 1/3 阶梯减仓</b>。"
        return {
            "id": "rule3", "icon": "🔴", "title": "卖点信号：大阴线放量条件成立（第3条）",
            "text": f"{g_txt}，量能 {amt_ratio:.2f}×MA20，距20日高点 {_sgn(dist_hi, '%', 1)}；{intra_txt}。{act}",
            "level": "danger", "triggered": True, "sell_full": True, "bigline_warn": True,
        }
    if bigline_hit:
        act = "跌幅与高位满足但量能未放大，列入一级风控预警。" if mode == "compliant" else "跌幅与高位达标，但成交 %.2f×MA20 未达 1.2× 放量线，<b>列一级预警，破 MA20 即减 1/3</b>。" % (amt_ratio or 0)
        return {
            "id": "rule3", "icon": "🟠", "title": "卖点信号：高位急跌一级预警（第3条）",
            "text": f"{g_txt}；{intra_txt}。{act}",
            "level": "warn", "triggered": False, "sell_full": False, "bigline_warn": True,
        }
    return {
        "id": "rule3", "icon": "➖", "title": "卖点信号：未触发（第3条）",
        "text": f"{g_txt}，未同时满足『大阴线阈值＋≥1.2×放量＋高位』条件；{intra_txt}。",
        "level": "mute", "triggered": False, "sell_full": False, "bigline_warn": False,
    }


def rule7_margin_balance(snapshot: Dict[str, Any], signal: Dict[str, Any], mode: str) -> Dict[str, Any]:
    m = snapshot.get("margin")
    if not m or m.get("balance_tn") is None:
        return {
            "id": "rule7", "icon": "⛔", "title": "融资余额：数据未取得（第7条）",
            "text": "两融余额序列暂未取得，本卡不作杠杆顶部判断 —— 不估算。",
            "level": "mute", "triggered": False, "leverage_danger": False,
        }
    bal = m["balance_tn"]
    rk = m.get("rank_1y")
    chg5 = m.get("chg5_pct")
    from_hi = m.get("from_high_pct")
    lr = m.get("leverage_ratio_pct")
    lrk = m.get("leverage_rank_1y")
    stale = f"（{m['date'][5:].replace('-', '/')} 数据，T+1 滞后）" if m["date"] != snapshot["date"] else ""

    if rk is not None and rk >= 90.0:
        rtxt, lv = f"近1年 <b>{rk:.1f}%</b> 分位（顶部高热区）", "danger"
    elif rk is not None and rk >= 75.0:
        rtxt, lv = f"近1年 <b>{rk:.1f}%</b> 分位（偏高）", "warn"
    elif rk is not None and rk <= 25.0:
        rtxt, lv = f"近1年 <b>{rk:.1f}%</b> 分位（低位区）", "good"
    else:
        rtxt, lv = f"近1年 <b>{rk:.1f}%</b> 分位（中性）" if rk is not None else "分位待补", "info"

    extra = ""
    if chg5 is not None and chg5 <= -3.0:
        extra = f"；5日 <b>{chg5:+.1f}%</b> 快速去化，杠杆抛压仍在释放"
        lv = "danger"
    elif chg5 is not None and chg5 >= 3.0:
        extra = f"；5日 <b>{chg5:+.1f}%</b> 快速加仓"
        if lv == "info":
            lv = "warn"
    elif chg5 is not None:
        extra = f"；5日 {chg5:+.1f}%"

    lev_txt = ""
    if lr is not None:
        abs_lv = "历史高位" if lr >= 3.8 else ("偏高" if lr >= 3.2 else ("低位" if lr <= 2.0 else "中性"))
        lev_txt = f"；杠杆率 <b>{lr:.2f}%</b>（绝对{abs_lv}" + (f"，近1年 {lrk:.0f}% 分位" if lrk is not None else "") + "）"
        if rk is not None and rk <= 25.0 and lrk is not None and lrk >= 70.0:
            lev_txt += " —— ⚠️ <b>被动抬杠杆背离</b>（余额低但市值缩水更快，防强平风险）"
            if lv in ("good", "info"):
                lv = "warn"

    state = signal["state"]
    cross = ""
    if state in ("HOT", "BIBI") and rk is not None and rk >= 85.0:
        cross = " ｜ 🔴 <b>情绪过热+杠杆高位：双顶警示</b>"
        lv = "danger"
    elif state == "HOT" and rk is not None and rk <= 30.0:
        if lrk is not None and lrk >= 70.0:
            cross = " ｜ ⚠️ 情绪偏热但杠杆率仍高，按保守风控上限执行"
            if lv == "info":
                lv = "warn"
        else:
            cross = " ｜ 情绪过热但杠杆低位：属短期情绪脉冲，非杠杆驱动大顶"
    elif state == "DIDI" and rk is not None and rk <= 25.0 and (lrk is None or lrk < 70.0):
        cross = " ｜ 🟢 <b>情绪冰点+杠杆出清：双重底部特征</b>"
        if lv == "info":
            lv = "good"

    div = m.get("divergence") or {}
    if div.get("divergence"):
        cross += f" ｜ 🔴 {div.get('text')}"
        lv = "danger"

    icon = {"danger": "🔴", "warn": "🟠", "good": "🟢"}.get(lv, "💳")
    from_txt = f"（距年内高点 {from_hi:.1f}%）" if (from_hi is not None and from_hi < -10) else ""
    return {
        "id": "rule7", "icon": icon, "title": f"融资余额：{bal:.2f} 万亿（第7条）",
        "text": f"两市融资余额 <b>{bal:.2f} 万亿</b>{stale} · {rtxt}{extra}{from_txt}{lev_txt}{cross}。",
        "level": lv, "triggered": lv in ("danger", "warn"),
        "leverage_danger": bool(lv == "danger"),
    }


def rule8_volume_divergence(snapshot: Dict[str, Any], signal: Dict[str, Any],
                            ks: Optional[Dict[str, Any]], mode: str) -> Dict[str, Any]:
    if not ks:
        return {
            "id": "rule8", "icon": "➖", "title": "量能背离：样本不足（第8条）",
            "text": "K线样本不足 21 日，本条跳过。", "level": "mute", "triggered": False,
        }
    sh_pct = float(signal.get("sh_pct") or 0.0)
    r520 = ks["ratio_5_20"]
    dr = ks["day_ratio"]
    dist_hi = ks["dist_hi_pct"]
    cond_px = (ks["chg3"] > 0) or (sh_pct > 0)
    cond_vol = (r520 < 0.95) or (dr < 0.80)
    cond_pos = dist_hi > -8.0

    head = f"沪市 5/20 日均量比 <b>{r520:.3f}</b>、当日量能比 <b>{dr:.2f}×MA20</b>、距20日高点 <b>{dist_hi:.1f}%</b>。"
    if cond_px and cond_vol and cond_pos:
        act = "价格高位上涨但量能萎缩，提示上攻动能衰减。" if mode == "compliant" else "<b>价涨量缩＋相对高位：涨不动预警</b>，逢急涨提前减 1/3。"
        return {
            "id": "rule8", "icon": "📉", "title": "量能背离：确认（价涨量缩·高位，第8条）",
            "text": head + act, "level": "danger", "triggered": True,
        }
    if cond_px and cond_vol:
        return {
            "id": "rule8", "icon": "🟠", "title": "量能背离：预警（价涨量缩·位置不高，第8条）",
            "text": head + "价格回升但量能未跟上，属反弹无力而非高位卖点，暂观察。",
            "level": "warn", "triggered": True,
        }
    if cond_px:
        quality = "有增量资金配合，上涨结构健康。" if (r520 >= 1.10 or dr >= 1.20) else "量能平稳但尚不足 1.2× 放量确认线，持续性待观察。"
        return {
            "id": "rule8", "icon": "🟢" if r520 >= 1.10 else "➖",
            "title": "量能背离：未触发（价涨量稳/放量，第8条）",
            "text": head + quality, "level": "info" if r520 >= 1.10 else "mute", "triggered": False,
        }
    if dr < 0.80:
        return {
            "id": "rule8", "icon": "➖", "title": "量能背离：下跌缩量（第8条）",
            "text": head + "价格回落且缩量属抛压收敛观察态，非价涨量缩背离；需配合情绪冰点确认买点。",
            "level": "mute", "triggered": False,
        }
    return {
        "id": "rule8", "icon": "➖", "title": "量能背离：未触发（第8条）",
        "text": head + "当前未构成价涨量缩背离结构。", "level": "mute", "triggered": False,
    }


def rule9_leverage_buy(snapshot: Dict[str, Any], mode: str) -> Dict[str, Any]:
    m = snapshot.get("margin") or {}
    ratio = m.get("buy_ratio_pct")
    if ratio is None:
        return {
            "id": "rule9", "icon": "⛔", "title": "融资买入占比：数据缺失（第9条）",
            "text": "缺对应日期融资买入额或两市成交额，本条不给结论 —— 不估算。",
            "level": "mute", "triggered": False, "squeeze_buy": False,
        }
    rk = m.get("buy_ratio_rank_55d")
    chg = m.get("buy_ratio_ma5_vs_ma20_pct")
    buy_yi = m.get("buy_yi") or 0.0
    amt_yi = m.get("amount_yi") or 0.0
    head = f"融资买入 <b>{buy_yi:.0f} 亿</b> / 两市成交 {amt_yi:.0f} 亿 = <b>{ratio:.2f}%</b>"
    if rk is not None:
        head += f"，近{m.get('buy_samples') or 55}日 <b>{rk:.1f}%</b> 分位"
    if chg is not None:
        head += f"；5日均/20日均 <b>{chg:+.1f}%</b>"

    if rk is not None and rk >= 85.0:
        return {
            "id": "rule9", "icon": "🔥", "title": "融资买入占比：杠杆热情狂热（第9条）",
            "text": head + " —— 买盘高度依赖杠杆，结构较脆弱。", "level": "danger",
            "triggered": True, "squeeze_buy": False,
        }
    if rk is not None and rk <= 15.0:
        retreat = bool(chg is not None and chg < -10.0)
        return {
            "id": "rule9", "icon": "🟠" if retreat else "🟢",
            "title": "融资买入占比：冰点（杠杆参与极低，第9条）",
            "text": head + (" —— 杠杆资金仍在系统性撤退。" if retreat else " —— 属于无人借钱买而非爆仓。"),
            "level": "warn" if retreat else "good", "triggered": retreat, "squeeze_buy": retreat,
        }
    if chg is not None and chg < -10.0:
        return {
            "id": "rule9", "icon": "🟠", "title": "融资买入占比：杠杆买盘撤退（第9条）",
            "text": head + " —— 5日均明显走低，弹性减弱。",
            "level": "warn", "triggered": True, "squeeze_buy": True,
        }
    if rk is not None and rk >= 70.0:
        return {
            "id": "rule9", "icon": "🟠", "title": "融资买入占比：偏热（第9条）",
            "text": head + " —— 杠杆参与度偏高，注意波动放大。",
            "level": "warn", "triggered": True, "squeeze_buy": False,
        }
    return {
        "id": "rule9", "icon": "⚪", "title": "融资买入占比：中性（第9条）",
        "text": head + " —— 杠杆流量热情正常。", "level": "info", "triggered": False, "squeeze_buy": False,
    }


def rule10_breadth_divergence(snapshot: Dict[str, Any], signal: Dict[str, Any], mode: str) -> Dict[str, Any]:
    if signal.get("degraded") or signal.get("up_ratio") is None:
        return {
            "id": "rule10", "icon": "⛔", "title": "板块内部背离：缺广度数据跳过（第10条）",
            "text": "本次缺全市场上涨占比数据，第 10 条「假红盘」检测跳过 —— 不估算。",
            "level": "mute", "triggered": False, "strong_div": False,
        }
    sh_pct = float(signal.get("sh_pct") or 0.0)
    up_ratio = float(signal["up_ratio"])
    up_prev = signal.get("up_ratio_prev")
    d_up = signal.get("delta_up_ratio")
    ul = int(signal.get("uplimit") or 0)
    # 尽量用前一日同源涨停数
    ul_prev = signal.get("_prev_uplimit")
    ul_drop = ((ul - ul_prev) / ul_prev * 100.0) if (ul_prev and ul_prev > 0) else None

    c1 = sh_pct > 0
    c2 = bool(ul_drop is not None and ul_drop < -30.0)
    c3 = bool(d_up is not None and d_up < -15.0)

    detail = f"上证 <b>{sh_pct:+.2f}%</b>，涨停 {ul_prev if ul_prev is not None else '?'}→<b>{ul} 家</b>，上涨占比 {up_prev if up_prev is not None else '?'}%→<b>{up_ratio:.2f}%</b>（{_sgn(d_up, 'pp', 1)}）"
    if c1 and c2 and c3:
        act = "模型识别为权重护盘、个股赚钱效应急剧收缩，不宜在红盘中追涨。" if mode == "compliant" else "<b>强背离确认（假红盘：权重护盘、个股失血）</b>，停止加仓，仓位上限压制到 70%。"
        return {
            "id": "rule10", "icon": "🎭", "title": "板块内部背离：强背离（假红盘，第10条）",
            "text": f"{detail} —— {act}", "level": "danger", "triggered": True, "strong_div": True,
        }
    if c1 and (c2 or c3):
        return {
            "id": "rule10", "icon": "🟠", "title": "板块内部背离：弱背离（第10条）",
            "text": f"{detail} —— 指数红盘但赚钱效应局部衰减，观望勿追高。",
            "level": "warn", "triggered": True, "strong_div": False,
        }
    if c1:
        if up_ratio >= 65.0:
            desc = "个股普涨共振，红盘含金量较高。"
        elif up_ratio >= 45.0:
            desc = "未触及假红盘背离阈值，但个股仍属结构分化，非全面普涨。"
        else:
            desc = "虽未触发环比衰减阈值，但绝对上涨占比仍偏冷（<45%），不宜误判为普涨。"
        return {
            "id": "rule10", "icon": "⚪", "title": "板块内部背离：未触发（第10条）",
            "text": f"{detail} —— {desc}", "level": "mute", "triggered": False, "strong_div": False,
        }
    return {
        "id": "rule10", "icon": "➖", "title": "板块内部背离：指数未涨，不适用（第10条）",
        "text": f"{detail} —— 指数收跌，不属「假红盘」场景。",
        "level": "mute", "triggered": False, "strong_div": False,
    }


DEFAULT_REGIME_MATRIX = {
    "BULL": {"ICE": 80, "NEUTRAL": 75, "HOT": 70, "EXTREME": 55},
    "RANGE": {"ICE": 65, "NEUTRAL": 50, "HOT": 35, "EXTREME": 30},
    "BEAR": {"ICE": 35, "NEUTRAL": 20, "HOT": 15, "EXTREME": 15},
}


def compute_position_cap(signal: Dict[str, Any], flags: Dict[str, bool],
                         v3_cfg: Optional[Dict[str, Any]] = None) -> Tuple[int, str]:
    """v3.0 二维体制×情绪仓位矩阵 + GJD净赎回硬压制（无 v3 体制字段时严格兼容旧版四态映射）。"""
    state = signal["state"]
    trend_ok = bool(signal.get("trend_confirmed"))
    regime = signal.get("regime")
    eband = signal.get("emotion_band")
    emo_e = signal.get("emotion_e")

    if isinstance(regime, dict) and regime.get("code") in DEFAULT_REGIME_MATRIX and eband:
        rc = regime["code"]
        rlbl = regime.get("label") or rc
        matrix = (v3_cfg or {}).get("regime_matrix") or DEFAULT_REGIME_MATRIX
        cap = int((matrix.get(rc) or DEFAULT_REGIME_MATRIX[rc]).get(eband, 50))
        base_reason = f"v3二维矩阵[{rlbl}×纯情绪E={emo_e:.1f}({eband})] → 权益上限 {cap}%"
        if state == "BIBI":
            bibi_cap = 30 if trend_ok else 40
            if bibi_cap < cap:
                cap = bibi_cap
                base_reason += f"；叠加BIBI到顶压至 {bibi_cap}%"
    else:
        if state == "BIBI":
            cap = 30 if trend_ok else 40
            base_reason = "哔哔哔+趋势确认 → 上限 30%" if trend_ok else "哔哔哔(趋势未确认) → 上限 40%"
        elif state == "HOT":
            cap = 60
            base_reason = "过热 → 停止加仓，上限 60%"
        elif state == "DIDI":
            cap = 80
            base_reason = "滴滴滴 → 分批低吸（先 70% 再择机 80%，短线 +5~8% 兑现）"
        else:
            cap = 80
            base_reason = "正常区 → 硬上限 80%"

    # ERP 股权风险溢价战略估值锚（实证：ERP<=P25 昂贵区未来60日胜率仅25.9%，硬压-10%；ERP>=P75 历史便宜区给+5%底仓保护）
    erp = signal.get("erp")
    if isinstance(erp, dict) and erp.get("rank_5y") is not None and isinstance(regime, dict):
        erk = float(erp["rank_5y"])
        if erk <= 25.0:
            cap = max(15, cap - 10)
            base_reason += f"；ERP估值偏贵(5年{erk:.0f}%分位)收紧-10%"
        elif erk >= 75.0 and state != "BIBI" and cap < 75:
            cap = min(80, cap + 5)
            base_reason += f"；ERP估值低估安全垫(5年{erk:.0f}%分位)+5%"

    suppressors: List[Tuple[int, str]] = []
    if flags.get("gjd_redemption_danger") and (
        (emo_e is not None and float(emo_e) >= 70.0) or state in ("HOT", "BIBI")
    ):
        pen = int((v3_cfg or {}).get("gjd_redemption_cap_penalty", 15))
        suppressors.append((max(15, cap - pen), f"第2条GJD大额净赎回叠加过热硬压-{pen}%"))
    if flags.get("sell_full"):
        suppressors.append((35, "第3条卖点成立压制至 35%"))
    if state == "HOT" and flags.get("leverage_danger"):
        suppressors.append((40, "过热+杠杆高危双顶压制至 40%"))
    if flags.get("bigline_warn") and cap > 60:
        suppressors.append((60, "高位急跌一级预警压制至 60%"))
    if flags.get("strong_div") and cap > 70:
        suppressors.append((70, "第10条假红盘强背离压制至 70%"))
    if flags.get("downward_squeeze") and cap > 70:
        suppressors.append((70, "向下收敛压制至 70%"))

    for sc, s_reason in suppressors:
        if sc < cap:
            cap = sc
            base_reason += f"；按补充 E（{s_reason}）"
    return cap, base_reason


def evaluate_all_rules(snapshot: Dict[str, Any], signal: Dict[str, Any],
                       prev_signal: Optional[Dict[str, Any]] = None,
                       mode: str = "personal",
                       prev_decision: Optional[Dict[str, Any]] = None,
                       cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    v3_cfg = (cfg or {}).get("v3_strategy") or {}
    sig_view = dict(signal)
    sh_bars = [b for b in ((snapshot.get("klines") or {}).get("sh000001") or []) if b["date"] <= signal["date"]]
    prev_trade_date = sh_bars[-2]["date"] if len(sh_bars) >= 2 else None
    is_adjacent_prev = bool(
        prev_signal and (prev_trade_date is None or prev_signal.get("date") == prev_trade_date)
    )
    if is_adjacent_prev and prev_signal:
        sig_view["_prev_uplimit"] = prev_signal.get("uplimit")
    elif snapshot.get("prev_uplimit") is not None:
        sig_view["_prev_uplimit"] = snapshot.get("prev_uplimit")
    ks = _kline_stats(snapshot)
    gm = _growth_metrics(snapshot)

    r3 = rule3_sell_point(snapshot, sig_view, ks, gm, mode)
    r10 = rule10_breadth_divergence(snapshot, sig_view, mode)
    r8 = rule8_volume_divergence(snapshot, sig_view, ks, mode)
    r9 = rule9_leverage_buy(snapshot, mode)
    r2 = rule2_gjd_etf(snapshot, mode)
    r7 = rule7_margin_balance(snapshot, sig_view, mode)
    r1 = rule1_sector_position(snapshot, mode)

    p15 = (sig_view.get("thr") or {}).get("p15", 30.0)
    near_didi = (sig_view["si"] - p15) < 3.0
    downward_squeeze = bool(
        sig_view["state"] == "NORMAL"
        and near_didi
        and (r9.get("squeeze_buy") or r8["level"] in ("warn", "danger"))
    )

    flags = {
        "sell_full": bool(r3.get("sell_full")),
        "bigline_warn": bool(r3.get("bigline_warn")),
        "strong_div": bool(r10.get("strong_div")),
        "leverage_danger": bool(r7.get("leverage_danger")),
        "downward_squeeze": downward_squeeze,
        "gjd_redemption_danger": bool(r2.get("redemption_danger")),
    }
    pos_cap, cap_reason = compute_position_cap(sig_view, flags, v3_cfg=v3_cfg)

    # v3.0 四维组合配比（权益红利/宽基/限额双创 + 10Y国债 + 趋势黄金 + 现金底线 + 10%调仓死区）
    regime_obj = sig_view.get("regime") or {}
    regime_code = regime_obj.get("code", "RANGE")
    prev_alloc = (prev_decision or {}).get("allocation") if is_adjacent_prev else None
    allocation = ind.compute_four_dim_allocation(
        regime_code=regime_code,
        equity_cap_pct=pos_cap,
        klines=snapshot.get("klines") or {},
        target_date=sig_view["date"],
        prev_alloc=prev_alloc,
        v3_cfg=v3_cfg,
    )
    aw = allocation["weights"]
    atr_cyb = sig_view.get("atr_cyb") or sig_view.get("atr_sh") or {}
    atr_txt = (
        f"；ATR止盈参考：达+8%先卖1/3锁垫，余下2/3按自高点回撤 <b>-{atr_cyb['trailing_stop_pct']:.1f}%</b>(1.8×ATR)移动止盈"
        if atr_cyb.get("trailing_stop_pct") else ""
    )

    r4_6 = {
        "id": "rule4_6", "icon": "📏", "title": f"仓位与四维配置：权益上限 {pos_cap}%（第4、6条 · v3.0）",
        "text": (
            f"SI <b>{sig_view['si']:.1f}</b>（{sig_view['state']}）→ {cap_reason}。"
            f"四维建议：<b>权益 {allocation['equity_total']}%</b>（红利低波 {aw['div_low']}% / 宽基 {aw['broad_core']}% / 限额成长 {aw['growth_cap']}%）+"
            f"<b>防御 {allocation['defensive_total']}%</b>（10Y国债 {aw['bond_10y']}% / 黄金 {aw['gold_etf']}% / 现金 {aw['cash']}%）。"
            + ("模型仅作风险敞口参考。" if mode == "compliant" else f"{allocation['action_note']}{atr_txt}。")
        ),
        "level": "warn" if pos_cap <= 55 else ("good" if sig_view["state"] == "DIDI" else "info"),
        "triggered": True,
    }

    items = [r3, r10, r8, r9, r2, r7, r1, r4_6]
    si = sig_view["si"]
    state = sig_view["state"]
    trend_ok = sig_view["trend_confirmed"]
    date_short = sig_view["date"][5:].replace("-", "/")

    # ---- 一句话结论 verdict ----
    if flags["sell_full"] or (state == "BIBI" and trend_ok) or (state == "HOT" and flags["leverage_danger"]):
        verdict = (
            f"🔴 <b>风险提示：降低权益敞口。</b> 模型触发高风险共振（SI {si:.1f}），建议风险敞口上限参考 <b>{pos_cap}%</b>。"
            if mode == "compliant"
            else f"🔴 <b>今天要动手：逐批减仓。</b> 卖点/高危顶部共振成立（SI {si:.1f}），按 1/3→1/3→清执行，仓位上限 <b>{pos_cap}%</b>。"
        )
        verdict_tone = "danger"
    elif flags["bigline_warn"]:
        verdict = (
            f"🟠 <b>风控预警：控制敞口。</b> 成长端出现高位急跌（{_sgn(gm['growth_pct'])}%），严守 <b>{pos_cap}%</b> 上限，观察是否放量破位。"
            if mode == "compliant"
            else f"🟠 <b>今天不动手，但守死纪律。</b> 成长端高位急跌（{_sgn(gm['growth_pct'])}%），未放量暂列预警；<b>不加仓、不抄底</b>，仓位上限 <b>{pos_cap}%</b>。"
        )
        verdict_tone = "warn"
    elif state == "HOT":
        verdict = (
            f"🟡 <b>温度偏热：控制追高冲动。</b> SI {si:.1f} 处于偏热区，参考敞口上限 <b>{pos_cap}%</b>，注意逢高分散风险。"
            if mode == "compliant"
            else f"🟡 <b>今天不动手，但守纪律。</b> SI {si:.1f} 处于过热区，停止加仓、逢急涨减 1/3，仓位上限 <b>{pos_cap}%</b>。"
        )
        verdict_tone = "warn"
    elif state == "DIDI":
        c2 = "已连续 2 日确认" if sig_view.get("consecutive_confirmed") else "首次落入，待连续 2 日确认"
        verdict = (
            f"🟢 <b>情绪低温区：可关注分批配置窗口。</b> SI {si:.1f} 处滴滴滴区（{c2}），参考敞口上限 <b>{pos_cap}%</b>。"
            if mode == "compliant"
            else f"🟢 <b>可低吸，但分批。</b> SI {si:.1f} 进入滴滴滴区（{c2}），先试探不打满，上限 <b>{pos_cap}%</b>，短线 +5~8% 兑现。"
        )
        verdict_tone = "good"
    elif flags["strong_div"] or downward_squeeze:
        verdict = (
            f"🟡 <b>结构约束：暂缓新增仓位。</b> 指数与内部结构出现背离/收敛，参考上限压低至 <b>{pos_cap}%</b>。"
            if mode == "compliant"
            else f"🟡 <b>今天不加仓，等信号。</b> 触发{'假红盘强背离' if flags['strong_div'] else '向下收敛'}，上限由 80% 压至 <b>{pos_cap}%</b>。"
        )
        verdict_tone = "warn"
    else:
        verdict = (
            f"⚪ <b>市场温度中性：维持既有配置观察。</b> SI {si:.1f} 位于中性区间，参考敞口上限 <b>{pos_cap}%</b>。"
            if mode == "compliant"
            else f"⚪ <b>今天不用动手。</b> SI {si:.1f} 位于中性区间，无核心买卖信号，仓位上限 <b>{pos_cap}%</b>，少操作就是赚钱。"
        )
        verdict_tone = "mute"

    # ---- why / how / warn 严格数据驱动 ----
    why_parts = [f"SI {si:.1f}（{date_short} 收盘，{sig_view['state_reason']}）"]
    if prev_signal:
        d_si = si - float(prev_signal["si"])
        if is_adjacent_prev:
            why_parts.append(f"较前一交易日 {d_si:+.1f}")
        else:
            p_short = prev_signal["date"][5:].replace("-", "/")
            why_parts.append(f"较上次记录({p_short}) {d_si:+.1f}")
    if sig_view.get("amount_yi") and sig_view.get("amount_ma20_yi"):
        ar = sig_view["amount_yi"] / sig_view["amount_ma20_yi"]
        why_parts.append(f"两市成交 {sig_view['amount_yi']:.0f} 亿（{ar:.2f}×MA20）")
    if ks:
        why_parts.append(f"上证距20日高点 {ks['dist_hi_pct']:+.1f}%")
    if sig_view.get("style_spread"):
        st = sig_view["style_spread"]
        why_parts.append(f"风格：{st['regime']}（大小盘1D差 {st['spread_1d']:+.2f}%）")
    why = "；".join(why_parts) + "。"
    if sig_view.get("degraded"):
        why += " ⚠️ 缺广度降级计算（S2 未计入，余下五因子重归一化）。"
    if sig_view.get("source_discontinuity_note"):
        why += " " + sig_view["source_discontinuity_note"]

    if mode == "compliant":
        how = (
            f"<b>已持仓位</b>：依据模型温度（当前 {state}）对照自身风险承受力做动态再平衡，参考敞口上限 {pos_cap}%；"
            "<b>观望资金</b>：坚持位置优先与分批原则，避免情绪脉冲期追高，入场前预设退出条件。"
        )
    else:
        if state == "BIBI" or flags["sell_full"]:
            how = "<b>有仓</b>：分批止盈减仓（1/3→1/3→清），不心存侥幸；<b>空仓</b>：绝不接最后一棒，等情绪出清。"
        elif state == "HOT" or flags["bigline_warn"]:
            how = "<b>有仓</b>：停止加仓，逢急涨或反抽无力分批兑现；<b>空仓</b>：管住手不追高，等回踩。"
        elif state == "DIDI":
            how = "<b>有仓</b>：拿稳不恐慌杀跌；<b>空仓</b>：分批低吸（先上计划内首仓），短线 +5~8% 及时落袋。"
        else:
            how = "<b>有仓</b>：按纪律持有，破位按 -8% 减半/-12% 清仓执行；<b>空仓</b>：只看低位刚启动方向，无信号不动。"

    warn_segs = []
    if sig_view.get("up_ratio") is not None:
        zha_seg = f" · 真实炸板率 {sig_view['real_zha_rate_pct']:.1f}%" if sig_view.get("real_zha_rate_pct") is not None else ""
        pro_seg = f" · 连板晋级率 {sig_view['promotion_rate_pct']:.1f}%" if sig_view.get("promotion_rate_pct") is not None else ""
        warn_segs.append(
            f"🔔 涨停 {sig_view['uplimit']} 家 · 跌停 {sig_view['dnlimit']} 家{zha_seg}{pro_seg} · "
            f"上涨占比 {sig_view['up_ratio']:.2f}%（{_sgn(sig_view.get('delta_up_ratio'), 'pp', 1)}）"
        )
    else:
        warn_segs.append(f"🔔 涨停 {sig_view['uplimit']} 家 · 跌停 {sig_view['dnlimit']} 家 · 广度未取得（降级模式）")

    ov = snapshot.get("overnight") or {}
    if ov.get("tone") == "danger":
        warn_segs.append(f"{ov.get('light')}：{ov.get('summary')}")

    zf = sig_view.get("z_factor") or {}
    if zf.get("status") in ("强窗口", "窗口内"):
        warn_segs.append(f"🧭 {zf.get('note')}")
    w5 = sig_view.get("weekly_ma5") or {}
    if w5.get("wma5"):
        warn_segs.append(
            f"📐 周线MA5({w5['week_end_date'][5:].replace('-', '/')}): {w5['wma5']:.2f} "
            f"[{w5['status']} {w5['dist_pct']:+.2f}%{' · 5周高点下移' if w5.get('lower_highs') else ''}]"
        )
    if sig_view.get("narrow_euphoria"):
        warn_segs.append("⚠️ 窄度狂热预警（S6_raw≥8 且 S2<3）")
    warn = " ｜ ".join(warn_segs)

    decision_out = {
        "date": sig_view["date"],
        "mode": mode,
        "strategy_version": v3_cfg.get("version", "v3.2-horizon"),
        "si": si,
        "state": state,
        "emotion_e": sig_view.get("emotion_e"),
        "emotion_band": sig_view.get("emotion_band"),
        "regime": regime_obj,
        "allocation": allocation,
        "erp": snapshot.get("erp") or sig_view.get("erp"),
        "overnight": snapshot.get("overnight"),
        "sector_radar": snapshot.get("sector_radar"),
        "atr_sh": sig_view.get("atr_sh"),
        "atr_cyb": sig_view.get("atr_cyb"),
        "trend_confirmed": trend_ok,
        "consecutive_confirmed": sig_view.get("consecutive_confirmed", False),
        "position_cap": pos_cap,
        "cap_reason": cap_reason,
        "verdict": verdict,
        "verdict_tone": verdict_tone,
        "items": items,
        "why": why,
        "how": how,
        "warn": warn,
        "margin": snapshot.get("margin"),
    }
    try:
        from xzd.engine import horizon as h_eng
        decision_out["horizon_advice"] = h_eng.compute_horizon_advice(snapshot, sig_view, decision_out, mode=mode)
    except Exception:
        decision_out["horizon_advice"] = None
    return decision_out
