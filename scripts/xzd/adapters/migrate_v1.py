"""一代 xzd-tg 只读迁移器：导入历史缓存 + 以 v2.0-open 全序列重算对齐。"""
from __future__ import annotations

import glob
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from xzd import config, gates, store
from xzd.adapters import public_http
from xzd.engine import sentiment as si_engine
from xzd.schema import empty_snapshot, normalize_kline_bars, to_float, to_int


def _collect_v1_breadth_and_limits(src_root: Path) -> Dict[str, Dict[str, Any]]:
    """从 xzd-tg/scripts/data/uplimit_hist.json 与 updown_*.json 汇总纯同源广度+涨跌停。"""
    merged: Dict[str, Dict[str, Any]] = {}

    # 1) uplimit_hist.json（2026-09-15 ~ 2026-10-27）
    uh = store.read_json(src_root / "scripts" / "data" / "uplimit_hist.json", {})
    for d, row in uh.items():
        if row.get("ratio_up") is None:
            continue
        up_cnt = to_int(row.get("up_cnt"))
        dn_cnt = to_int(row.get("down_cnt"))
        tot = to_int(row.get("total"))
        ratio_ud = round(up_cnt / dn_cnt, 2) if (up_cnt is not None and dn_cnt) else None
        merged[d] = {
            "date": d,
            "up_count": up_cnt,
            "down_count": dn_cnt,
            "total_count": tot,
            "up_ratio": to_float(row.get("ratio_up")),
            "ratio_updown": ratio_ud,
            "uplimit": to_int(row.get("uplimit"), 0),
            "dnlimit": to_int(row.get("dnlimit"), 0),
            "uplimit_source": "updown_uplimit",
            "dnlimit_source": "updown_dnlimit",
            "source": "xzd_v1_uplimit_hist",
        }

    # 2) updown_*.json（data/raw 与 scripts/data/raw，优先级更高且含 20 日新高/新低）
    for pat in (
        str(src_root / "scripts" / "data" / "raw" / "updown_*.json"),
        str(src_root / "data" / "raw" / "updown_*.json"),
    ):
        for p in sorted(glob.glob(pat)):
            obj = store.read_json(Path(p))
            data = (obj or {}).get("data") or {}
            d = str(data.get("date") or "")[:10]
            row = data.get("row") or {}
            if not d or row.get("RATIO_UP") is None:
                continue
            merged[d] = {
                "date": d,
                "up_count": to_int(row.get("CNT_RED")),
                "down_count": to_int(row.get("CNT_GREEN")),
                "flat_count": to_int(row.get("CNT_ZERO")),
                "total_count": to_int(row.get("CNT_TOTAL")),
                "up_ratio": to_float(row.get("RATIO_UP")),
                "ratio_updown": to_float(row.get("RATIO_UPDOWN")),
                "new_high20": to_int(row.get("CNT_HIGH20")),
                "new_low20": to_int(row.get("CNT_LOW20")),
                "uplimit": to_int(row.get("CNT_REACH_UPLIMIT"), 0),
                "dnlimit": to_int(row.get("CNT_REACH_DNLIMIT"), 0),
                "uplimit_source": "updown_uplimit",
                "dnlimit_source": "updown_dnlimit",
                "source": "westock_updown",
            }
    return merged


def _collect_v1_quotes(src_root: Path) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for p in sorted(glob.glob(str(src_root / "data" / "raw" / "quote_*.json"))):
        obj = store.read_json(Path(p))
        d = str((obj or {}).get("date") or "")[:10]
        if d and isinstance((obj or {}).get("quotes"), dict):
            out[d] = obj["quotes"]
    return out


def migrate_from_v1(src_root: Path, enrich_online: bool = True,
                    cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """只读读取 src_root（绝不修改任何源文件），构建 v2.0-open 历史基线。"""
    cfg = cfg or config.load_config()
    if not src_root.exists():
        raise FileNotFoundError(f"源目录不存在: {src_root}")

    # 1) 归档原 v1.8-P0 signals.json（只读存档）
    legacy_sigs_obj = store.read_json(src_root / "data" / "signals.json", {"signals": []})
    store.write_json_atomic(config.history_dir() / "signals_v18_legacy.json", legacy_sigs_obj)
    v18_by_date = {
        s.get("date"): s for s in (legacy_sigs_obj.get("signals") or []) if s.get("date")
    }

    # 2) 导入历史两融余额 & 买入额缓存（优先保留或合并）
    margin_cache = store.load_cache("margin_cache.json")
    v1_margin = store.read_json(src_root / "scripts" / "data" / "margin_cache.json", {})
    v1_levbuy = store.read_json(src_root / "scripts" / "data" / "levbuy_cache.json", {})
    for d, row in v1_margin.items():
        if isinstance(row, dict) and row.get("sh") is not None and row.get("sz") is not None:
            margin_cache.setdefault(d, {})
            margin_cache[d].setdefault("date", d)
            margin_cache[d].setdefault("balance_tn", round(float(row["sh"]) + float(row["sz"]), 6))
            margin_cache[d].setdefault("source", "xzd_v1_margin_cache")
    for d, buy_yi in v1_levbuy.items():
        val = to_float(buy_yi)
        if val is not None:
            margin_cache.setdefault(d, {"date": d})
            margin_cache[d].setdefault("buy_yi", round(val, 4))

    # 3) 导入历史 K 线并可选联网拉取 800 日全量客观 K 线 & 2 年两融
    kline_cache = store.load_cache("kline_cache.json")
    for sym, fname in (
        ("sh000001", "kline_2026-11-09.json"),
        ("sz399001", "kline_sz_2026-11-09.json"),
        ("sh601995", "qz_601995_2026-11-09.json"),
    ):
        obj = store.read_json(src_root / "data" / "raw" / fname)
        nodes = ((obj or {}).get("data") or {}).get("nodes") or []
        if nodes:
            kline_cache[sym] = normalize_kline_bars(nodes)

    sess = public_http._session() if enrich_online else None
    if enrich_online:
        for item in list(cfg["indices"]) + [
            {"key": v["code"], "secid": v["secid"]} for v in (cfg.get("shadow_symbols") or {}).values()
        ]:
            try:
                bars = public_http.fetch_kline_series(item["secid"], lmt=800, fqt=1, sess=sess)
                if bars:
                    kline_cache[item["key"]] = normalize_kline_bars((kline_cache.get(item["key"]) or []) + bars)
            except Exception:
                pass
        try:
            fresh_m = public_http.fetch_margin_history(pages=2, page_size=500, sess=sess)
            for d, mrow in fresh_m.items():
                margin_cache[d] = mrow
        except Exception:
            pass

    # 4) 导入 ETF 22日历史篮子流水（来自 etf_basket_2026-11-04.json）
    etf_hist_raw = store.read_json(src_root / "scripts" / "data" / "etf_basket_2026-11-04.json")
    if etf_hist_raw:
        store.write_json_atomic(config.history_dir() / "etf_basket_v1_archive.json", etf_hist_raw)

    # 5) 整理有真实广度的历史交易日（2026-09-15 ~ 2026-11-09）
    breadth_limits = _collect_v1_breadth_and_limits(src_root)
    quotes_map = _collect_v1_quotes(src_root)
    breadth_cache = store.load_cache("breadth_cache.json")
    zt_cache = store.load_cache("zt_dt_cache.json")

    sh_all = kline_cache.get("sh000001") or []
    sz_all = kline_cache.get("sz399001") or []
    qz_all = kline_cache.get("sh601995") or []
    idx_names = {x["key"]: x["name"] for x in cfg["indices"]}

    aligned_signals: List[Dict[str, Any]] = []
    migrated_dates = sorted(breadth_limits.keys())

    for d in migrated_dates:
        bl = breadth_limits[d]
        breadth_obj = {
            "date": d,
            "up_count": bl.get("up_count"),
            "down_count": bl.get("down_count"),
            "flat_count": bl.get("flat_count"),
            "total_count": bl.get("total_count"),
            "up_ratio": bl["up_ratio"],
            "ratio_updown": bl.get("ratio_updown"),
            "new_high20": bl.get("new_high20"),
            "new_low20": bl.get("new_low20"),
            "source": bl["source"],
        }
        breadth_cache[d] = breadth_obj

        # 涨跌停：近期（如 11-09）若在线保留窗有 push2ex 池则升级，否则用同源 updown（不混 changedist！）
        lp_obj = None
        if enrich_online and d >= "2026-10-25":
            lp_obj = public_http.fetch_limit_pools(d, sess=sess)
        if lp_obj:
            zt_cache[d] = lp_obj
        else:
            lp_obj = {
                "date": d,
                "uplimit": bl["uplimit"],
                "dnlimit": bl["dnlimit"],
                "zt_rows": [],
                "dt_rows": [],
                "uplimit_source": bl["uplimit_source"],
                "dnlimit_source": bl["dnlimit_source"],
            }

        snap = empty_snapshot(d, source_mode="migrated")
        snap["breadth"] = breadth_obj
        snap["limit_pool"] = lp_obj
        for sym, bars in kline_cache.items():
            sliced = [b for b in bars if b["date"] <= d]
            if sliced:
                snap["klines"][sym] = sliced[-300:]
                if sym in idx_names and sliced[-1]["date"] == d:
                    snap["indices"][sym] = {
                        "name": idx_names[sym],
                        "close": round(sliced[-1]["close"], 2),
                        "pct": round(sliced[-1]["pct"] or 0.0, 2),
                        "amount": sliced[-1]["amount"],
                        "date": d,
                        "source": "em_push2his" if enrich_online else "v1_kline",
                    }
        # 若 quote_<d>.json 有额外指数则补入
        if d in quotes_map:
            for sym, q in quotes_map[d].items():
                if sym in idx_names and sym not in snap["indices"]:
                    snap["indices"][sym] = {
                        "name": idx_names[sym],
                        "close": round(to_float(q.get("price"), 0.0) or 0.0, 2),
                        "pct": round(to_float(q.get("change_percent"), 0.0) or 0.0, 2),
                        "date": d,
                        "source": "v1_quote",
                    }
        m_payload = public_http.build_margin_payload(
            d, margin_cache,
            [b for b in sh_all if b["date"] <= d],
            [b for b in sz_all if b["date"] <= d],
        )
        snap["margin"] = m_payload
        gn_v1 = store.read_json(src_root / "scripts" / "data" / f"global_news_{d}.json")
        if gn_v1 and gn_v1.get("items"):
            snap["global_news"] = gn_v1
        snap["audit"]["completeness"] = {x["key"]: x["status"] for x in gates.check_data_completeness(snap)}
        store.save_snapshot(snap)

        sig_entry = si_engine.compute_signal(
            snap, prior_signals=aligned_signals, cfg=cfg,
            full_klines={"sh000001": [b for b in sh_all if b["date"] <= d],
                         "sz399001": [b for b in sz_all if b["date"] <= d],
                         "sh601995": [b for b in qz_all if b["date"] <= d]},
        )
        if d in v18_by_date:
            sig_entry["si_v18_ref"] = v18_by_date[d].get("si")
            sig_entry["state_v18_ref"] = v18_by_date[d].get("state")
        aligned_signals.append(sig_entry)

    store.save_cache("kline_cache.json", kline_cache)
    store.save_cache("margin_cache.json", margin_cache)
    store.save_cache("breadth_cache.json", breadth_cache)
    store.save_cache("zt_dt_cache.json", zt_cache)
    store.save_signals(aligned_signals, make_backup=True)

    return {
        "migrated_days": len(aligned_signals),
        "first_date": aligned_signals[0]["date"] if aligned_signals else None,
        "last_date": aligned_signals[-1]["date"] if aligned_signals else None,
        "archived_legacy_days": len(v18_by_date),
        "omitted_rawless_dates": sorted(d for d in v18_by_date if d not in breadth_limits),
    }
