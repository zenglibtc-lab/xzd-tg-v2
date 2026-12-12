"""统一数据结构（DailyMarketSnapshot）校验与规范化。"""
from __future__ import annotations

import datetime
import math
from typing import Any, Dict, Iterable, List, Optional


class MissingRequiredDataError(RuntimeError):
    """必需数据缺失（按 H-1/H-2 红线严格拒算）。"""


class TemporalGateError(ValueError):
    """时态/日历闸门拦截（例如盘中快照冒充收盘或日期错配）。"""


def to_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return default
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else default
    s = str(val).strip().replace(",", "").replace("%", "")
    if s in ("", "-", "--", "—", "None", "null", "nan", "NaN"):
        return default
    try:
        v = float(s)
        return v if math.isfinite(v) else default
    except ValueError:
        return default


def to_int(val: Any, default: Optional[int] = None) -> Optional[int]:
    v = to_float(val, None)
    return int(round(v)) if v is not None else default


def validate_date_str(date_str: str) -> str:
    datetime.datetime.strptime(date_str, "%Y-%m-%d")
    return date_str


def normalize_kline_bars(bars: Iterable[Dict[str, Any]], max_date: Optional[str] = None) -> List[Dict[str, Any]]:
    """按日期去重并升序排列 K 线节点；统一字段为 date/open/close/high/low/volume/amount/pct。"""
    by_date: Dict[str, Dict[str, Any]] = {}
    for b in bars or []:
        d = str(b.get("date") or "")[:10]
        if not d:
            continue
        if max_date and d > max_date:
            continue
        close = to_float(b.get("close", b.get("last")))
        if close is None or close <= 0:
            continue
        op = to_float(b.get("open"), close)
        hi = to_float(b.get("high"), close)
        lo = to_float(b.get("low"), close)
        vol = to_float(b.get("volume"), 0.0)
        amt = to_float(b.get("amount"), 0.0)
        pct = to_float(b.get("pct", b.get("change_pct")))
        by_date[d] = {
            "date": d,
            "open": round(op, 4),
            "close": round(close, 4),
            "high": round(hi, 4),
            "low": round(lo, 4),
            "volume": vol,
            "amount": amt,
            "pct": round(pct, 2) if pct is not None else None,
        }
    ordered = [by_date[d] for d in sorted(by_date.keys())]
    # 若上游缺失 pct，用相邻收盘补算
    for i, bar in enumerate(ordered):
        if bar["pct"] is None and i > 0 and ordered[i - 1]["close"] > 0:
            bar["pct"] = round((bar["close"] / ordered[i - 1]["close"] - 1.0) * 100.0, 2)
    return ordered


def empty_snapshot(date: str, source_mode: str = "public_http", is_intraday: bool = False) -> Dict[str, Any]:
    validate_date_str(date)
    return {
        "schema_version": "2.0",
        "date": date,
        "captured_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))
        ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "source_mode": source_mode,
        "is_intraday": bool(is_intraday),
        "indices": {},
        "idx_notes": [],
        "breadth": None,
        "limit_pool": None,
        "klines": {},
        "margin": None,
        "etf_basket": None,
        "sector_position": None,
        "intraday_etf": None,
        "global_news": None,
        "audit": {
            "skipped_sources": [],
            "warnings": [],
            "completeness": {},
        },
    }


def validate_snapshot(snap: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(snap, dict):
        raise ValueError("snapshot 必须为 dict")
    if "date" not in snap:
        raise ValueError("snapshot 缺少 date 字段")
    validate_date_str(snap["date"])
    for key in ("indices", "klines", "audit"):
        if key not in snap or not isinstance(snap[key], dict):
            raise ValueError(f"snapshot 缺少或非法字段: {key}")
    return snap
