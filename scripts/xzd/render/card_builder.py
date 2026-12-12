"""卡片数据合成（修复 trend.ratio 缺失与口径一致性）及 HTML 注入。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from xzd import config, gates, store


STATE_STYLE = {
    "DIDI": {
        "pillA": "滴滴滴触发 · 进入看多翻转区",
        "pillABg": "linear-gradient(90deg,#2E7DD1,#5B9BE0)",
        "pillB": "🥶 看多翻转",
        "pillBg": "#E8F1FB", "pillFg": "#2E7DD1", "pillBd": "#BBD4EE",
        "label": "滴滴滴·看多翻转", "color": "#2E7DD1",
    },
    "NORMAL": {
        "pillA": "正常区间 · 跟随十条铁律",
        "pillABg": "linear-gradient(90deg,#2E9E62,#5BBE7E)",
        "pillB": "😐 正常持有",
        "pillBg": "#E8F7EE", "pillFg": "#2E9E62", "pillBd": "#BFE6CF",
        "label": "正常", "color": "#2E9E62",
    },
    "HOT": {
        "pillA": "情绪过热 · 严守仓位防守",
        "pillABg": "linear-gradient(90deg,#F08519,#F5A94E)",
        "pillB": "😬 过热",
        "pillBg": "#FFF3E6", "pillFg": "#D96A10", "pillBd": "#F0DDB8",
        "label": "过热", "color": "#F08519",
    },
    "BIBI": {
        "pillA": "哔哔哔触发 · 进入看空风险区",
        "pillABg": "linear-gradient(90deg,#E23B3B,#F0693C)",
        "pillB": "🥵 看空风险",
        "pillBg": "#FDECEC", "pillFg": "#D93025", "pillBd": "#F5C6C6",
        "label": "哔哔哔·看空", "color": "#E23B3B",
    },
}


def build_card_data(
    snapshot: Dict[str, Any],
    signal: Dict[str, Any],
    decision: Dict[str, Any],
    signals_history: List[Dict[str, Any]],
    card_date: Optional[str] = None,
    mode: str = "personal",
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    cfg = cfg or config.load_config()
    data_date = snapshot["date"]
    card_date = card_date or gates.now_cst().strftime("%Y-%m-%d")
    win_days = int(cfg["render"].get("trend_window", 22))

    # 1) 近 N 日趋势（只纳入同版本非降级记录，并保留完整 up_ratio 柱体！）
    valid_hist = [
        s for s in signals_history
        if s.get("date", "") <= data_date
        and s.get("algo") == signal.get("algo")
        and not s.get("degraded")
        and s.get("si") is not None
    ]
    if signal.get("date") == data_date and all(s.get("date") != data_date for s in valid_hist):
        valid_hist.append(signal)
    valid_hist.sort(key=lambda x: x["date"])

    trend: List[Dict[str, Any]] = []
    for s in valid_hist[-win_days:]:
        st = s.get("state", "NORMAL")
        meta = STATE_STYLE.get(st, STATE_STYLE["NORMAL"])
        trend.append({
            "date": s["date"],
            "ratio": s.get("up_ratio"),   # 彻底修复旧版写死 None 导致红绿柱体隐身的 Bug！
            "index_up": bool((s.get("sh_pct") or 0.0) >= 0),
            "si": float(s["si"]),
            "state": st,
            "stateLabel": meta["label"],
            "stateColor": meta["color"],
        })

    didi_dates = [t["date"] for t in trend if t["state"] == "DIDI"]
    bibi_dates = [t["date"] for t in trend if t["state"] == "BIBI"]
    parts = []
    if didi_dates:
        parts.append(f"滴滴滴 {len(didi_dates)} 次（最近 {didi_dates[-1][5:].replace('-', '/')}）")
    if bibi_dates:
        parts.append(f"哔哔哔 {len(bibi_dates)} 次（最近 {bibi_dates[-1][5:].replace('-', '/')}）")
    replay = f"近{len(trend)}个交易日信号复盘：{' · '.join(parts)}" if parts else f"近{len(trend)}个交易日无滴滴滴/哔哔哔信号"

    # 2) 六指数
    indices_list = []
    idx_map = snapshot.get("indices") or {}
    for item in cfg["indices"]:
        row = idx_map.get(item["key"])
        if row and row.get("close") is not None:
            indices_list.append({
                "name": item["name"],
                "close": round(float(row["close"]), 2),
                "pct": round(float(row.get("pct") or 0.0), 2),
            })
    idx_note = "；".join(snapshot.get("idx_notes") or []) or None

    # 3) ETF 篮子与数据驱动标题（H-2 + H-4）
    etf_basket = gates.sanitize_etf_flows(snapshot.get("etf_basket"))
    if etf_basket and not etf_basket.get("unsettled") and isinstance(etf_basket.get("grand_total_yi"), (int, float)):
        etf_head = "上交所/深交所官方披露口径 · 六大宽基聚合"
    elif etf_basket:
        etf_head = "份额待结算 · 申赎标「待结算」（绝不按 0 计）"
    else:
        etf_head = "ETF 篮子数据暂未取得"
    etf_note = (etf_basket or {}).get("note") or "缺宽基 ETF 数据，本栏留空。"

    # 4) 全球新闻
    gn_obj = snapshot.get("global_news") or {}
    gn_items = gn_obj.get("items") or []
    gn_head = (
        "影子评分 · 隔夜/盘前要闻"
        if any(isinstance(x.get("impact"), (int, float)) for x in gn_items)
        else "LITE 模式 · 仅列要闻（方向与影响力未评分）"
    )
    gn_note = gn_obj.get("note") or "⚠️ 缺新闻数据，本栏降级"

    st_style = STATE_STYLE.get(signal["state"], STATE_STYLE["NORMAL"])
    pill_c = f"参考权益上限 {decision['position_cap']}%" if mode == "compliant" else f"权益上限 {decision['position_cap']}%"

    readiness = gates.check_data_completeness(snapshot, signal)
    strat_ver = signal.get("strategy_version") or decision.get("strategy_version") or "v3.0-matrix"
    footer = (
        f"算法 {signal['algo']} / {strat_ver} · 数据基准日 {data_date} 收盘 · 出卡日 {card_date} · "
        f"计算时间 {signal.get('ts', '')} · 模式 {'对外合规' if mode == 'compliant' else '个人实盘纪律'}"
    )

    return {
        "mode": mode,
        "strategy_version": strat_ver,
        "date": card_date,
        "dateShort": card_date[5:].replace("-", "/"),
        "dataDate": data_date,
        "dataDateShort": data_date[5:].replace("-", "/"),
        "si": signal["si"],
        "state": signal["state"],
        "emotion_e": signal.get("emotion_e"),
        "emotion_band": signal.get("emotion_band"),
        "s1_log": signal.get("s1_log"),
        "regime": signal.get("regime") or decision.get("regime"),
        "allocation": decision.get("allocation"),
        "erp": snapshot.get("erp") or signal.get("erp") or decision.get("erp"),
        "overnight": snapshot.get("overnight") or decision.get("overnight"),
        "sector_radar": snapshot.get("sector_radar") or decision.get("sector_radar"),
        "horizon_advice": decision.get("horizon_advice"),
        "real_zha_rate_pct": signal.get("real_zha_rate_pct"),
        "promotion_rate_pct": signal.get("promotion_rate_pct"),
        "broker_flush": signal.get("broker_flush"),
        "atr_sh": signal.get("atr_sh") or decision.get("atr_sh"),
        "atr_cyb": signal.get("atr_cyb") or decision.get("atr_cyb"),
        "thr": signal.get("thr"),
        "thr_note": signal.get("thr_note"),
        "factors": signal.get("factors"),
        "factor_contrib": signal.get("factor_contrib"),
        "uplimit": signal.get("uplimit"),
        "dnlimit": signal.get("dnlimit"),
        "pillA": st_style["pillA"],
        "pillABg": st_style["pillABg"],
        "pillB": st_style["pillB"],
        "pillBg": st_style["pillBg"],
        "pillFg": st_style["pillFg"],
        "pillBd": st_style["pillBd"],
        "pillC": pill_c,
        "replay": replay,
        "readiness": readiness,
        "trend": trend,
        "indices": indices_list,
        "idx_note": idx_note,
        "etf_basket": etf_basket,
        "etf_head": etf_head,
        "etf_note": etf_note,
        "global_news": gn_items,
        "gn_head": gn_head,
        "gn_note": gn_note,
        "advice": decision,
        "why": decision["why"],
        "how": decision["how"],
        "warn": decision["warn"],
        "z": signal.get("z_factor"),
        "weekly_ma5": signal.get("weekly_ma5"),
        "style_spread": signal.get("style_spread"),
        "trend_note": "注：仅纳入 v2.0-open 完整非降级收盘样本；若当日为降级计算，走势图截至最近完整日。" if signal.get("degraded") else None,
        "footer": footer,
    }


def render_html(card_data: Dict[str, Any], out_html: Path, template_path: Optional[Path] = None) -> Path:
    tpl = template_path or (config.TEMPLATES_DIR / "sense_card.html")
    with open(tpl, "r", encoding="utf-8") as f:
        html = f.read()
    anchor = "/*__DATA__*/{}"
    if anchor not in html:
        raise ValueError(f"模板缺少数据锚点 {anchor}: {tpl}")
    injected = html.replace(anchor, "/*__DATA__*/" + json.dumps(card_data, ensure_ascii=False))
    out_html.parent.mkdir(parents=True, exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(injected)
    return out_html
