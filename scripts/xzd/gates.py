"""五道数据质量闸门（H-1 ~ H-5）实现。"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

from xzd.schema import TemporalGateError


CST = datetime.timezone(datetime.timedelta(hours=8))


def now_cst() -> datetime.datetime:
    return datetime.datetime.now(CST)


def parse_hhmm(hhmm: str) -> Tuple[int, int]:
    parts = hhmm.strip().split(":")
    return int(parts[0]), int(parts[1])


def is_market_closed_for_date(target_date: str, now_dt: Optional[datetime.datetime] = None,
                               close_hhmm: str = "15:05") -> bool:
    """判断在 now_dt 时刻，target_date 是否可视为已完成收盘。"""
    now_dt = now_dt.astimezone(CST) if now_dt else now_cst()
    today_str = now_dt.strftime("%Y-%m-%d")
    if target_date < today_str:
        return True
    if target_date > today_str:
        return False
    ch, cm = parse_hhmm(close_hhmm)
    return (now_dt.hour, now_dt.minute) >= (ch, cm)


def resolve_latest_close_date(kline_dates: List[str], now_dt: Optional[datetime.datetime] = None,
                              close_hhmm: str = "15:05") -> str:
    """H-1 交易日历闸门：若今天有K线且当前未过收盘(15:05)，严格取 < 今天 的最近交易日。"""
    now_dt = now_dt.astimezone(CST) if now_dt else now_cst()
    today_str = now_dt.strftime("%Y-%m-%d")
    valid = sorted({d for d in kline_dates if d <= today_str})
    if not valid:
        raise TemporalGateError("K线交易日历为空，无法判定最近完整收盘日")
    latest = valid[-1]
    if latest == today_str and not is_market_closed_for_date(today_str, now_dt, close_hhmm):
        prior = [d for d in valid if d < today_str]
        if not prior:
            raise TemporalGateError(f"当前为 {today_str} 盘中且无历史完整收盘日")
        return prior[-1]
    return latest


def filter_bars_for_close(bars: List[Dict[str, Any]], target_date: str,
                          now_dt: Optional[datetime.datetime] = None,
                          close_hhmm: str = "15:05") -> List[Dict[str, Any]]:
    """H-1 K线闸门：若 target_date 为今日且未收盘，拦截；否则严格截断 <= target_date。"""
    now_dt = now_dt.astimezone(CST) if now_dt else now_cst()
    today_str = now_dt.strftime("%Y-%m-%d")
    if target_date > today_str:
        raise TemporalGateError(f"目标日期 {target_date} 为未来日期（当前 {today_str}）")
    if target_date == today_str and not is_market_closed_for_date(today_str, now_dt, close_hhmm):
        raise TemporalGateError(
            f"H-1 闸门拦截：{target_date} 当前仍在盘中（未过 {close_hhmm}），禁止将盘中未收盘 K 线作为收盘基准"
        )
    return [b for b in bars if b.get("date", "") <= target_date]


def assert_date_match(actual_date: Optional[str], target_date: str, label: str) -> None:
    if not actual_date or str(actual_date)[:10] != target_date:
        raise TemporalGateError(
            f"H-1 时态不符 [{label}]：实际日期={actual_date!r}，目标基准日={target_date}"
        )


def sanitize_etf_flows(etf_basket: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """H-2 缺失 ≠ 零闸门：当份额变动全 0 或未披露时，强制转为 None（待结算），绝不按 0.0 计。"""
    if not etf_basket:
        return None
    baskets = etf_basket.get("baskets") or {}
    dates = etf_basket.get("dates") or []
    target_date = etf_basket.get("date")

    # 检查基准日各篮子净流入是否全为 None 或全为 0
    vals_on_target: List[Optional[float]] = []
    for b in baskets.values():
        cell = (b.get("daily") or {}).get(target_date) or {}
        vals_on_target.append(cell.get("net_yi"))

    all_missing_or_zero = bool(vals_on_target) and all(
        v is None or abs(float(v)) < 1e-9 for v in vals_on_target
    )
    if all_missing_or_zero and not etf_basket.get("confirmed_zero_flow"):
        for b in baskets.values():
            daily = b.get("daily") or {}
            if target_date in daily:
                daily[target_date]["net_yi"] = None
            if len(dates) <= 1:
                b["total_yi"] = None
            else:
                valid_vals = [
                    daily[d]["net_yi"] for d in dates
                    if d in daily and daily[d].get("net_yi") is not None
                ]
                b["total_yi"] = round(sum(valid_vals), 2) if valid_vals else None
        dt_map = etf_basket.get("day_total")
        if isinstance(dt_map, dict):
            dt_map[target_date] = None
            if all(v is None for v in dt_map.values()):
                etf_basket["day_total"] = None
                etf_basket["grand_total_yi"] = None
        else:
            etf_basket["day_total"] = None
            etf_basket["grand_total_yi"] = None
        etf_basket["unsettled"] = True
        if not etf_basket.get("note"):
            etf_basket["note"] = (
                f"⚠️ {target_date} 份额数据未结算或接口返回全 0（按 H-2 红线判「字段缺失」而非零流入），"
                "申赎净流入全部标「待结算」，禁止按 0 计。"
            )
    else:
        etf_basket["unsettled"] = False
    return etf_basket


def detect_source_discontinuity(cur_entry: Dict[str, Any],
                                prev_entry: Optional[Dict[str, Any]]) -> Optional[str]:
    """H-3 跨日同源锁死检查：比较连续两日涨跌停口径或模型版本是否切换。"""
    if not prev_entry:
        return None
    diffs = []
    for field, label in (
        ("dnlimit_source", "跌停取数源"),
        ("uplimit_source", "涨停取数源"),
        ("algo", "SI算法版本"),
    ):
        c_val = cur_entry.get(field)
        p_val = prev_entry.get(field)
        if c_val and p_val and c_val != p_val:
            diffs.append(f"{label}由 {p_val} 切换为 {c_val}")
    if not diffs:
        return None
    return (
        "⚠️ 口径切换提示：" + "；".join(diffs)
        + "。跨日口径不可直接同比，SI 环比含口径切换成分，不得直接解读为情绪升温或降温。"
    )


def check_data_completeness(snapshot: Dict[str, Any],
                            signal: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """H-4 生成数据驱动的栏目就绪度清单（用于终端摘要与卡片顶部徽章）。"""
    idx_cnt = len(snapshot.get("indices") or {})
    breadth = snapshot.get("breadth") or {}
    limit_pool = snapshot.get("limit_pool") or {}
    margin = snapshot.get("margin") or {}
    etf = snapshot.get("etf_basket") or {}
    sec = snapshot.get("sector_position") or {}
    news = snapshot.get("global_news") or {}

    has_breadth = breadth.get("up_ratio") is not None
    has_limit = (limit_pool.get("uplimit") is not None and limit_pool.get("dnlimit") is not None)
    has_margin = margin.get("balance_tn") is not None
    etf_settled = bool(etf and not etf.get("unsettled") and etf.get("grand_total_yi") is not None)
    etf_partial = bool(etf and (etf.get("etf_overview") or etf.get("baskets")))
    has_sec = bool(sec and (sec.get("high_kill") is not None or sec.get("low_start") is not None)
                   and not sec.get("unavailable"))
    has_news = bool(news and (news.get("items") or []))

    items = [
        {"key": "indices", "label": f"指数({idx_cnt}/6)", "status": "ok" if idx_cnt >= 6 else ("warn" if idx_cnt > 0 else "missing")},
        {"key": "breadth", "label": "广度", "status": "ok" if has_breadth else "missing"},
        {"key": "limit", "label": "涨跌停", "status": "ok" if has_limit else "missing"},
        {"key": "margin", "label": "两融", "status": "ok" if has_margin else "missing"},
        {"key": "etf", "label": "ETF申赎" if etf_settled else "ETF待结", "status": "ok" if etf_settled else ("warn" if etf_partial else "missing")},
        {"key": "sector", "label": "板块", "status": "ok" if has_sec else "missing"},
        {"key": "news", "label": "要闻", "status": "ok" if has_news else "missing"},
    ]
    if signal and signal.get("degraded"):
        items.append({"key": "model", "label": "降级SI", "status": "warn"})
    return items
