"""MCP 快照接入适配器（兼容一代 _mcp_snapshot_<D>.json 并执行 H-1 ~ H-3 闸门）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from xzd import config, gates, store
from xzd.schema import empty_snapshot, normalize_kline_bars, to_float, to_int


def ingest_mcp_snapshot(snapshot_path: Path, target_date: str,
                        cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or config.load_config()
    raw = store.read_json(snapshot_path)
    if not isinstance(raw, dict):
        raise ValueError(f"无效的 MCP 快照文件: {snapshot_path}")
    gates.assert_date_match(raw.get("date"), target_date, "mcp_snapshot.date")

    snap = empty_snapshot(target_date, source_mode="mcp", is_intraday=False)
    warnings: List[str] = []

    # 1) updown -> breadth + limit_pool
    ud_row = ((raw.get("updown") or {}).get("data") or {}).get("row") or {}
    ud_date = ((raw.get("updown") or {}).get("data") or {}).get("date")
    if ud_row:
        gates.assert_date_match(ud_date, target_date, "updown.date")
        up_ratio = to_float(ud_row.get("RATIO_UP"))
        snap["breadth"] = {
            "date": target_date,
            "up_count": to_int(ud_row.get("CNT_RED")),
            "down_count": to_int(ud_row.get("CNT_GREEN")),
            "flat_count": to_int(ud_row.get("CNT_ZERO")),
            "total_count": to_int(ud_row.get("CNT_TOTAL")),
            "up_ratio": up_ratio,
            "ratio_updown": to_float(ud_row.get("RATIO_UPDOWN")),
            "new_high20": to_int(ud_row.get("CNT_HIGH20")),
            "new_low20": to_int(ud_row.get("CNT_LOW20")),
            "source": "westock_updown",
        }
        snap["limit_pool"] = {
            "date": target_date,
            "uplimit": to_int(ud_row.get("CNT_REACH_UPLIMIT")),
            "dnlimit": to_int(ud_row.get("CNT_REACH_DNLIMIT")),
            "zt_rows": [],
            "dt_rows": [],
            "uplimit_source": "updown_uplimit",
            "dnlimit_source": "updown_dnlimit",
        }
        breadth_cache = store.load_cache("breadth_cache.json")
        breadth_cache[target_date] = snap["breadth"]
        store.save_cache("breadth_cache.json", breadth_cache)

    # 2) quote -> indices (校验每条 time)
    quotes = (raw.get("quote") or {}).get("quotes") or {}
    q_date = (raw.get("quote") or {}).get("date")
    if q_date:
        gates.assert_date_match(q_date, target_date, "quote.date")
    idx_names = {x["key"]: x["name"] for x in cfg["indices"]}
    for sym, q in quotes.items():
        qt = str(q.get("time") or "")[:10]
        if qt and qt != target_date:
            warnings.append(f"quote[{sym}] time={qt} 与 {target_date} 不符，已拦截")
            continue
        if sym in idx_names:
            snap["indices"][sym] = {
                "name": idx_names[sym],
                "close": round(to_float(q.get("price"), 0.0) or 0.0, 2),
                "pct": round(to_float(q.get("change_percent"), 0.0) or 0.0, 2),
                "date": target_date,
                "source": "westock_quote",
            }

    # 3) bars + kline_cache merge
    kline_cache = store.load_cache("kline_cache.json")
    bars_block = raw.get("bars") or {}
    for sym, bar in bars_block.items():
        if sym == "source" or not isinstance(bar, dict):
            continue
        gates.assert_date_match(bar.get("date"), target_date, f"bars.{sym}")
        existing = kline_cache.get(sym) or []
        merged = normalize_kline_bars(existing + [bar], max_date=target_date)
        kline_cache[sym] = merged
        snap["klines"][sym] = merged[-300:]
        if sym in idx_names and sym not in snap["indices"]:
            last = merged[-1]
            snap["indices"][sym] = {
                "name": idx_names[sym],
                "close": round(last["close"], 2),
                "pct": round(last["pct"] or 0.0, 2),
                "amount": last["amount"],
                "date": target_date,
                "source": "westock_bar",
            }
    store.save_cache("kline_cache.json", kline_cache)

    # 4) index_probe / sector_probe（如存在不采信记录则留痕）
    if (raw.get("index_probe") or {}).get("verdict"):
        snap["idx_notes"].append(raw["index_probe"]["verdict"])
    if (raw.get("sector_probe") or {}).get("verdict"):
        warnings.append(raw["sector_probe"]["verdict"])

    # 5) etf overview -> basket (经 H-2 洗净)
    etf = raw.get("etf") or {}
    if etf.get("rows"):
        baskets = {}
        for bcfg in cfg["etf_baskets"]:
            row = next((r for r in etf["rows"] if r.get("basket") == bcfg["key"]), None)
            baskets[bcfg["key"]] = {
                "name": bcfg["name"],
                "index": bcfg["name"],
                "etf_count": 1 if row else 0,
                "members": [{"code": row["code"], "name": row["name"]}] if row else [],
                "daily": {target_date: {"net_yi": None, "amount_yi": row.get("turnover_yi") if row else None, "n": 1 if row else 0}},
                "total_yi": None,
            }
        snap["etf_basket"] = gates.sanitize_etf_flows({
            "date": target_date,
            "start": target_date,
            "days": 1,
            "dates": [target_date],
            "baskets": baskets,
            "day_total": None,
            "grand_total_yi": None,
            "etf_overview": etf["rows"],
            "source": "westock_etf",
            "note": etf.get("note") or "",
        })

    # 6) news
    news = raw.get("news") or {}
    if news.get("items"):
        snap["global_news"] = {
            "mode": news.get("mode", "LITE"),
            "date": target_date,
            "source": news.get("source", "westock_news"),
            "items": news["items"],
            "note": "⚠️ LITE 模式 · 仅列要闻条目，方向与影响力未评分 · 仅供参考",
        }

    snap["audit"]["warnings"] = warnings
    snap["audit"]["completeness"] = {x["key"]: x["status"] for x in gates.check_data_completeness(snap)}
    store.save_snapshot(snap)
    return snap
