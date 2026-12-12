"""3 年期实证回测：Z 因子、周线 MA5（连续2完整周）、SI 四态前向收益检验。"""
from __future__ import annotations

import statistics
from typing import Any, Dict, List, Optional

from xzd import config, store
from xzd.adapters import public_http
from xzd.engine import indicators as ind


def _forward_stats(returns: List[float]) -> Dict[str, Any]:
    if not returns:
        return {"n": 0, "win_rate": None, "mean": None, "median": None, "min": None, "max": None}
    wins = sum(1 for r in returns if r > 0)
    return {
        "n": len(returns),
        "win_rate": round(wins / len(returns) * 100.0, 1),
        "mean": round(sum(returns) / len(returns), 2),
        "median": round(statistics.median(returns), 2),
        "min": round(min(returns), 2),
        "max": round(max(returns), 2),
    }


def backtest_z_factor(sh_bars: List[Dict[str, Any]], qz_bars: List[Dict[str, Any]],
                      horizons: Tuple[int, ...] = (1, 5, 10, 20)) -> Dict[str, Any]:
    sh_idx = {b["date"]: i for i, b in enumerate(sh_bars)}
    events: List[Dict[str, Any]] = []
    for i in range(1, len(qz_bars)):
        prev_c = qz_bars[i - 1]["close"]
        cur_c = qz_bars[i]["close"]
        if prev_c <= 0:
            continue
        pct = (cur_c / prev_c - 1.0) * 100.0
        d = qz_bars[i]["date"]
        if pct <= -9.5 and d in sh_idx:
            si = sh_idx[d]
            base_sh = sh_bars[si]["close"]
            fwd: Dict[str, Optional[float]] = {}
            for h in horizons:
                if si + h < len(sh_bars):
                    fwd[f"T+{h}"] = round((sh_bars[si + h]["close"] / base_sh - 1.0) * 100.0, 2)
                else:
                    fwd[f"T+{h}"] = None
            # 最大回撤（未来20日内相对跌停日收盘最低点）
            win_end = min(len(sh_bars), si + 21)
            mdd = min((b["low"] / base_sh - 1.0) * 100.0 for b in sh_bars[si + 1:win_end]) if si + 1 < win_end else None
            events.append({
                "date": d,
                "qz_pct": round(pct, 2),
                "sh_close": base_sh,
                "forward": fwd,
                "max_dd_20d": round(mdd, 2) if mdd is not None else None,
            })

    summary = {
        f"T+{h}": _forward_stats([e["forward"][f"T+{h}"] for e in events if e["forward"].get(f"T+{h}") is not None])
        for h in horizons
    }
    return {"events_count": len(events), "events": events, "summary": summary}


def backtest_weekly_ma5(sh_bars: List[Dict[str, Any]],
                        horizons_w: Tuple[int, ...] = (4, 8, 12)) -> Dict[str, Any]:
    """补充 G-2：验证连续 2 完整周站上 MA5 且斜率向上 vs 全样本基线。"""
    import datetime
    weeks: Dict[Any, List[Dict[str, Any]]] = {}
    for b in sh_bars:
        dt = datetime.datetime.strptime(b["date"], "%Y-%m-%d").date()
        weeks.setdefault(dt.isocalendar()[:2], []).append(b)
    wk_keys = sorted(weeks.keys())
    wk_rows = [{"date": weeks[k][-1]["date"], "close": weeks[k][-1]["close"]} for k in wk_keys]
    if len(wk_rows) < 10:
        return {"signals_count": 0, "summary": {}, "baseline": {}}

    wma5 = [None] * len(wk_rows)
    for i in range(4, len(wk_rows)):
        wma5[i] = sum(wk_rows[j]["close"] for j in range(i - 4, i + 1)) / 5.0

    sig_fwd = {h: [] for h in horizons_w}
    base_fwd = {h: [] for h in horizons_w}
    signals = []
    for i in range(6, len(wk_rows)):
        for h in horizons_w:
            if i + h < len(wk_rows):
                ret = (wk_rows[i + h]["close"] / wk_rows[i]["close"] - 1.0) * 100.0
                base_fwd[h].append(ret)
        above_now = wk_rows[i]["close"] > wma5[i]
        above_prev = wk_rows[i - 1]["close"] > wma5[i - 1]
        slope_up = wma5[i] > wma5[i - 1]
        # 首次触发（前一周未满足连续2周+斜率向上）
        prev_cond = (wk_rows[i - 1]["close"] > wma5[i - 1] and wk_rows[i - 2]["close"] > wma5[i - 2] and wma5[i - 1] > wma5[i - 2])
        if above_now and above_prev and slope_up and not prev_cond:
            rec = {"date": wk_rows[i]["date"], "close": wk_rows[i]["close"], "wma5": round(wma5[i], 2)}
            for h in horizons_w:
                if i + h < len(wk_rows):
                    ret = round((wk_rows[i + h]["close"] / wk_rows[i]["close"] - 1.0) * 100.0, 2)
                    sig_fwd[h].append(ret)
                    rec[f"W+{h}"] = ret
            signals.append(rec)

    return {
        "total_weeks": len(wk_rows),
        "signals_count": len(signals),
        "signals": signals,
        "summary": {f"W+{h}": _forward_stats(sig_fwd[h]) for h in horizons_w},
        "baseline": {f"W+{h}": _forward_stats(base_fwd[h]) for h in horizons_w},
    }


def backtest_si_states(signals: List[Dict[str, Any]], sh_bars: List[Dict[str, Any]],
                       horizons: Tuple[int, ...] = (1, 5, 10, 20)) -> Dict[str, Any]:
    sh_idx = {b["date"]: i for i, b in enumerate(sh_bars)}
    by_state: Dict[str, Dict[int, List[float]]] = {
        st: {h: [] for h in horizons} for st in ("DIDI", "NORMAL", "HOT", "BIBI")
    }
    counts: Dict[str, int] = {st: 0 for st in ("DIDI", "NORMAL", "HOT", "BIBI")}
    for s in signals:
        if s.get("degraded"):
            continue
        st = s.get("state")
        d = s.get("date")
        if st not in by_state or d not in sh_idx:
            continue
        counts[st] += 1
        si = sh_idx[d]
        base = sh_bars[si]["close"]
        for h in horizons:
            if si + h < len(sh_bars):
                by_state[st][h].append((sh_bars[si + h]["close"] / base - 1.0) * 100.0)
    return {
        st: {
            "count": counts[st],
            **{f"T+{h}": _forward_stats(by_state[st][h]) for h in horizons},
        }
        for st in ("DIDI", "NORMAL", "HOT", "BIBI")
    }


def run_backtest(years: int = 3, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or config.load_config()
    lmt = max(250, years * 255)
    sess = public_http._session()
    kcache = store.load_cache("kline_cache.json")

    sh_bars = public_http.fetch_kline_series("1.000001", lmt=lmt, fqt=1, sess=sess)
    qz_bars = public_http.fetch_kline_series("1.601995", lmt=lmt, fqt=1, sess=sess)
    if sh_bars:
        kcache["sh000001"] = sh_bars
    if qz_bars:
        kcache["sh601995"] = qz_bars
    store.save_cache("kline_cache.json", kcache)

    z_res = backtest_z_factor(sh_bars, qz_bars)
    w_res = backtest_weekly_ma5(sh_bars)
    si_res = backtest_si_states(store.load_signals(), sh_bars)

    report = {
        "years": years,
        "sh_range": f"{sh_bars[0]['date']} ~ {sh_bars[-1]['date']} ({len(sh_bars)} 交易日)" if sh_bars else "",
        "qz_range": f"{qz_bars[0]['date']} ~ {qz_bars[-1]['date']} ({len(qz_bars)} 交易日)" if qz_bars else "",
        "z_factor": z_res,
        "weekly_ma5": w_res,
        "si_states": si_res,
    }
    json_path = config.backtest_dir() / f"backtest_{years}y.json"
    md_path = config.backtest_dir() / f"backtest_{years}y.md"
    store.write_json_atomic(json_path, report)

    lines = [
        f"# 小纵队投顾 {years} 年期实证回测报告",
        "",
        f"- 上证指数样本：{report['sh_range']}",
        f"- 中金公司样本：{report['qz_range']}",
        "",
        "## 1. Z 因子回测（中金公司收盘 ≤ -9.5% → 后续上证前向收益）",
        f"- 触发次数：**{z_res['events_count']} 次**",
        "",
        "| 窗口 | 样本数 | 上证胜率 | 平均收益 | 中位数 | 最小 / 最大 |",
        "|---|---|---|---|---|---|",
    ]
    for k, st in z_res["summary"].items():
        wr = f"{st['win_rate']}%" if st["win_rate"] is not None else "—"
        mn = f"{st['mean']:+.2f}%" if st["mean"] is not None else "—"
        md = f"{st['median']:+.2f}%" if st["median"] is not None else "—"
        rg = f"{st['min']:+.2f}% / {st['max']:+.2f}%" if st["min"] is not None else "—"
        lines.append(f"| {k} | {st['n']} | {wr} | {mn} | {md} | {rg} |")

    if z_res["events"]:
        lines += ["", "事件明细：", "| 日期 | 中金跌幅 | T+5 上证 | T+10 上证 | T+20 上证 | 20日内最大回撤 |", "|---|---|---|---|---|---|"]
        for ev in z_res["events"]:
            f5 = f"{ev['forward']['T+5']:+.2f}%" if ev["forward"].get("T+5") is not None else "—"
            f10 = f"{ev['forward']['T+10']:+.2f}%" if ev["forward"].get("T+10") is not None else "—"
            f20 = f"{ev['forward']['T+20']:+.2f}%" if ev["forward"].get("T+20") is not None else "—"
            mdd = f"{ev['max_dd_20d']:+.2f}%" if ev.get("max_dd_20d") is not None else "—"
            lines.append(f"| {ev['date']} | {ev['qz_pct']:+.2f}% | {f5} | {f10} | {f20} | {mdd} |")

    lines += [
        "",
        "## 2. 周线 MA5 影子指标回测（连续 2 完整周站上且均线上行）",
        f"- 完整周总数：{w_res.get('total_weeks', 0)} 周 · 触发信号次数：**{w_res['signals_count']} 次**",
        "",
        "| 窗口 | 信号样本 | 信号胜率 | 信号均值 | 全样本基线胜率 | 基线均值 |",
        "|---|---|---|---|---|---|",
    ]
    for k, st in w_res.get("summary", {}).items():
        bs = w_res["baseline"].get(k, {})
        lines.append(
            f"| {k} | {st['n']} | {st['win_rate']}% | {st['mean']:+.2f}% | {bs.get('win_rate')}% | {bs.get('mean', 0):+.2f}% |"
        )

    lines += [
        "",
        "## 3. SI 四态信号前向收益统计（当前本地已积累 `v2.0-open` 样本）",
        "",
        "| 状态 | 次数 | T+1 胜率/均值 | T+5 胜率/均值 | T+10 胜率/均值 |",
        "|---|---|---|---|---|",
    ]
    for st_name in ("DIDI", "NORMAL", "HOT", "BIBI"):
        row = si_res[st_name]
        def _fmt(tkey: str) -> str:
            d = row[tkey]
            return f"{d['win_rate']}% / {d['mean']:+.2f}% (n={d['n']})" if d["n"] else "—"
        lines.append(f"| {st_name} | {row['count']} | {_fmt('T+1')} | {_fmt('T+5')} | {_fmt('T+10')} |")

    md_path.parent.mkdir(parents=True, exist_ok=True)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    return {"json_path": str(json_path), "md_path": str(md_path), "report": report}
