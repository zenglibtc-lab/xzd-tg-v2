"""三船量化选股生产引擎：
- mode='eod'     ：早 8 点收盘版（用最近完整收盘面板计算，次日开盘价执行，与回测口径 100% 一致）
- mode='intraday'：14:50 尾盘实时版（拉全A实时快照在内存中临时拼当日 bar，绝不污染本地收盘库）

输出结构化 JSON：大盘可回放温度 + 温区历史胜率 + 全行业实证轮动 + 三条船（短线/波段/中线）精选 3~5 只 + 10 只观察池 + 每只标的专属买卖/止损/移动止盈方案。
"""
from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from xzd.quant import data as qd
from xzd.quant import features as qf
from xzd.quant import ledger as qled
from xzd.quant import sector_model as qsm
from xzd.quant import temperature as qt
from xzd.quant.boats import BOATS


def load_calibration() -> Dict[str, Any]:
    p = qd.QDIR / "calibration.json"
    if not p.exists():
        raise FileNotFoundError(f"未找到实证校准文件 {p}，请先运行 scripts/xzd/quant/research.py")
    return json.loads(p.read_text(encoding="utf-8"))


def sync_eod_panel(panel: Dict[str, pd.DataFrame], target_date: Optional[str] = None) -> tuple[Dict[str, pd.DataFrame], str]:
    """若本地面板落后于最近收盘日，则通过腾讯全A行情增量补齐当日收盘 bar 并落盘。"""
    last_local = str(panel["close"].index[-1])
    snap = qd.fetch_market_snapshot()
    snap = snap[snap["code"].map(qd.board_of) != "bj"].reset_index(drop=True)
    # 探测最新交易日（看贵州茅台 + 平安银行实时时间戳）
    probe = qd.fetch_realtime_ohlc(["sh600519", "sz000001"])
    live_dates = [str(x)[:8] for x in probe["time"].tolist() if len(str(x)) >= 8]
    if not live_dates:
        return panel, last_local
    d_raw = max(live_dates)
    live_date = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
    live_hhmm = max(str(x)[8:12] for x in probe["time"].tolist() if len(str(x)) >= 12)
    now_date = dt.date.today().isoformat()
    # 只有在盘后（>=15:00）或 live_date < 今天 时，才视为完整收盘日落盘
    is_closed = (live_date < now_date) or (live_hhmm >= "1500")
    if is_closed and live_date > last_local and (target_date is None or live_date <= target_date):
        print(f"  [sync] updating EOD panel {last_local} -> {live_date} ...", flush=True)
        ohlc = qd.fetch_realtime_ohlc(snap["code"].tolist())
        panel, stats = qd.update_panel_with_day(panel, live_date, ohlc)
        qd.save_panel(panel)
        meta = qd.load_meta()
        meta["last_date"] = str(panel["close"].index[-1])
        meta["names"] = {**(meta.get("names") or {}), **dict(zip(snap["code"], snap["name"]))}
        qd.save_meta(meta)
        print(f"  [sync] done: {stats}", flush=True)
        return panel, live_date
    return panel, (target_date if (target_date and target_date in panel["close"].index) else last_local)


def _append_intraday_ephemeral(panel: Dict[str, pd.DataFrame]) -> tuple[Dict[str, pd.DataFrame], str, str, Dict[str, str]]:
    """14:50 盘中实时快照：只在内存中追加当日临时 bar，绝不落盘覆盖收盘面板。"""
    snap = qd.fetch_market_snapshot()
    snap = snap[snap["code"].map(qd.board_of) != "bj"].reset_index(drop=True)
    ohlc = qd.fetch_realtime_ohlc(snap["code"].tolist())
    live_times = [str(x) for x in ohlc["time"].tolist() if len(str(x)) >= 12]
    ts = max(live_times) if live_times else time.strftime("%Y%m%d%H%M%S")
    day = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    hhmm = f"{ts[8:10]}:{ts[10:12]}"
    # 浅拷贝字典后仅在内存中追加
    mem_panel = {f: df.copy() for f, df in panel.items()}
    mem_panel, _ = qd.update_panel_with_day(mem_panel, day, ohlc, refetch_limit=0)
    names_live = dict(zip(snap["code"], snap["name"]))
    return mem_panel, day, hhmm, names_live


def _fmt_exit_plan(close_px: float, ma10: float, ma20: float, exit_cfg: Dict[str, Any], lim_pct: float) -> Dict[str, Any]:
    p = exit_cfg.get("params") or {}
    sl = float(p.get("sl", -0.07))
    ta = float(p.get("ta", 0.08))
    td = float(p.get("td", 0.05))
    tp = p.get("tp")
    mh = int(p.get("max_hold", 10))
    ma_ref = p.get("ma")
    sl_px = round(close_px * (1.0 + sl), 2) if sl > -0.5 else None
    tp_px = round(close_px * (1.0 + tp), 2) if tp else None
    buy_cap = round(close_px * (1.0 + min(0.03, (lim_pct - 2.0) / 100.0)), 2)
    parts = [f"最长持 {mh} 日"]
    if sl_px:
        parts.append(f"止损 {sl*100:.0f}%({sl_px})")
    if tp_px:
        parts.append(f"止盈 +{tp*100:.0f}%({tp_px})")
    elif ta < 1.0:
        parts.append(f"浮盈+{ta*100:.0f}%后回撤{td*100:.0f}%移动止盈")
    if ma_ref == "ma10" and np.isfinite(ma10):
        parts.append(f"跌破MA10({ma10:.2f})退出")
    elif ma_ref == "ma20" and np.isfinite(ma20):
        parts.append(f"跌破MA20({ma20:.2f})退出")
    return {
        "buy_zone": f"≤{buy_cap:.2f}（不追高开>3%）",
        "stop_loss_px": sl_px,
        "stop_loss_pct": round(sl * 100.0, 1) if sl > -0.5 else None,
        "max_hold_days": mh,
        "rule_label": exit_cfg.get("rule") or "动态止盈止损",
        "plan_text": " · ".join(parts),
    }


def run_picker(
    mode: str = "eod",
    target_date: Optional[str] = None,
    sync_eod: bool = True,
    max_featured: int = 5,
    max_watch: int = 10,
) -> Dict[str, Any]:
    cal = load_calibration()
    meta = qd.load_meta()
    names = dict(meta.get("names") or {})
    ind_map = dict(meta.get("industries") or {})
    fund = pd.read_parquet(qd.QDIR / "fundamentals.parquet")
    panel = qd.load_panel()

    capture_hhmm = "15:00"
    if mode == "intraday":
        panel, run_date, capture_hhmm, live_names = _append_intraday_ephemeral(panel)
        names.update(live_names)
    else:
        if sync_eod:
            panel, run_date = sync_eod_panel(panel, target_date=target_date)
        else:
            run_date = target_date if (target_date and target_date in panel["close"].index) else str(panel["close"].index[-1])
        if run_date < str(panel["close"].index[-1]):
            panel = {f: df.loc[:run_date] for f, df in panel.items()}

    # 1) 重算大盘温度（只保留最后 360 个交易日以加快实时运行，足以覆盖 250 日分位窗口）
    tail_panel = {f: df.tail(380) for f, df in panel.items()}
    comp = qt.compute_components(tail_panel)
    temp_df = qt.compute_temperature(comp)
    t_row = temp_df.loc[run_date]
    cur_temp = round(float(t_row["temperature"]), 1)
    cur_zone = str(t_row["zone"])
    cur_trend = str(t_row["trend"])

    # 2) 计算个股与行业特征
    F = qf.compute_features(tail_panel)
    U = qf.universe_mask(tail_panel, F, names, min_amt=1e8, min_age=120)
    pit = qf.pit_fundamentals(fund, tail_panel["close"].index, tail_panel["close"].columns)
    F.update(pit)
    F["_close"] = tail_panel["close"]
    F["_open"] = tail_panel["open"]
    F["_amount"] = tail_panel["amount"]

    ind_panels = qf.industry_panels(F, tail_panel, ind_map, min_members=8)
    sec_weights = (cal.get("sector_model") or {}).get("weights") or {}
    sec_scores = qsm.compute_sector_score_panel(ind_panels, sec_weights)
    IR = qf.stock_industry_rank(sec_scores, tail_panel["close"].columns, ind_map)
    sec_snap = qsm.snapshot_sectors_on_date(ind_panels, sec_scores, run_date)

    # 3) 按三条船分别运行所有通过实证的信号层（若某条船全部未通过，降级展示“观察态”并明确标红警告）
    cal_boats = cal.get("boats") or {}
    zone_mat = cal.get("zone_matrix") or {}

    boat_results: Dict[str, Dict[str, Any]] = {
        "short": {"boat": "短线船", "horizon": "1–5日", "active": False, "signals": [], "picks": []},
        "swing": {"boat": "波段船", "horizon": "3–20日", "active": False, "signals": [], "picks": []},
        "mid":   {"boat": "中线船", "horizon": "1–3月",  "active": False, "signals": [], "picks": []},
    }
    all_featured_pool: List[Dict[str, Any]] = []
    all_watch_pool: List[Dict[str, Any]] = []

    for sig_id, meta_b in BOATS.items():
        fam = meta_b["family"]
        cb = cal_boats.get(sig_id) or {}
        survived = bool(cb.get("survived"))
        good_zones = cb.get("good_zones") or []
        zone_ok = cur_zone in good_zones
        best_h = str(cb.get("best_horizon") or (3 if fam == "short" else (10 if fam == "swing" else 40)))
        z_stat = ((zone_mat.get(sig_id) or {}).get(cur_zone) or {}).get(best_h) or {"n": 0, "win": 0.0, "mean": 0.0, "plr": 0.0}
        oos_stat = (cb.get("best_exit") or {}).get("oos") or {"n": 0, "win": 0.0, "mean": 0.0, "plr": 0.0}

        cond, score = meta_b["fn"](F, U, IR)
        if run_date not in cond.index:
            continue
        row_c = cond.loc[run_date]
        row_s = score.loc[run_date].where(row_c).dropna().sort_values(ascending=False)

        sig_summary = {
            "id": sig_id,
            "name": meta_b["name"],
            "survived": survived,
            "zone_ok": zone_ok,
            "good_zones": good_zones,
            "candidates_today": int(len(row_s)),
            "best_horizon": int(best_h),
            "zone_stat": z_stat,
            "oos_stat": oos_stat,
            "exit_rule": (cb.get("best_exit") or {}).get("rule") or "",
        }
        boat_results[fam]["signals"].append(sig_summary)
        if survived and zone_ok:
            boat_results[fam]["active"] = True

        # 即使温区不匹配，也抓取前 8 只放进观察池（但精选池严格只收 survived & zone_ok 的有效信号！）
        for code, sc in row_s.head(10).items():
            px = float(tail_panel["close"].loc[run_date, code])
            pct1 = float(F["pct"].loc[run_date, code])
            ret20 = float(F["ret20"].loc[run_date, code]) if np.isfinite(F["ret20"].loc[run_date, code]) else 0.0
            amt_yi = float(tail_panel["amount"].loc[run_date, code]) / 1e8
            vr5 = float(F["vr5"].loc[run_date, code]) if np.isfinite(F["vr5"].loc[run_date, code]) else 1.0
            ma10 = float(F["ma10"].loc[run_date, code]) if np.isfinite(F["ma10"].loc[run_date, code]) else px
            ma20 = float(F["ma20"].loc[run_date, code]) if np.isfinite(F["ma20"].loc[run_date, code]) else px
            ind_nm = ind_map.get(code, "未分类")
            ind_sc = float(sec_scores.loc[run_date, ind_nm]) if ind_nm in sec_scores.columns else 50.0
            stk_name = names.get(code, code)
            lim = qd.limit_pct(code, stk_name)
            near_lim = pct1 >= (lim - 1.5)
            is_unprof_u = ("-U" in stk_name.upper()) or stk_name.upper().endswith("U")
            roe = float(F["roe_ann"].loc[run_date, code]) if ("roe_ann" in F and np.isfinite(F["roe_ann"].loc[run_date, code])) else None
            yoy_np = float(F["yoy_np"].loc[run_date, code]) if ("yoy_np" in F and np.isfinite(F["yoy_np"].loc[run_date, code])) else None

            exit_plan = _fmt_exit_plan(px, ma10, ma20, cb.get("best_exit") or {}, lim)
            # 综合优先级：历史同温区期望 + 样本外均益 + 行业得分 + 个股信号分
            prio = float(z_stat.get("mean", 0.0)) * 8.0 + float(oos_stat.get("mean", 0.0)) * 5.0 + ind_sc * 0.25 + float(sc) * 20.0
            item = {
                "code": code[-6:],
                "tq_code": code,
                "name": stk_name,
                "board": qd.board_of(code),
                "industry": ind_nm,
                "industry_score": round(ind_sc, 1),
                "boat": meta_b["boat"],
                "family": fam,
                "signal_id": sig_id,
                "signal_name": meta_b["name"],
                "price": round(px, 2),
                "pct1": round(pct1, 2),
                "ret20": round(ret20, 1),
                "amount_yi": round(amt_yi, 2),
                "vr5": round(vr5, 2),
                "roe_ann": round(roe, 1) if roe is not None else None,
                "yoy_np": round(yoy_np, 1) if yoy_np is not None else None,
                "score": round(float(sc) * 100.0, 1),
                "priority": round(prio, 2),
                "near_limit": bool(near_lim),
                "survived": survived,
                "zone_ok": zone_ok,
                "zone_win": z_stat.get("win", 0.0),
                "zone_mean": z_stat.get("mean", 0.0),
                "zone_plr": z_stat.get("plr", 0.0),
                "zone_n": z_stat.get("n", 0),
                "oos_win": oos_stat.get("win", 0.0),
                "oos_mean": oos_stat.get("mean", 0.0),
                "exit_plan": exit_plan,
            }
            if fam == "mid" and is_unprof_u:
                continue  # 严禁未盈利科创板 -U 股混入中线质量成长
            if survived and zone_ok and not near_lim:
                boat_results[fam]["picks"].append(item)
                all_featured_pool.append(item)
            elif survived:
                all_watch_pool.append(item)

    # 4) 20 交易日滚动模拟账本与账户级回撤熔断（CIO v4.1 Q3/Q4）
    ledger_info = qled.compute_rolling_ledger(
        tail_panel, F, U, IR, temp_df, cal_boats, run_date=run_date, window_days=20, max_per_day=3
    )
    cb_level = int(ledger_info.get("circuit_breaker_level", 0))
    cb_mult = float(ledger_info.get("cap_multiplier", 1.0))

    # 单只仓位与总权益上限（结合温区 + 账户级熔断缩放）
    zone_cap_map = {"冰点": 45, "低温": 65, "常温": 60, "偏热": 50, "过热": 25}
    raw_zone_cap = zone_cap_map.get(cur_zone, 50)
    zone_cap = int(round(raw_zone_cap * cb_mult))

    # 去重 + 单行业最多入选 1 只（防同行业黑天鹅扎堆）+ 二级熔断强制停航
    seen: set[str] = set()
    used_industries: set[str] = set()
    featured: List[Dict[str, Any]] = []
    if cb_level >= 2:
        for fam in ("short", "swing", "mid"):
            boat_results[fam]["active"] = False
    else:
        # 每条活跃船先保底选第 1 名，再按综合优先级补足至 max_featured（硬约束：同行业最多 1 只）
        for fam in ("short", "swing", "mid"):
            boat_results[fam]["picks"].sort(key=lambda x: -x["priority"])
            for it in boat_results[fam]["picks"]:
                if it["code"] not in seen and it["industry"] not in used_industries:
                    featured.append(it)
                    seen.add(it["code"])
                    used_industries.add(it["industry"])
                    break
        all_featured_pool.sort(key=lambda x: -x["priority"])
        for it in all_featured_pool:
            if len(featured) >= max_featured:
                break
            if it["code"] not in seen and it["industry"] not in used_industries:
                featured.append(it)
                seen.add(it["code"])
                used_industries.add(it["industry"])

    per_stock_pct = min(15, max(5, int(zone_cap / max(3, len(featured) or 3)))) if zone_cap > 0 else 0
    for it in featured:
        # CIO Q1: W3 超跌反弹宽止损 -15%，单票硬上限压至 8%（单票最大账户冲击 <= 1.2%）
        base_cap = min(8, per_stock_pct) if it["signal_id"] == "W3" else per_stock_pct
        it["stock_cap_pct"] = max(0, int(round(base_cap * (0.5 if cb_level == 1 else 1.0))))

    # 剩余高质量候选进入 10 只观察池
    watch: List[Dict[str, Any]] = []
    rem = [x for x in (all_featured_pool + all_watch_pool) if x["code"] not in seen]
    rem.sort(key=lambda x: (0 if x["zone_ok"] else 1, -x["priority"]))
    for it in rem:
        if len(watch) >= max_watch:
            break
        if it["code"] not in seen:
            watch.append(it)
            seen.add(it["code"])

    # 最近 22 日温度走势（用于卡片趋势图）
    t_hist = []
    for d, r in temp_df.tail(22).iterrows():
        t_hist.append({
            "date": str(d),
            "temp": round(float(r["temperature"]), 1),
            "zone": str(r["zone"]),
            "ew_ret": round(float(r["ew_ret"]), 2),
            "up_ratio": round(float(r["up_ratio"]), 1),
        })

    # 温区×信号简明矩阵（只展示通过实证的信号层，便于卡片直观对照）
    matrix_rows = []
    for sid, cb in cal_boats.items():
        if not cb.get("survived"):
            continue
        bh = str(cb["best_horizon"])
        cells = {}
        for z in qt.ZONE_ORDER:
            cells[z] = ((zone_mat.get(sid) or {}).get(z) or {}).get(bh) or {"n": 0, "win": 0.0, "mean": 0.0, "plr": 0.0}
        matrix_rows.append({
            "id": sid,
            "boat": cb["boat"],
            "name": cb["name"],
            "horizon": int(bh),
            "oos_win": (cb.get("best_exit") or {}).get("oos", {}).get("win", 0.0),
            "oos_mean": (cb.get("best_exit") or {}).get("oos", {}).get("mean", 0.0),
            "exit_rule": (cb.get("best_exit") or {}).get("rule", ""),
            "good_zones": cb.get("good_zones") or [],
            "cells": cells,
        })

    result = {
        "mode": mode,
        "mode_label": "14:50 尾盘实时版（当日收盘前参考，与收盘回测口径存在盘中滑点）" if mode == "intraday" else "早 8 点收盘确认版（次日开盘价执行，与回测口径 100% 一致）",
        "date": run_date,
        "captured_at": f"{run_date} {capture_hhmm}",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "market": {
            "temperature": cur_temp,
            "temp_ma5": round(float(t_row["temp_ma5"]), 1),
            "zone": cur_zone,
            "trend": cur_trend,
            "ew_ma60_bias": round(float(t_row["ew_ma60_bias"]), 2),
            "up_ratio": round(float(t_row["up_ratio"]), 1),
            "above_ma20": round(float(t_row["above_ma20"]), 1),
            "above_ma60": round(float(t_row["above_ma60"]), 1),
            "n_uplimit": int(t_row["n_uplimit"]),
            "n_dnlimit": int(t_row["n_dnlimit"]),
            "amount_yi": round(float(t_row["amount_yi"]), 0),
            "vol_ratio": round(float(t_row["vol_ratio"]), 2),
            "components": {k: round(float(t_row[f"p_{k}"]), 1) for k in qt.WEIGHTS},
            "zone_history": (cal.get("temperature_stats") or {}).get(cur_zone) or {},
            "zone_cap": zone_cap,
            "per_stock_pct": per_stock_pct,
            "trend_22d": t_hist,
        },
        "sectors": sec_snap,
        "sector_model_meta": {
            "weights": sec_weights,
            "n_industries": (cal.get("sector_model") or {}).get("n_industries", 0),
            "oos_20d": ((cal.get("sector_model") or {}).get("composite_eval") or {}).get("20d_oos") or {},
        },
        "boats": boat_results,
        "featured": featured,
        "watchlist": watch,
        "ledger": ledger_info,
        "matrix_rows": matrix_rows,
        "dropped_signals": [
            {"id": sid, "boat": cb["boat"], "name": cb["name"], "oos_mean": (cb.get("best_exit") or {}).get("oos", {}).get("mean", 0.0)}
            for sid, cb in cal_boats.items() if not cb.get("survived")
        ],
        "calibration_range": cal.get("data_range"),
        "oos_split": cal.get("oos_split"),
    }

    out_dir = qd.ROOT / "outputs" / "quant"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "1450" if mode == "intraday" else "eod"
    (out_dir / f"picks_{run_date}_{tag}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result
