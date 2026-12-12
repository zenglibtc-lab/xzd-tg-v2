"""零鉴权公开 HTTP 数据源适配器（东财 / 腾讯 / 上交所 / 深交所）。"""
from __future__ import annotations

import datetime
import re
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

from xzd import config, gates, store
from xzd.schema import empty_snapshot, normalize_kline_bars, to_float, to_int


UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"


def _session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Connection": "close"})
    return s


def _get_json(sess: requests.Session, url: str, headers: Optional[Dict[str, str]] = None,
              timeout: int = 10, retries: int = 2) -> Any:
    last_err: Optional[Exception] = None
    req_headers = {"User-Agent": UA, "Connection": "close"}
    if headers:
        req_headers.update(headers)
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, headers=req_headers, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"GET failed ({url[:80]}): {last_err}")


# ---------------------------------------------------------------------------
# 1. K 线与交易日历（腾讯 newfqkline 主通道 + 东财 push2his 互补）
# ---------------------------------------------------------------------------

def _secid_to_qq_sym(secid: str) -> Optional[str]:
    if "." not in secid:
        return None
    mkt, code = secid.split(".", 1)
    if mkt == "1":
        return f"sh{code}"
    if mkt == "0":
        return f"bj{code}" if code.startswith(("8", "4", "92")) else f"sz{code}"
    return None


def fetch_kline_qq(sym: str, lmt: int = 300, fqt: int = 1,
                   sess: Optional[requests.Session] = None) -> List[Dict[str, Any]]:
    sess = sess or _session()
    qmode = "qfq" if fqt == 1 else ""
    url = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={sym},day,,,{lmt},{qmode}"
    js = _get_json(sess, url, timeout=12)
    node = ((js or {}).get("data") or {}).get(sym) or {}
    raw_bars = node.get("qfqday") or node.get("day") or []
    bars: List[Dict[str, Any]] = []
    for row in raw_bars:
        if not isinstance(row, list) or len(row) < 6:
            continue
        amt_wan = to_float(row[8]) if len(row) > 8 else None
        bars.append({
            "date": str(row[0])[:10],
            "open": to_float(row[1]),
            "close": to_float(row[2]),
            "high": to_float(row[3]),
            "low": to_float(row[4]),
            "volume": to_float(row[5], 0.0),
            "amount": (amt_wan * 1e4) if amt_wan is not None else 0.0,
            "pct": None,
        })
    return normalize_kline_bars(bars)


def fetch_kline_em(secid: str, lmt: int = 300, fqt: int = 1,
                   sess: Optional[requests.Session] = None) -> List[Dict[str, Any]]:
    sess = sess or _session()
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get"
        f"?secid={secid}&fields1=f1,f2,f3,f4,f5,f6"
        f"&fields2=f51,f52,f53,f54,f55,f56,f57,f59&klt=101&fqt={fqt}&end=20500101&lmt={lmt}"
    )
    js = _get_json(sess, url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=12)
    klines = ((js or {}).get("data") or {}).get("klines") or []
    bars: List[Dict[str, Any]] = []
    for row in klines:
        parts = str(row).split(",")
        if len(parts) < 7:
            continue
        bars.append({
            "date": parts[0],
            "open": to_float(parts[1]),
            "close": to_float(parts[2]),
            "high": to_float(parts[3]),
            "low": to_float(parts[4]),
            "volume": to_float(parts[5], 0.0),
            "amount": to_float(parts[6], 0.0),
            "pct": to_float(parts[7]) if len(parts) > 7 else None,
        })
    return normalize_kline_bars(bars)


def fetch_kline_csindex(index_code: str, lmt: int = 300,
                        sess: Optional[requests.Session] = None) -> List[Dict[str, Any]]:
    """中证指数官网公开日线兜底（用于 2.931643 等中证跨市场指数在东财断连时取数）。"""
    sess = sess or _session()
    end_dt = gates.now_cst().date()
    start_dt = end_dt - datetime.timedelta(days=max(int(lmt * 1.8), 90))
    url = (
        "https://www.csindex.com.cn/csindex-home/perf/index-perf"
        f"?indexCode={index_code}&startDate={start_dt.strftime('%Y%m%d')}&endDate={end_dt.strftime('%Y%m%d')}"
    )
    js = _get_json(sess, url, headers={"Referer": "https://www.csindex.com.cn/"}, timeout=10, retries=1)
    rows = (js or {}).get("data") or []
    bars: List[Dict[str, Any]] = []
    for r in rows:
        td = str(r.get("tradeDate") or "").strip()
        if len(td) == 8 and td.isdigit():
            d_str = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
        else:
            d_str = td[:10]
        if len(d_str) != 10:
            continue
        tv_yi = to_float(r.get("tradingValue"))
        bars.append({
            "date": d_str,
            "open": to_float(r.get("open")),
            "close": to_float(r.get("close")),
            "high": to_float(r.get("high")),
            "low": to_float(r.get("low")),
            "volume": to_float(r.get("tradingVol"), 0.0),
            "amount": (tv_yi * 1e8) if tv_yi is not None else 0.0,
            "pct": to_float(r.get("changePct")),
        })
    return normalize_kline_bars(bars)[-lmt:]


def fetch_kline_series(secid: str, lmt: int = 300, fqt: int = 1,
                       sess: Optional[requests.Session] = None) -> List[Dict[str, Any]]:
    qq_sym = _secid_to_qq_sym(secid)
    if qq_sym:
        try:
            bars = fetch_kline_qq(qq_sym, lmt=lmt, fqt=fqt, sess=sess)
            if bars:
                return bars
        except Exception:
            pass
    try:
        bars = fetch_kline_em(secid, lmt=lmt, fqt=fqt, sess=sess)
        if bars:
            return bars
    except Exception:
        if secid.startswith("2."):
            return fetch_kline_csindex(secid.split(".", 1)[1], lmt=lmt, sess=sess)
        raise
    return []


def resolve_latest_trading_close(cfg: Optional[Dict[str, Any]] = None) -> str:
    cfg = cfg or config.load_config()
    bars = fetch_kline_series("1.000001", lmt=20)
    dates = [b["date"] for b in bars]
    return gates.resolve_latest_close_date(dates, close_hhmm=cfg.get("market_close_hhmm", "15:05"))


# ---------------------------------------------------------------------------
# 2. 涨停 / 跌停股池（EastMoney push2ex）
# ---------------------------------------------------------------------------

def fetch_limit_pools(target_date: str, sess: Optional[requests.Session] = None) -> Optional[Dict[str, Any]]:
    sess = sess or _session()
    d_compact = target_date.replace("-", "")
    hdrs = {"Referer": "https://quote.eastmoney.com/"}

    def _pull(endpoint: str, sort_col: str) -> Tuple[Optional[int], List[Dict[str, Any]]]:
        url = (
            f"https://push2ex.eastmoney.com/{endpoint}"
            "?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt"
            f"&Pageindex=0&pagesize=500&sort={sort_col}&date={d_compact}"
        )
        js = _get_json(sess, url, headers=hdrs, timeout=12)
        data = (js or {}).get("data")
        if not isinstance(data, dict):
            return None, []
        tc = to_int(data.get("tc"), 0)
        pool = data.get("pool") or []
        return tc, pool

    try:
        zt_tc, zt_raw = _pull("getTopicZTPool", "fbt:asc")
        dt_tc, dt_raw = _pull("getTopicDTPool", "fund:asc")
    except Exception:
        return None

    zb_tc = None
    try:
        zb_tc, _ = _pull("getTopicZBPool", "fbt:asc")
    except Exception:
        zb_tc = None

    # push2ex 历史保留窗有限（约 20~30 天）；超窗时两者同返 0/空池
    if (zt_tc in (None, 0)) and (dt_tc in (None, 0)) and not zt_raw and not dt_raw:
        return None

    zt_rows = []
    for r in zt_raw:
        lbt_str = str(r.get("lbt") or "").zfill(6)
        zt_rows.append({
            "代码": r.get("c"),
            "名称": r.get("n"),
            "行业": r.get("hybk"),
            "涨跌幅": to_float(r.get("zdp")),
            "连板数": to_int(r.get("lbc"), 1),
            "炸板次数": to_int(r.get("zbc"), 0),
            "最后封板时间": lbt_str,
            "封板资金": to_float(r.get("fund"), 0.0),
        })
    dt_rows = [
        {
            "代码": r.get("c"),
            "名称": r.get("n"),
            "行业": r.get("hybk"),
            "涨跌幅": to_float(r.get("zdp")),
            "连续跌停": to_int(r.get("days"), 1),
        }
        for r in dt_raw
    ]
    ul_n = zt_tc if zt_tc is not None else len(zt_rows)
    dl_n = dt_tc if dt_tc is not None else len(dt_rows)
    real_zha_rate = round(zb_tc / (ul_n + zb_tc) * 100.0, 1) if (zb_tc is not None and (ul_n + zb_tc) > 0) else None
    consec2_cnt = sum(1 for r in zt_rows if int(r.get("连板数") or 1) >= 2)
    return {
        "date": target_date,
        "uplimit": ul_n,
        "dnlimit": dl_n,
        "zb_count": zb_tc,
        "real_zha_rate_pct": real_zha_rate,
        "consec2_count": consec2_cnt,
        "zt_rows": zt_rows,
        "dt_rows": dt_rows,
        "uplimit_source": "em_zt_pool",
        "dnlimit_source": "em_dt_pool",
    }


# ---------------------------------------------------------------------------
# 3. 两融全市场序列（EastMoney RPTA_RZRQ_LSHJ）
# ---------------------------------------------------------------------------

def fetch_margin_history(pages: int = 1, page_size: int = 300,
                         sess: Optional[requests.Session] = None) -> Dict[str, Dict[str, Any]]:
    sess = sess or _session()
    out: Dict[str, Dict[str, Any]] = {}
    for page in range(1, pages + 1):
        url = (
            "https://datacenter-web.eastmoney.com/api/data/v1/get"
            "?reportName=RPTA_RZRQ_LSHJ"
            "&columns=DIM_DATE,RZYE,RZMRE,RZYEZB,RQYE"
            f"&pageSize={page_size}&pageNumber={page}&sortColumns=DIM_DATE&sortTypes=-1"
        )
        js = _get_json(sess, url, headers={"Referer": "https://data.eastmoney.com/"}, timeout=12)
        rows = ((js or {}).get("result") or {}).get("data") or []
        for r in rows:
            dt = str(r.get("DIM_DATE") or "")[:10]
            rzye = to_float(r.get("RZYE"))
            if not dt or rzye is None:
                continue
            rzmre = to_float(r.get("RZMRE"))
            rzyezb = to_float(r.get("RZYEZB"))
            out[dt] = {
                "date": dt,
                "balance_tn": round(rzye / 1e12, 6),
                "buy_yi": round(rzmre / 1e8, 4) if rzmre is not None else None,
                "leverage_ratio_pct": round(rzyezb, 4) if rzyezb is not None else None,
            }
    return out


def build_margin_payload(target_date: str, margin_map: Dict[str, Dict[str, Any]],
                         sh_bars: List[Dict[str, Any]], sz_bars: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """基于 <= target_date 的历史两融与两市成交额合成第 7/9 条完整载荷。"""
    dates = sorted(d for d in margin_map.keys() if d <= target_date)
    if not dates:
        return None
    last_d = dates[-1]
    cur = margin_map[last_d]
    bal = cur.get("balance_tn")
    if bal is None:
        return None

    win_1y = [margin_map[d]["balance_tn"] for d in dates[-250:] if margin_map[d].get("balance_tn") is not None]
    rank_1y = round(100.0 * sum(1 for v in win_1y if v <= bal) / len(win_1y), 1) if win_1y else None

    def _chg(n: int) -> Optional[float]:
        if len(dates) <= n:
            return None
        prev_v = margin_map[dates[-1 - n]].get("balance_tn")
        return round((bal / prev_v - 1.0) * 100.0, 2) if prev_v else None

    chg5 = _chg(5)
    chg20 = _chg(20)
    hi_1y = max(win_1y) if win_1y else None
    from_high = round((bal / hi_1y - 1.0) * 100.0, 2) if hi_1y else None

    # 杠杆率（融资余额/流通市值 %）及近1年分位
    lev_ratio = cur.get("leverage_ratio_pct")
    lev_win = [
        margin_map[d]["leverage_ratio_pct"] for d in dates[-250:]
        if margin_map[d].get("leverage_ratio_pct") is not None
    ]
    lev_rank = (
        round(100.0 * sum(1 for v in lev_win if v <= lev_ratio) / len(lev_win), 1)
        if (lev_ratio is not None and lev_win) else None
    )

    # 两市成交额与第 9 条融资买入占比
    sh_amt = {b["date"]: b["amount"] / 1e8 for b in sh_bars if b.get("amount")}
    sz_amt = {b["date"]: b["amount"] / 1e8 for b in sz_bars if b.get("amount")}
    two_amt = {d: sh_amt[d] + sz_amt[d] for d in (sh_amt.keys() & sz_amt.keys())}

    buy_ratios: List[Tuple[str, float, float, float]] = []
    for d in dates[-65:]:
        b_yi = margin_map[d].get("buy_yi")
        a_yi = two_amt.get(d)
        if b_yi is not None and a_yi and a_yi > 0:
            buy_ratios.append((d, round(b_yi / a_yi * 100.0, 2), b_yi, a_yi))

    buy_ratio_pct = buy_ratios[-1][1] if (buy_ratios and buy_ratios[-1][0] == last_d) else None
    buy_yi = buy_ratios[-1][2] if buy_ratio_pct is not None else cur.get("buy_yi")
    amt_yi = round(buy_ratios[-1][3], 1) if buy_ratio_pct is not None else two_amt.get(last_d)
    buy_rank_55 = None
    buy_ma5_vs_ma20 = None
    if buy_ratio_pct is not None:
        hist_r = [x[1] for x in buy_ratios[-55:]]
        buy_rank_55 = round(100.0 * sum(1 for v in hist_r if v <= buy_ratio_pct) / len(hist_r), 1)
        if len(hist_r) >= 20:
            ma5 = sum(hist_r[-5:]) / 5.0
            ma20 = sum(hist_r[-20:]) / 20.0
            if ma20 > 0:
                buy_ma5_vs_ma20 = round((ma5 / ma20 - 1.0) * 100.0, 1)

    # 顶背离判定：余额创20日新高，但上证未创20日新高
    sh_cl = {b["date"]: b["close"] for b in sh_bars if b["date"] <= last_d}
    div_hit = False
    div_text = ""
    if len(dates) >= 20:
        bal20 = [margin_map[d]["balance_tn"] for d in dates[-20:] if margin_map[d].get("balance_tn") is not None]
        sh20 = [sh_cl[d] for d in dates[-20:] if d in sh_cl]
        if bal20 and sh20 and bal >= max(bal20) - 1e-6 and last_d in sh_cl and sh_cl[last_d] < max(sh20) * 0.995:
            div_hit = True
            div_text = "融资余额创20日新高但上证未同步新高 —— 杠杆硬扛顶背离信号。"

    series_60d = [
        {"date": d, "total": round(margin_map[d]["balance_tn"], 4)}
        for d in dates[-60:]
        if margin_map[d].get("balance_tn") is not None
    ]
    tone = "danger" if (rank_1y and rank_1y >= 90) or (chg5 is not None and chg5 <= -3) or div_hit else (
        "warn" if (rank_1y and rank_1y >= 75) or (lev_rank and lev_rank >= 70) else (
            "good" if (rank_1y and rank_1y <= 25) else "info"
        )
    )
    return {
        "date": last_d,
        "target_date": target_date,
        "balance_tn": round(bal, 4),
        "buy_yi": round(buy_yi, 2) if buy_yi is not None else None,
        "amount_yi": round(amt_yi, 1) if amt_yi is not None else None,
        "leverage_ratio_pct": round(lev_ratio, 2) if lev_ratio is not None else None,
        "leverage_rank_1y": lev_rank,
        "rank_1y": rank_1y,
        "chg5_pct": chg5,
        "chg20_pct": chg20,
        "from_high_pct": from_high,
        "buy_ratio_pct": buy_ratio_pct,
        "buy_ratio_rank_55d": buy_rank_55,
        "buy_ratio_ma5_vs_ma20_pct": buy_ma5_vs_ma20,
        "buy_samples": len(buy_ratios[-55:]),
        "divergence": {"divergence": div_hit, "text": div_text},
        "series_60d": series_60d,
        "tone": tone,
        "source": cur.get("source", "em_rzrq"),
    }


# ---------------------------------------------------------------------------
# 4. 宽基 ETF 官方份额（SSE + SZSE）与行情快照
# ---------------------------------------------------------------------------

def fetch_sse_etf_shares(date_str: str, sess: Optional[requests.Session] = None) -> Dict[str, float]:
    """上交所官方 ETF 每日份额（万份）：{code: tot_vol_wan}"""
    sess = sess or _session()
    url = (
        "https://query.sse.com.cn/commonQuery.do"
        f"?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L&STAT_DATE={date_str}&SEC_CODE=510300"
    )
    js = _get_json(sess, url, headers={"Referer": "https://www.sse.com.cn/"}, timeout=12)
    rows = (js or {}).get("result") or ((js or {}).get("pageHelp") or {}).get("data") or []
    out: Dict[str, float] = {}
    for r in rows:
        if str(r.get("STAT_DATE") or "")[:10] != date_str:
            continue
        code = str(r.get("SEC_CODE") or "").strip()
        vol = to_float(r.get("TOT_VOL"))
        if code and vol is not None:
            out[code] = vol
    return out


def fetch_szse_etf_share(code: str, sess: Optional[requests.Session] = None) -> Tuple[Optional[str], Optional[float]]:
    """深交所官方 ETF 当前披露规模（万份）：返回 (stat_date, tot_vol_wan)。"""
    sess = sess or _session()
    url = (
        "https://www.szse.cn/api/report/ShowReport/data"
        f"?SHOWTYPE=JSON&CATALOGID=1945&TABKEY=tab1&txtQueryKeyAndJC={code}"
    )
    js = _get_json(sess, url, headers={"Referer": "https://www.szse.cn/"}, timeout=12)
    if not isinstance(js, list) or not js:
        return None, None
    block = js[0]
    col_desc = str(((block.get("metadata") or {}).get("cols") or {}).get("dqgm") or "")
    m = re.search(r"(\d{4}-\d{2}-\d{2})", col_desc)
    stat_date = m.group(1) if m else None
    for row in block.get("data") or []:
        if code in str(row.get("sys_key") or ""):
            vol = to_float(row.get("dqgm"))
            return stat_date, vol
    return stat_date, None


def fetch_etf_basket_and_overview(target_date: str, prev_date: Optional[str],
                                  cfg: Dict[str, Any], shares_cache: Dict[str, Dict[str, float]],
                                  sess: Optional[requests.Session] = None) -> Dict[str, Any]:
    sess = sess or _session()
    baskets_cfg = cfg["etf_baskets"]

    # 1) 先拉取各成员 ETF 日 K（不复权 fqt=0），提取精确交易日历、成交额、涨跌幅、均价
    overview_rows: List[Dict[str, Any]] = []
    member_bars: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for bcfg in baskets_cfg:
        for m in bcfg["members"]:
            secid = ("1." if m["market"] == "SH" else "0.") + m["code"]
            try:
                bars = fetch_kline_series(secid, lmt=30, fqt=0, sess=sess)
                bars = [b for b in bars if b["date"] <= target_date]
            except Exception:
                bars = []
            by_d = {b["date"]: b for b in bars}
            member_bars[m["code"]] = by_d

    trade_cal = sorted({d for by_d in member_bars.values() for d in by_d.keys() if d <= target_date})
    if not trade_cal:
        trade_cal = sorted({x for x in (prev_date, target_date) if x})
    exact_prev_map = {trade_cal[i]: trade_cal[i - 1] for i in range(1, len(trade_cal))}

    # 2) 回补最近 6 个连续交易日的上交所官方份额（防止跨日断档把多日申赎误算成单日！）
    for d in trade_cal[-6:]:
        if len(shares_cache.get(d) or {}) < 5:
            try:
                sse_map = fetch_sse_etf_shares(d, sess=sess)
                if sse_map:
                    shares_cache.setdefault(d, {}).update(sse_map)
            except Exception:
                pass

    # 3) 抓取深交所代表 ETF（写入对应 stat_date 缓存）
    for bcfg in baskets_cfg:
        for m in bcfg["members"]:
            if m["market"] == "SZ":
                try:
                    sd, vol = fetch_szse_etf_share(m["code"], sess=sess)
                    if sd and vol is not None:
                        shares_cache.setdefault(sd, {})[m["code"]] = vol
                except Exception:
                    pass

    for bcfg in baskets_cfg:
        for m in bcfg["members"]:
            by_d = member_bars.get(m["code"]) or {}
            if m["code"] == bcfg["anchor"] and target_date in by_d:
                cur_b = by_d[target_date]
                ordered_bars = [by_d[k] for k in sorted(by_d.keys())]
                hist_20 = [b["amount"] for b in ordered_bars[:-1][-20:] if b.get("amount")]
                avg20_yi = (sum(hist_20) / len(hist_20) / 1e8) if hist_20 else None
                t_yi = round(cur_b["amount"] / 1e8, 2)
                vol_ratio = round(t_yi / avg20_yi, 2) if avg20_yi else None
                sh_cur = (shares_cache.get(target_date) or {}).get(m["code"])
                size_yi = round(sh_cur * cur_b["close"] / 1e4, 2) if sh_cur else None
                overview_rows.append({
                    "basket": bcfg["key"],
                    "code": ("sh" if m["market"] == "SH" else "sz") + m["code"],
                    "name": m["name"],
                    "close": cur_b["close"],
                    "chgPct": cur_b["pct"],
                    "turnover_yi": t_yi,
                    "turnover_avg20_yi": round(avg20_yi, 2) if avg20_yi else None,
                    "vol_ratio": vol_ratio,
                    "size_yi": size_yi,
                })

    # 4) 按指数篮子计算近 5 个连续交易日净申赎（严格只用相邻上一交易日 pd_ = exact_prev_map[d]！）
    window_dates = trade_cal[-5:] if trade_cal else [target_date]
    if target_date not in window_dates:
        window_dates = (window_dates + [target_date])[-5:]

    baskets_out: Dict[str, Any] = {}
    day_totals: Dict[str, Optional[float]] = {d: 0.0 for d in window_dates}
    day_valid_cnt: Dict[str, int] = {d: 0 for d in window_dates}

    for bcfg in baskets_cfg:
        daily_map: Dict[str, Dict[str, Any]] = {}
        for d in window_dates:
            pd_ = exact_prev_map.get(d)
            net_sum = 0.0
            amt_sum = 0.0
            n_flow = 0
            n_amt = 0
            for m in bcfg["members"]:
                code = m["code"]
                bar = member_bars.get(code, {}).get(d)
                if bar and bar.get("amount"):
                    amt_sum += bar["amount"] / 1e8
                    n_amt += 1
                sh_t = (shares_cache.get(d) or {}).get(code)
                sh_p = (shares_cache.get(pd_) or {}).get(code) if pd_ else None
                if sh_t is not None and sh_p is not None and bar:
                    vwap = (bar["amount"] / (bar["volume"] * 100.0)) if (bar.get("volume") or 0) > 0 else bar["close"]
                    if not (0.5 * bar["close"] <= vwap <= 1.5 * bar["close"]):
                        vwap = bar["close"]
                    net_yi = (sh_t - sh_p) * vwap / 1e4
                    net_sum += net_yi
                    n_flow += 1
            net_val = round(net_sum, 2) if n_flow > 0 else None
            if net_val is not None:
                day_totals[d] = round((day_totals[d] or 0.0) + net_val, 2)
                day_valid_cnt[d] += 1
            daily_map[d] = {
                "net_yi": net_val,
                "amount_yi": round(amt_sum, 2) if n_amt > 0 else None,
                "n": n_flow if n_flow > 0 else n_amt,
            }
        tot_vals = [daily_map[d]["net_yi"] for d in window_dates if daily_map[d]["net_yi"] is not None]
        baskets_out[bcfg["key"]] = {
            "name": bcfg["name"],
            "index": bcfg["name"],
            "etf_count": len(bcfg["members"]),
            "members": [{"code": m["code"], "name": m["name"]} for m in bcfg["members"]],
            "daily": daily_map,
            "total_yi": round(sum(tot_vals), 2) if tot_vals else None,
        }

    # 若当日仅部分篮子结算、未全覆盖时，day_total 仍记录已计算合计并说明深市覆盖情况
    final_day_total: Dict[str, Optional[float]] = {
        d: (day_totals[d] if day_valid_cnt[d] > 0 else None) for d in window_dates
    }
    settled_days = [v for v in final_day_total.values() if v is not None]
    grand_total = round(sum(settled_days), 2) if settled_days else None

    target_settled_cnt = day_valid_cnt.get(target_date, 0)
    if target_settled_cnt == 0:
        note = f"⚠️ {target_date} 官方 ETF 份额尚未结算，申赎净流入全部标「待结算」，禁止按 0 计。"
    elif target_settled_cnt < len(baskets_cfg):
        note = (
            f"口径：净流入 = Σ(今日份额−昨日份额)×当日均价（上交所/深交所官方披露）；"
            f"{target_date} 已结算 {target_settled_cnt}/{len(baskets_cfg)} 大宽基篮子，未结算标的标「待结算」。"
        )
    else:
        note = "口径：净流入 = Σ(今日份额−昨日份额)×当日均价（上交所/深交所官方披露），按跟踪指数聚合。"

    raw_basket = {
        "date": target_date,
        "start": window_dates[0],
        "days": len(window_dates),
        "dates": window_dates,
        "baskets": baskets_out,
        "day_total": final_day_total,
        "grand_total_yi": grand_total,
        "confirmed_zero_flow": target_settled_cnt > 0,
        "etf_overview": overview_rows,
        "source": "sse_szse_official",
        "note": note,
    }
    return gates.sanitize_etf_flows(raw_basket)


# ---------------------------------------------------------------------------
# 5. 全市场涨跌家数（EastMoney ulist.np/get，附带严格 f124 时间戳校验）
# ---------------------------------------------------------------------------

def _qq_quote_timestamp_cst(sess: requests.Session) -> Optional[datetime.datetime]:
    """从腾讯实时行情接口提取上证指数权威行情时间戳（CST），用于广度多源兜底的 H-1 校验。"""
    r = requests.get(
        "https://qt.gtimg.cn/q=sh000001",
        headers={"User-Agent": UA, "Connection": "close"},
        timeout=8,
    )
    r.raise_for_status()
    txt = r.text.strip()
    parts = txt.split("~")
    if len(parts) <= 30:
        return None
    ts_raw = str(parts[30]).strip()
    if len(ts_raw) >= 14 and ts_raw[:14].isdigit():
        dt_naive = datetime.datetime.strptime(ts_raw[:14], "%Y%m%d%H%M%S")
        return dt_naive.replace(tzinfo=gates.CST)
    return None


def _fetch_cls_breadth(target_date: str, cfg: Dict[str, Any],
                       sess: requests.Session) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """当东财 push2 断连时，用腾讯行情时间戳(H-1 校验) + 财联社全市场涨跌分布兜底。"""
    dt_cst = _qq_quote_timestamp_cst(sess)
    if dt_cst is None:
        return None, "备用广度通道缺少腾讯实时行情时间戳，按 H-1 拒收"
    ts_date = dt_cst.strftime("%Y-%m-%d")
    close_hhmm = cfg.get("market_close_hhmm", "15:05")
    if ts_date != target_date:
        return None, (
            f"H-1 拦截备用广度接口：实时行情时间戳为 {dt_cst.strftime('%Y-%m-%d %H:%M')}，"
            f"与目标基准日 {target_date} 不符。"
        )
    if not gates.is_market_closed_for_date(target_date, dt_cst, close_hhmm):
        return None, (
            f"H-1 拦截备用广度接口：{dt_cst.strftime('%Y-%m-%d %H:%M')} 尚未过收盘线 {close_hhmm}。"
        )
    url = "https://x-quote.cls.cn/quote/index/home?app=CailianpressWeb&os=web&sv=8.4.6"
    js = _get_json(sess, url, timeout=8, retries=1)
    udd = ((js or {}).get("data") or {}).get("up_down_dis") or {}
    up_n = to_int(udd.get("rise_num"), 0)
    dn_n = to_int(udd.get("fall_num"), 0)
    fl_n = to_int(udd.get("flat_num"), 0)
    tot = up_n + dn_n + fl_n
    if tot <= 0:
        return None, "备用广度接口返回总家数为 0"
    up_ratio = round(up_n / tot * 100.0, 2)
    ratio_ud = round(up_n / dn_n, 2) if dn_n > 0 else float(up_n)
    return {
        "date": target_date,
        "up_count": up_n,
        "down_count": dn_n,
        "flat_count": fl_n,
        "total_count": tot,
        "up_ratio": up_ratio,
        "ratio_updown": ratio_ud,
        "source": "cls_updown",
    }, None


def _fetch_qq_rank_breadth(target_date: str, cfg: Dict[str, Any],
                           sess: requests.Session) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """早间盘前（00:00~09:14，如每日08:00定时任务）及东财/财联社清零窗口兜底：
    校验沪深权重个股腾讯收盘时间戳确属 target_date 收盘后，二分检索腾讯全 A 股涨跌幅榜精确统计涨/平/跌家数。
    一旦过 09:15 集合竞价，个股时间戳跳至当日，H-1 闸门立即阻断，绝不把盘中当昨日收盘。
    """
    r_ts = requests.get(
        "https://qt.gtimg.cn/q=sh600519,sz000001",
        headers={"User-Agent": UA, "Connection": "close"},
        timeout=8,
    )
    r_ts.raise_for_status()
    close_hhmm = cfg.get("market_close_hhmm", "15:05")
    verified_dts: List[datetime.datetime] = []
    for ln in r_ts.text.strip().splitlines():
        ps = ln.split("~")
        if len(ps) > 30 and len(ps[30].strip()) >= 14 and ps[30].strip()[:14].isdigit():
            dt_c = datetime.datetime.strptime(ps[30].strip()[:14], "%Y%m%d%H%M%S").replace(tzinfo=gates.CST)
            verified_dts.append(dt_c)
    if len(verified_dts) < 2:
        return None, "腾讯个股行情时间戳缺失，按 H-1 拒收"
    for dt_c in verified_dts:
        if dt_c.strftime("%Y-%m-%d") != target_date:
            return None, (
                f"H-1 拦截广度接口：个股实时行情已切至 {dt_c.strftime('%Y-%m-%d %H:%M')}，"
                f"与目标基准日 {target_date} 不符（严禁将今日盘中广度写入昨日收盘）。"
            )
        if not gates.is_market_closed_for_date(target_date, dt_c, close_hhmm):
            return None, f"H-1 拦截广度接口：{dt_c.strftime('%Y-%m-%d %H:%M')} 尚未过收盘线 {close_hhmm}。"

    def _probe(offset: int) -> Tuple[int, Optional[Dict[str, Any]]]:
        u = (
            "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
            f"?_appver=11.17.0&board_code=aStock&sort_type=priceRatio&direct=down&offset={offset}&count=1"
        )
        js = _get_json(sess, u, timeout=8, retries=1)
        data = (js or {}).get("data") or {}
        rl = data.get("rank_list") or []
        return to_int(data.get("total"), 0), (rl[0] if rl else None)

    tot, first_item = _probe(0)
    if tot <= 0 or not first_item:
        return None, "腾讯全A排行接口返回为空"

    # 1) 二分查找 state == ""（正常交易非停牌）的末尾位置 active_tot（停牌股 state=='S' 排在跌幅榜最末）
    lo, hi = 0, tot
    while lo < hi:
        mid = (lo + hi) // 2
        _, row = _probe(mid)
        if row and str(row.get("state") or "").strip() == "":
            lo = mid + 1
        else:
            hi = mid
    active_tot = lo
    if active_tot <= 0:
        return None, "腾讯全A排行有效交易家数为 0"

    # 2) 二分查找 zdf > 0 的上涨家数 up_n
    lo, hi = 0, active_tot
    while lo < hi:
        mid = (lo + hi) // 2
        _, row = _probe(mid)
        zdf = to_float((row or {}).get("zdf"), 0.0)
        if row and str(row.get("state") or "").strip() == "" and zdf > 0.0:
            lo = mid + 1
        else:
            hi = mid
    up_n = lo

    # 3) 二分查找 zdf >= 0 的非跌家数 ge0_n
    lo, hi = up_n, active_tot
    while lo < hi:
        mid = (lo + hi) // 2
        _, row = _probe(mid)
        zdf = to_float((row or {}).get("zdf"), -1.0)
        if row and str(row.get("state") or "").strip() == "" and zdf >= 0.0:
            lo = mid + 1
        else:
            hi = mid
    ge0_n = lo

    fl_n = max(0, ge0_n - up_n)
    dn_n = max(0, active_tot - ge0_n)
    up_ratio = round(up_n / active_tot * 100.0, 2)
    ratio_ud = round(up_n / dn_n, 2) if dn_n > 0 else float(up_n)
    return {
        "date": target_date,
        "up_count": up_n,
        "down_count": dn_n,
        "flat_count": fl_n,
        "total_count": active_tot,
        "up_ratio": up_ratio,
        "ratio_updown": ratio_ud,
        "source": "qq_rank_astock",
    }, None


def fetch_live_breadth(target_date: str, cfg: Dict[str, Any],
                       sess: Optional[requests.Session] = None) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """拉取全市场涨跌家数，严格执行 H-1 校验（支持东财主源 + 财联社盘后兜底 + 腾讯早间盘前排行兜底）。"""
    sess = sess or _session()
    close_hhmm = cfg.get("market_close_hhmm", "15:05")
    last_warn: Optional[str] = None

    # 通道 1：东财 ulist.np（盘后实时最快；早间 08:50~09:15 会清零并刷新今日时间戳）
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get"
        "?fltt=2&invt=2&secids=1.000001,0.399001,0.899050"
        "&fields=f12,f14,f2,f3,f104,f105,f106,f124"
    )
    try:
        js = _get_json(sess, url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=5, retries=0)
        diffs = ((js or {}).get("data") or {}).get("diff") or []
    except Exception:
        diffs = []

    if diffs:
        ts_list = [to_int(d.get("f124")) for d in diffs if d.get("f124")]
        if ts_list:
            dt_cst = datetime.datetime.fromtimestamp(max(ts_list), tz=datetime.timezone.utc).astimezone(gates.CST)
            ts_date = dt_cst.strftime("%Y-%m-%d")
            up_n = sum(to_int(d.get("f104"), 0) for d in diffs)
            dn_n = sum(to_int(d.get("f105"), 0) for d in diffs)
            fl_n = sum(to_int(d.get("f106"), 0) for d in diffs)
            tot = up_n + dn_n + fl_n
            if ts_date == target_date and gates.is_market_closed_for_date(target_date, dt_cst, close_hhmm) and tot > 0:
                return {
                    "date": target_date,
                    "up_count": up_n,
                    "down_count": dn_n,
                    "flat_count": fl_n,
                    "total_count": tot,
                    "up_ratio": round(up_n / tot * 100.0, 2),
                    "ratio_updown": round(up_n / dn_n, 2) if dn_n > 0 else float(up_n),
                    "source": "em_ulist",
                }, None
            last_warn = f"东财广度接口时间戳 {dt_cst.strftime('%Y-%m-%d %H:%M')} 或总家数({tot})不匹配基准日 {target_date}"

    # 通道 2：腾讯指数时间戳 + 财联社涨跌分布（盘后东财断连兜底）
    try:
        br_cls, warn_cls = _fetch_cls_breadth(target_date, cfg, sess=sess)
        if br_cls:
            return br_cls, None
        last_warn = warn_cls or last_warn
    except Exception as e:
        last_warn = str(e)

    # 通道 3：早间 00:00~09:14 盘前窗口（如每日 08:00 定时任务），用腾讯个股收盘时间戳校验 + 全 A 排行二分统计
    try:
        br_qq, warn_qq = _fetch_qq_rank_breadth(target_date, cfg, sess=sess)
        if br_qq:
            return br_qq, None
        last_warn = warn_qq or last_warn
    except Exception as e:
        last_warn = f"备用全A排行广度异常: {e}"

    return None, (last_warn or "全市场广度三路公开接口均未通过 H-1 校验")


# ---------------------------------------------------------------------------
# 6. 板块位置（规则 1：严格按 <= target_date 历史 K 线切片计算，防盘中污染）
# ---------------------------------------------------------------------------

def is_sector_noise(name: str, cfg: Dict[str, Any]) -> bool:
    if not name:
        return True
    if name in set(cfg.get("sector_noise_exact") or []):
        return True
    return any(kw in name for kw in (cfg.get("sector_noise_keywords") or []))


def _fetch_cls_sector_position(target_date: str, cfg: Dict[str, Any],
                               sess: requests.Session) -> Dict[str, Any]:
    """东财 push2/push2his 断连时，用财联社板块列表 + 板块历史日 K 严格按 <= target_date 切片计算。"""
    candidates: Dict[str, Dict[str, Any]] = {}

    def _pull_cls_list(ptype: str, page: int, way: str = "change") -> List[Dict[str, Any]]:
        url = (
            "https://x-quote.cls.cn/web_quote/plate/plate_list"
            f"?app=CailianpressWeb&os=web&sv=8.4.6&type={ptype}&page={page}&way={way}&reverse=1"
        )
        js = _get_json(sess, url, timeout=8, retries=1)
        return ((js or {}).get("data") or {}).get("plate_data") or []

    try:
        con_all = _pull_cls_list("concept", page=15, way="change")
    except Exception:
        con_all = []
    try:
        con_fund = _pull_cls_list("concept", page=2, way="main_fund_diff")
    except Exception:
        con_fund = []
    try:
        ind_all = _pull_cls_list("industry", page=3, way="change")
    except Exception:
        ind_all = []

    def _add(rows: List[Dict[str, Any]], kind: str, limit_n: int) -> None:
        cnt = 0
        for r in rows:
            name = str(r.get("secu_name") or "").strip()
            code = str(r.get("secu_code") or "").strip()
            if not code or is_sector_noise(name, cfg):
                continue
            if code not in candidates:
                fs = r.get("first_stock") or {}
                candidates[code] = {
                    "code": code,
                    "name": name,
                    "kind": kind,
                    "leader": str(fs.get("secu_name") or ""),
                }
            cnt += 1
            if cnt >= limit_n:
                break

    _add(con_all, "concept", 7)
    _add(list(reversed(con_all)), "concept", 7)
    _add(con_fund, "concept", 6)
    _add(ind_all, "industry", 6)
    _add(list(reversed(ind_all)), "industry", 2)

    v3_cfg = cfg.get("v3_strategy") or {}
    max_chg5 = float(v3_cfg.get("rule1_max_chg5_pct", 8.0))
    max_bias5 = float(v3_cfg.get("rule1_max_ma5_bias_pct", 5.0))
    high_kill: List[Dict[str, Any]] = []
    low_start: List[Dict[str, Any]] = []
    overextended_rebound: List[Dict[str, Any]] = []
    industry_top: List[Dict[str, Any]] = []

    for code, meta in list(candidates.items())[:24]:
        time.sleep(0.06)
        try:
            url_k = (
                "https://x-quote.cls.cn/quote/stock/kline"
                f"?app=CailianpressWeb&os=web&sv=8.4.6&secu_code={code}&type=fd1&limit=35"
            )
            js_k = _get_json(sess, url_k, timeout=8, retries=1)
            raw_bars = (js_k or {}).get("data") or []
        except Exception:
            continue
        bars: List[Dict[str, Any]] = []
        for rb in raw_bars:
            ds = str(rb.get("date") or "")
            d_iso = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}" if len(ds) == 8 else ds[:10]
            if len(d_iso) != 10 or d_iso > target_date:
                continue
            bars.append({
                "date": d_iso,
                "open": to_float(rb.get("open_px")),
                "close": to_float(rb.get("close_px")),
                "high": to_float(rb.get("high_px")),
                "low": to_float(rb.get("low_px")),
                "volume": to_float(rb.get("business_amount"), 0.0),
                "amount": to_float(rb.get("business_balance"), 0.0),
            })
        bars = normalize_kline_bars(bars)
        if len(bars) < 21 or bars[-1]["date"] != target_date:
            continue
        c_now, c_prev, c_5, c_20 = bars[-1]["close"], bars[-2]["close"], bars[-6]["close"], bars[-21]["close"]
        if min(c_now, c_prev, c_5, c_20) <= 0:
            continue
        chg1 = round((c_now / c_prev - 1.0) * 100.0, 2)
        chg5 = round((c_now / c_5 - 1.0) * 100.0, 2)
        chg20 = round((c_now / c_20 - 1.0) * 100.0, 2)
        hi20 = max(b["high"] for b in bars[-20:])
        dd20 = round((c_now / hi20 - 1.0) * 100.0, 2) if hi20 > 0 else 0.0
        ma5_px = sum(b["close"] for b in bars[-5:]) / 5.0
        bias5 = round((c_now / ma5_px - 1.0) * 100.0, 2) if ma5_px > 0 else 0.0
        amt5 = sum(b["amount"] for b in bars[-5:]) / 5.0
        amt20 = sum(b["amount"] for b in bars[-20:]) / 20.0
        vol_r = round(amt5 / amt20, 2) if amt20 > 0 else 1.0

        row = {
            "code": code, "name": meta["name"], "kind": meta["kind"], "leader": meta["leader"],
            "chg1": chg1, "chg5": chg5, "chg20": chg20, "drawdown20": dd20,
            "bias5": bias5, "vol_ratio_5_20": vol_r,
        }
        if meta["kind"] == "industry":
            industry_top.append(row)
        if meta["kind"] == "concept":
            if chg20 > 15.0 and dd20 < -8.0 and chg1 < 0:
                high_kill.append(dict(row, flag="🚫 高位杀跌"))
            elif chg20 > 10.0 and chg5 < -3.0 and chg1 < 0:
                high_kill.append(dict(row, flag="⚠️ 高位回落"))
            elif chg20 < 5.0 and 0.0 < chg5 <= max_chg5 and chg1 >= -1.0 and vol_r >= 1.0 and bias5 <= max_bias5:
                low_start.append(dict(row, flag="👀 可关注", level="低位启动"))
            elif chg20 < 5.0 and chg5 > max_chg5:
                overextended_rebound.append(dict(row, flag="⚡ 超跌急拉(勿追高)", level="短线超买"))
            elif -5.0 <= chg20 < 8.0 and 0.0 < chg5 <= max_chg5 and chg1 >= 0:
                low_start.append(dict(row, flag="👀 观察", level="低位回暖"))

    high_kill.sort(key=lambda x: (x["chg1"], -x["chg20"]))
    low_start.sort(key=lambda x: (0 if x.get("flag") == "👀 可关注" else 1, -x["chg5"], x["chg20"]))
    overextended_rebound.sort(key=lambda x: -x["chg5"])
    industry_top.sort(key=lambda x: -x["chg1"])
    return {
        "date": target_date,
        "high_kill": high_kill[:8],
        "low_start": low_start[:8],
        "overextended_rebound": overextended_rebound[:6],
        "industry_top": industry_top[:8],
        "source": "cls_sector_kline_sliced",
        "note": f"基于 {target_date} 收盘切片的板块 K 线自算 20D/5D/1D 位置（财联社备用源，含 5日≤{max_chg5:.0f}% 防追高护栏）",
    }


def fetch_sector_position(target_date: str, cfg: Dict[str, Any],
                          sess: Optional[requests.Session] = None) -> Dict[str, Any]:
    sess = sess or _session()
    hdrs = {"Referer": "https://quote.eastmoney.com/"}

    def _list(fs: str, fid: str, po: int, pz: int = 35) -> List[Dict[str, Any]]:
        url = (
            "https://push2.eastmoney.com/api/qt/clist/get"
            f"?pn=1&pz={pz}&po={po}&np=1&fltt=2&invt=2&fid={fid}&fs={fs}"
            "&fields=f12,f14,f3,f62,f104,f105,f128"
        )
        js = _get_json(sess, url, headers=hdrs, timeout=5, retries=0)
        return ((js or {}).get("data") or {}).get("diff") or []

    candidates: Dict[str, Dict[str, Any]] = {}
    em_alive = True
    for fs, kind in (("m:90+t:3", "concept"), ("m:90+t:2", "industry")):
        if not em_alive:
            break
        for fid, po in (("f3", 0), ("f3", 1), ("f62", 1)):
            try:
                rows = _list(fs, fid, po, pz=30)
            except Exception:
                if not candidates:
                    em_alive = False
                    break
                continue
            for r in rows:
                name = str(r.get("f14") or "").strip()
                code = str(r.get("f12") or "").strip()
                if not code or is_sector_noise(name, cfg):
                    continue
                if code not in candidates:
                    candidates[code] = {
                        "code": code,
                        "name": name,
                        "kind": kind,
                        "leader": str(r.get("f128") or ""),
                    }

    if not candidates:
        return _fetch_cls_sector_position(target_date, cfg, sess=sess)

    # 用板块历史 K 线按 <= target_date 切片自算 1日/5日/20日涨幅与距20日高点回撤（完全隔离今日盘中）
    v3_cfg = cfg.get("v3_strategy") or {}
    max_chg5 = float(v3_cfg.get("rule1_max_chg5_pct", 8.0))
    max_bias5 = float(v3_cfg.get("rule1_max_ma5_bias_pct", 5.0))
    high_kill: List[Dict[str, Any]] = []
    low_start: List[Dict[str, Any]] = []
    overextended_rebound: List[Dict[str, Any]] = []
    industry_top: List[Dict[str, Any]] = []

    fail_streak = 0
    for code, meta in list(candidates.items())[:18]:
        time.sleep(0.12)
        try:
            bars = fetch_kline_series(f"90.{code}", lmt=35, fqt=1, sess=sess)
            fail_streak = 0
        except Exception:
            fail_streak += 1
            if fail_streak >= 2 and not high_kill and not low_start and not industry_top:
                return _fetch_cls_sector_position(target_date, cfg, sess=sess)
            continue
        bars = [b for b in bars if b["date"] <= target_date]
        if len(bars) < 21 or bars[-1]["date"] != target_date:
            continue
        c_now = bars[-1]["close"]
        c_prev = bars[-2]["close"]
        c_5 = bars[-6]["close"]
        c_20 = bars[-21]["close"]
        if min(c_now, c_prev, c_5, c_20) <= 0:
            continue
        chg1 = round((c_now / c_prev - 1.0) * 100.0, 2)
        chg5 = round((c_now / c_5 - 1.0) * 100.0, 2)
        chg20 = round((c_now / c_20 - 1.0) * 100.0, 2)
        hi20 = max(b["high"] for b in bars[-20:])
        dd20 = round((c_now / hi20 - 1.0) * 100.0, 2) if hi20 > 0 else 0.0
        ma5_px = sum(b["close"] for b in bars[-5:]) / 5.0
        bias5 = round((c_now / ma5_px - 1.0) * 100.0, 2) if ma5_px > 0 else 0.0
        amt5 = sum(b["amount"] for b in bars[-5:]) / 5.0
        amt20 = sum(b["amount"] for b in bars[-20:]) / 20.0
        vol_r = round(amt5 / amt20, 2) if amt20 > 0 else 1.0

        row = {
            "code": code,
            "name": meta["name"],
            "kind": meta["kind"],
            "leader": meta["leader"],
            "chg1": chg1,
            "chg5": chg5,
            "chg20": chg20,
            "drawdown20": dd20,
            "bias5": bias5,
            "vol_ratio_5_20": vol_r,
        }
        if meta["kind"] == "industry":
            industry_top.append(row)

        if meta["kind"] == "concept":
            if chg20 > 15.0 and dd20 < -8.0 and chg1 < 0:
                row_hk = dict(row, flag="🚫 高位杀跌")
                high_kill.append(row_hk)
            elif chg20 > 10.0 and chg5 < -3.0 and chg1 < 0:
                row_hk = dict(row, flag="⚠️ 高位回落")
                high_kill.append(row_hk)
            elif chg20 < 5.0 and 0.0 < chg5 <= max_chg5 and chg1 >= -1.0 and vol_r >= 1.0 and bias5 <= max_bias5:
                row_ls = dict(row, flag="👀 可关注", level="低位启动")
                low_start.append(row_ls)
            elif chg20 < 5.0 and chg5 > max_chg5:
                overextended_rebound.append(dict(row, flag="⚡ 超跌急拉(勿追高)", level="短线超买"))
            elif -5.0 <= chg20 < 8.0 and 0.0 < chg5 <= max_chg5 and chg1 >= 0:
                row_ls = dict(row, flag="👀 观察", level="低位回暖")
                low_start.append(row_ls)

    high_kill.sort(key=lambda x: (x["chg1"], -x["chg20"]))
    low_start.sort(key=lambda x: (0 if x.get("flag") == "👀 可关注" else 1, -x["chg5"], x["chg20"]))
    overextended_rebound.sort(key=lambda x: -x["chg5"])
    industry_top.sort(key=lambda x: -x["chg1"])

    return {
        "date": target_date,
        "high_kill": high_kill[:8],
        "low_start": low_start[:8],
        "overextended_rebound": overextended_rebound[:6],
        "industry_top": industry_top[:8],
        "source": "em_sector_kline_sliced",
        "note": f"基于 {target_date} 收盘切片的板块 K 线自算 20D/5D/1D 位置（含 5日≤{max_chg5:.0f}% 防追高护栏）",
    }


# ---------------------------------------------------------------------------
# 7. 腾讯 ETF 1 分钟分时拉锯（规则 3）
# ---------------------------------------------------------------------------

def fetch_intraday_etf(code: str, target_date: str,
                       sess: Optional[requests.Session] = None) -> Optional[Dict[str, Any]]:
    sess = sess or _session()
    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={code}"
    js = _get_json(sess, url, timeout=10)
    node = ((js or {}).get("data") or {}).get(code) or {}
    dblock = node.get("data") or {}
    actual_compact = str(dblock.get("date") or "")
    actual_date = (
        f"{actual_compact[:4]}-{actual_compact[4:6]}-{actual_compact[6:8]}"
        if len(actual_compact) == 8 else None
    )
    if actual_date != target_date:
        return None
    raw_lines = dblock.get("data") or []
    prices: List[float] = []
    for ln in raw_lines:
        parts = str(ln).split()
        if len(parts) >= 2:
            p = to_float(parts[1])
            if p is not None and p > 0:
                prices.append(p)
    if len(prices) < 20:
        return None

    hi, lo = max(prices), min(prices)
    band = hi - lo
    if band <= 0:
        return {"code": code, "date": actual_date, "cross": 0, "close_pos": 50.0, "amplitude": 0.0,
                "bars_count": len(prices), "source": "qq_minute"}

    mid = (hi + lo) / 2.0
    half = band * 0.20
    cross = 0
    side = 0
    for p in prices:
        s = 1 if p > mid + half else (-1 if p < mid - half else 0)
        if s != 0 and side != 0 and s != side:
            cross += 1
        if s != 0:
            side = s
    close_pos = round((prices[-1] - lo) / band * 100.0, 1)
    amplitude = round(band / mid * 100.0, 2) if mid else 0.0
    return {
        "code": code,
        "date": actual_date,
        "cross": cross,
        "close_pos": close_pos,
        "amplitude": amplitude,
        "bars_count": len(prices),
        "source": "qq_minute",
    }


# ---------------------------------------------------------------------------
# 8. 全球与市场 7x24 快讯（EastMoney LITE）
# ---------------------------------------------------------------------------

def _classify_region(text: str) -> str:
    if any(k in text for k in ("美股", "纳斯达克", "道指", "标普", "美联储", "英伟达", "特斯拉", "华尔街")):
        return "美股"
    if any(k in text for k in ("日本", "日经", "韩国", "港股", "恒生", "亚太", "台湾", "日本央行")):
        return "亚太"
    if any(k in text for k in ("欧洲", "欧股", "欧洲央行", "英央行", "原油", "黄金", "关税", "全球", "高盛", "摩根")):
        return "全球"
    return "国内宏观"


def fetch_global_news(target_date: str, topk: int = 8,
                      sess: Optional[requests.Session] = None) -> Dict[str, Any]:
    sess = sess or _session()
    next_day = (datetime.datetime.strptime(target_date, "%Y-%m-%d").date() + datetime.timedelta(days=1)).isoformat()
    win_start = f"{target_date} 15:00"
    win_end = f"{next_day} 09:00"

    raw_items: List[Dict[str, Any]] = []
    sort_end = ""
    for _ in range(5):
        url = (
            "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
            f"?client=web&biz=web_724&fastColumn=102&sortEnd={sort_end}&pageSize=50&req_trace=1"
        )
        js = _get_json(sess, url, headers={"Referer": "https://kuaixun.eastmoney.com/"}, timeout=10)
        data = (js or {}).get("data") or {}
        batch = data.get("fastNewsList") or []
        if not batch:
            break
        raw_items.extend(batch)
        sort_end = str(data.get("sortEnd") or "")
        oldest_t = str(batch[-1].get("showTime") or "")[:16]
        if not sort_end or (oldest_t and oldest_t <= win_start):
            break

    in_win = [r for r in raw_items if target_date <= str(r.get("showTime") or "")[:10] <= next_day and str(r.get("showTime") or "")[:16] <= win_end]
    pool = in_win if in_win else raw_items
    stale_fallback = bool(not in_win and raw_items)

    items: List[Dict[str, Any]] = []
    seen = set()
    def _news_rank(item: Dict[str, Any]) -> int:
        txt = str(item.get("title") or item.get("summary") or "")
        if any(k in txt for k in (
            "国常会", "国务院常务会议", "政治局", "央行", "证监会", "财政部", "降准", "降息",
            "收盘播报", "沪指", "创业板指", "科创50", "港股收盘", "恒指", "恒生科技",
            "美股", "纳斯达克", "道指", "标普", "美联储", "欧股", "日本央行", "原油", "黄金",
        )):
            return 0
        if any(k in txt for k in ("子公司", "批准文号", "注册证", "互动平台", "框架协议", "中标", "减持", "质押")):
            return 2
        return 1

    sorted_raw = sorted(pool, key=_news_rank)
    for r in sorted_raw:
        title = str(r.get("title") or r.get("summary") or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        show_t = str(r.get("showTime") or "")[:16]
        items.append({
            "title": title[:88] + ("…" if len(title) > 88 else ""),
            "src": "东方财富7x24",
            "region": _classify_region(title),
            "date": show_t or target_date,
            "impact": "未评分",
            "tone": None,
            "tone_short": "-",
            "global_relevance": "未评分",
        })
        if len(items) >= topk:
            break
    note = (
        f"⚠️ 公开快讯接口仅保留最近滚存（以下条目非 {target_date} 历史当日，仅供参考）"
        if stale_fallback
        else "⚠️ LITE 模式 · 隔夜/盘前要闻，方向与影响力未评分 · 仅供参考"
    )
    return {
        "mode": "LITE",
        "date": target_date,
        "source": "em_fastnews_7x24",
        "items": items,
        "note": note,
    }


# ---------------------------------------------------------------------------
# 8.5 v3.1 机构级扩展：ERP 估值锚 / 早盘隔夜外盘风控灯 / 12 大行业 ETF 板块雷达
# ---------------------------------------------------------------------------

def fetch_erp_valuation(target_date: str, sess: Optional[requests.Session] = None) -> Optional[Dict[str, Any]]:
    """计算沪深300股权风险溢价 ERP = 100/PE_TTM - 中国10Y国债收益率，并动态计算近5年分位与近6年同区间3M/6M/12M历史胜率。"""
    sess = sess or _session()
    end_dt = datetime.datetime.strptime(target_date, "%Y-%m-%d").date()
    start_dt = end_dt - datetime.timedelta(days=2250)
    try:
        u_pe = (
            "https://www.csindex.com.cn/csindex-home/perf/index-perf"
            f"?indexCode=000300&startDate={start_dt.strftime('%Y%m%d')}&endDate={end_dt.strftime('%Y%m%d')}"
        )
        pe_rows = (_get_json(sess, u_pe, headers={"Referer": "https://www.csindex.com.cn/"}, timeout=15, retries=1) or {}).get("data") or []
    except Exception:
        pe_rows = []

    bd_rows: List[Dict[str, Any]] = []
    for pg in range(1, 5):
        try:
            u_bd = (
                "https://datacenter-web.eastmoney.com/api/data/v1/get"
                f"?reportName=RPTA_WEB_TREASURYYIELD&columns=SOLAR_DATE,EMM00166466,EMG00001310"
                f"&pageSize=500&pageNumber={pg}&sortColumns=SOLAR_DATE&sortTypes=-1"
            )
            chunk = ((_get_json(sess, u_bd, headers={"Referer": "https://data.eastmoney.com/"}, timeout=12, retries=1) or {}).get("result") or {}).get("data") or []
            if not chunk:
                break
            bd_rows.extend(chunk)
        except Exception:
            break

    cgb_map: Dict[str, float] = {}
    us10y_latest: Optional[float] = None
    for x in bd_rows:
        dt = str(x.get("SOLAR_DATE") or "")[:10]
        if not dt or dt > target_date:
            continue
        cn_y = to_float(x.get("EMM00166466"))
        us_y = to_float(x.get("EMG00001310"))
        if cn_y is not None and dt not in cgb_map:
            cgb_map[dt] = cn_y
        if us10y_latest is None and us_y is not None:
            us10y_latest = us_y

    series: List[Tuple[str, float, float, float, float]] = []
    for r in pe_rows:
        td = str(r.get("tradeDate") or "").strip()
        d_iso = f"{td[:4]}-{td[4:6]}-{td[6:8]}" if len(td) == 8 else td[:10]
        px = to_float(r.get("close"))
        pe = to_float(r.get("peg"))
        if d_iso <= target_date and d_iso in cgb_map and px and px > 0 and pe and pe > 0:
            erp = (100.0 / pe) - cgb_map[d_iso]
            series.append((d_iso, px, pe, cgb_map[d_iso], erp))
    if not series:
        return None
    series.sort(key=lambda x: x[0])
    last_d, cur_px, cur_pe, cur_cgb, cur_erp = series[-1]

    # 近5年（约1200交易日）分位
    win_5y = series[-1200:]
    erps_5y = [x[4] for x in win_5y]
    pes_5y = [x[2] for x in win_5y]
    rank_5y = round(100.0 * sum(1 for v in erps_5y if v <= cur_erp) / len(erps_5y), 1)
    pe_rank_5y = round(100.0 * sum(1 for v in pes_5y if v <= cur_pe) / len(pes_5y), 1)

    if rank_5y >= 75.0:
        zone, tone = "历史低估区（估值有安全垫）", "good"
    elif rank_5y <= 25.0:
        zone, tone = "估值偏贵区（收紧权益上限）", "danger"
    elif rank_5y >= 55.0:
        zone, tone = "中性偏低（估值友好）", "info"
    else:
        zone, tone = "中性合理区", "mute"

    # 当前绝对 ERP 所属实证分段 & 动态计算近6年该分段 3M / 6M / 12M 历史胜率与收益
    buckets = [
        (0.0, 4.5, "<4.5%偏贵"),
        (4.5, 5.5, "4.5–5.5%中性"),
        (5.5, 6.5, "5.5–6.5%友好"),
        (6.5, 99.0, "≥6.5%高赔率"),
    ]
    b_lo, b_hi, b_lbl = buckets[-1]
    for lo, hi, lbl in buckets:
        if lo <= cur_erp < hi:
            b_lo, b_hi, b_lbl = lo, hi, lbl
            break

    history_stats: Dict[str, Any] = {}
    n_ser = len(series)
    for h_days, h_key in ((60, "3m"), (120, "6m"), (250, "12m")):
        sub_rets: List[float] = []
        if n_ser > h_days + 20:
            for i in range(n_ser - h_days):
                e_i = series[i][4]
                if b_lo <= e_i < b_hi:
                    sub_rets.append((series[i + h_days][1] / series[i][1] - 1.0) * 100.0)
        if sub_rets:
            sr_sorted = sorted(sub_rets)
            med = sr_sorted[len(sr_sorted) // 2]
            history_stats[h_key] = {
                "n_obs": len(sub_rets),
                "win_rate_pct": round(100.0 * sum(1 for v in sub_rets if v > 0) / len(sub_rets), 1),
                "mean_ret_pct": round(sum(sub_rets) / len(sub_rets), 2),
                "median_ret_pct": round(med, 2),
            }

    # 沪深300 自身中长期均线、回撤与波动状态
    pxs = [x[1] for x in series]
    ma60 = sum(pxs[-60:]) / min(60, len(pxs))
    ma120 = sum(pxs[-120:]) / min(120, len(pxs))
    ma250 = sum(pxs[-250:]) / min(250, len(pxs))
    hi250 = max(pxs[-250:])
    rets60 = [pxs[i] / pxs[i - 1] - 1.0 for i in range(max(1, len(pxs) - 60), len(pxs))]
    if len(rets60) >= 20:
        mu_r = sum(rets60) / len(rets60)
        vol60 = ((sum((r - mu_r) ** 2 for r in rets60) / len(rets60)) ** 0.5) * (252.0 ** 0.5) * 100.0
    else:
        vol60 = 18.0
    hs300_stats = {
        "close": round(cur_px, 2),
        "ma60_bias": round((cur_px / ma60 - 1.0) * 100.0, 2),
        "ma120_bias": round((cur_px / ma120 - 1.0) * 100.0, 2),
        "ma250_bias": round((cur_px / ma250 - 1.0) * 100.0, 2),
        "dd250": round((cur_px / hi250 - 1.0) * 100.0, 2) if hi250 > 0 else 0.0,
        "vol60": round(vol60, 1),
    }

    return {
        "date": last_d,
        "pe_hs300": round(cur_pe, 2),
        "pe_rank_5y": pe_rank_5y,
        "cgb10y_pct": round(cur_cgb, 2),
        "us10y_pct": round(us10y_latest, 2) if us10y_latest is not None else None,
        "erp_pct": round(cur_erp, 2),
        "rank_5y": rank_5y,
        "samples": len(win_5y),
        "samples_total": n_ser,
        "erp_bucket_label": b_lbl,
        "history_stats": history_stats,
        "hs300_stats": hs300_stats,
        "zone": zone,
        "tone": tone,
        "source": "csindex_000300_and_chinabond",
    }


def fetch_overnight_macro(sess: Optional[requests.Session] = None,
                          us10y_pct: Optional[float] = None) -> Dict[str, Any]:
    """早 8 点隔夜外盘与跨市场风控灯（纳指100/标普500/英伟达/中概金龙/恒生科技/A50/离岸人民币）。"""
    sess = sess or _session()
    items: List[Dict[str, Any]] = []
    pct_map: Dict[str, float] = {}

    try:
        r_qq = requests.get(
            "https://qt.gtimg.cn/q=usNDX,usINX,usHXC,hkHSTECH,usNVDA",
            headers={"User-Agent": UA, "Connection": "close"},
            timeout=8,
        )
        r_qq.raise_for_status()
        label_map = {
            ".NDX": ("纳指100", "us_ndx"),
            ".INX": ("标普500", "us_spx"),
            ".HXC": ("中概金龙", "us_hxc"),
            "HSTECH": ("恒生科技", "hk_hstech"),
            "NVDA.OQ": ("英伟达", "us_nvda"),
        }
        for ln in r_qq.text.strip().splitlines():
            ps = ln.split("~")
            if len(ps) > 32:
                code_raw = ps[2].strip()
                if code_raw in label_map:
                    nm, k = label_map[code_raw]
                    px = to_float(ps[3])
                    pct = to_float(ps[32])
                    if px is not None and pct is not None:
                        items.append({"key": k, "name": nm, "price": round(px, 2), "pct": round(pct, 2)})
                        pct_map[k] = pct
    except Exception:
        pass

    try:
        r_sn = requests.get(
            "https://hq.sinajs.cn/list=fx_susdcnh,hf_CHA50CFD",
            headers={"User-Agent": UA, "Referer": "https://finance.sina.com.cn/", "Connection": "close"},
            timeout=8,
        )
        r_sn.raise_for_status()
        for ln in r_sn.text.strip().splitlines():
            if "hq_str_hf_CHA50CFD" in ln and '"' in ln:
                body = ln.split('"', 2)[1].split(",")
                if len(body) > 7:
                    cur_p = to_float(body[0])
                    prev_p = to_float(body[7])
                    if cur_p and prev_p and prev_p > 0:
                        pct = round((cur_p / prev_p - 1.0) * 100.0, 2)
                        items.insert(0, {"key": "a50", "name": "富时A50", "price": round(cur_p, 1), "pct": pct})
                        pct_map["a50"] = pct
            elif "hq_str_fx_susdcnh" in ln and '"' in ln:
                body = ln.split('"', 2)[1].split(",")
                if len(body) > 10:
                    cur_fx = to_float(body[1])
                    prev_fx = to_float(body[3])
                    if cur_fx and prev_fx and prev_fx > 0:
                        pct = round((cur_fx / prev_fx - 1.0) * 100.0, 2)
                        items.append({"key": "usdcnh", "name": "离岸人民币", "price": round(cur_fx, 4), "pct": pct})
                        pct_map["usdcnh"] = pct
    except Exception:
        pass

    # 综合隔夜风险评分（以中国资产定价权重最高：A50 35% + 金龙 30% + 纳指 20% + 英伟达 15%，人民币大贬扣分）
    score_num, w_sum = 0.0, 0.0
    for k, wt in (("a50", 0.35), ("us_hxc", 0.30), ("us_ndx", 0.20), ("us_nvda", 0.15)):
        if k in pct_map:
            score_num += pct_map[k] * wt
            w_sum += wt
    comp_pct = round(score_num / w_sum, 2) if w_sum > 0 else 0.0
    fx_shock = pct_map.get("usdcnh", 0.0) >= 0.45  # 人民币单日急贬 >= 0.45%
    a50_drop = pct_map.get("a50", 0.0) <= -1.2
    hxc_drop = pct_map.get("us_hxc", 0.0) <= -2.5

    if a50_drop or hxc_drop or comp_pct <= -1.2 or fx_shock:
        light, tone, summary = "🔴 隔夜偏空预警", "danger", "外盘/汇率承压，防早盘低开波动，切忌开盘急抄底"
    elif comp_pct >= 1.0 and pct_map.get("a50", 0.0) >= 0.3:
        light, tone, summary = "🟢 隔夜情绪偏暖", "good", "外盘科技与中概偏强，利好开盘情绪，注意高开不追高"
    else:
        light, tone, summary = "⚪ 隔夜整体平稳", "info", "外盘波动温和，今日定价以内盘量能与结构为主"

    return {
        "captured_at": gates.now_cst().strftime("%Y-%m-%d %H:%M"),
        "light": light,
        "tone": tone,
        "composite_pct": comp_pct,
        "us10y_pct": us10y_pct,
        "summary": summary,
        "items": items,
    }


def fetch_sector_etf_radar(target_date: str, cfg: Dict[str, Any],
                           kline_cache: Dict[str, List[Dict[str, Any]]],
                           sess: Optional[requests.Session] = None) -> Dict[str, Any]:
    """v3.1 实证调优 12 大主流行业 ETF 板块雷达（IC=+0.125 动量趋势量能模型 + 拥挤度风险灯 + ATR移动止盈位）。"""
    from xzd.engine import indicators as ind
    sess = sess or _session()
    sec_list = cfg.get("sector_etfs") or []
    v3_cfg = cfg.get("v3_strategy") or {}
    atr_mult = float(v3_cfg.get("atr_trailing_mult", 1.8))
    max_chg5 = float(v3_cfg.get("rule1_max_chg5_pct", 8.0))

    bars_by_k: Dict[str, List[Dict[str, Any]]] = {}
    meta_by_k: Dict[str, Dict[str, Any]] = {}
    for item in sec_list:
        key = item["key"]
        meta_by_k[key] = item
        try:
            bars = fetch_kline_series(item["secid"], lmt=260, fqt=1, sess=sess)
            bars = gates.filter_bars_for_close(bars, target_date, close_hhmm=cfg.get("market_close_hhmm", "15:05"))
            if bars:
                kline_cache[key] = bars
                bars_by_k[key] = bars
        except Exception:
            cached = [b for b in (kline_cache.get(key) or []) if b["date"] <= target_date]
            if cached:
                bars_by_k[key] = cached

    # 按公共日期计算 12 大行业成交额占比（真实行业拥挤度分位）
    valid_keys = [k for k, b in bars_by_k.items() if len(b) >= 30 and b[-1]["date"] == target_date]
    if len(valid_keys) < 4:
        return {"date": target_date, "unavailable": True, "rows": [], "strong_leaders": [], "low_start": [], "avoid": []}

    amt_maps = {k: {b["date"]: (b.get("amount") or 0.0) for b in bars_by_k[k]} for k in valid_keys}
    common_dates = sorted(set.intersection(*(set(m.keys()) for m in amt_maps.values())))
    shares_hist: Dict[str, List[float]] = {k: [] for k in valid_keys}
    for d in common_dates[-140:]:
        tot = sum(amt_maps[k][d] for k in valid_keys) or 1.0
        for k in valid_keys:
            shares_hist[k].append(amt_maps[k][d] / tot)

    raw_rows: List[Dict[str, Any]] = []
    for k in valid_keys:
        bars = bars_by_k[k]
        c0 = bars[-1]["close"]
        c1 = bars[-2]["close"]
        c5 = bars[-6]["close"]
        c20 = bars[-21]["close"]
        if min(c0, c1, c5, c20) <= 0:
            continue
        chg1 = round((c0 / c1 - 1.0) * 100.0, 2)
        chg5 = round((c0 / c5 - 1.0) * 100.0, 2)
        chg20 = round((c0 / c20 - 1.0) * 100.0, 2)
        ma20 = sum(b["close"] for b in bars[-20:]) / 20.0
        ma20_bias = round((c0 / ma20 - 1.0) * 100.0, 2) if ma20 > 0 else 0.0
        hi20 = max(b["high"] for b in bars[-20:])
        dd20 = round((c0 / hi20 - 1.0) * 100.0, 2) if hi20 > 0 else 0.0
        a5 = sum(b["amount"] for b in bars[-5:]) / 5.0
        a20 = sum(b["amount"] for b in bars[-20:]) / 20.0
        vol_r = round(a5 / a20, 2) if a20 > 0 else 1.0

        sh_arr = shares_hist[k]
        if len(sh_arr) >= 20:
            sh_now = sum(sh_arr[-3:]) / 3.0
            crowd_rk = round(100.0 * sum(1 for v in sh_arr[:-1] if v <= sh_now) / max(1, len(sh_arr) - 1), 1)
            crowd_share_pct = round(sh_now * 100.0, 1)
        else:
            crowd_rk, crowd_share_pct = 50.0, 0.0

        atr_obj = ind.compute_atr(bars, 14, trailing_mult=atr_mult) or {}
        closes = [b["close"] for b in bars]
        chg60 = round((c0 / closes[-61] - 1.0) * 100.0, 2) if len(closes) >= 61 and closes[-61] > 0 else None
        chg120 = round((c0 / closes[-121] - 1.0) * 100.0, 2) if len(closes) >= 121 and closes[-121] > 0 else None
        chg240 = round((c0 / closes[-241] - 1.0) * 100.0, 2) if len(closes) >= 241 and closes[-241] > 0 else None
        ma60_px = sum(closes[-60:]) / 60.0 if len(closes) >= 60 else None
        ma120_px = sum(closes[-120:]) / 120.0 if len(closes) >= 120 else None
        ma60_bias = round((c0 / ma60_px - 1.0) * 100.0, 2) if ma60_px and ma60_px > 0 else None
        ma120_bias = round((c0 / ma120_px - 1.0) * 100.0, 2) if ma120_px and ma120_px > 0 else None
        r60 = [closes[i] / closes[i - 1] - 1.0 for i in range(max(1, len(closes) - 60), len(closes)) if closes[i - 1] > 0]
        if len(r60) >= 20:
            mu60 = sum(r60) / len(r60)
            vol60 = round(((sum((x - mu60) ** 2 for x in r60) / len(r60)) ** 0.5) * (252.0 ** 0.5) * 100.0, 1)
        else:
            vol60 = None
        raw_rows.append({
            "code": k[2:],
            "key": k,
            "name": meta_by_k[k]["name"],
            "close": round(c0, 3),
            "chg1": chg1,
            "chg5": chg5,
            "chg20": chg20,
            "chg60": chg60,
            "chg120": chg120,
            "chg240": chg240,
            "ma20_bias": ma20_bias,
            "ma60_bias": ma60_bias,
            "ma120_bias": ma120_bias,
            "vol60": vol60,
            "dd20": dd20,
            "vol_ratio": vol_r,
            "crowd_rank": crowd_rk,
            "crowd_share_pct": crowd_share_pct,
            "trailing_stop_pct": atr_obj.get("trailing_stop_pct", 6.0),
        })

    # 截面标准化打分（严格采用 2024~2026 实证 IC=+0.125 最优组合：45% mom20 + 35% ma20_bias + 20% vol_ratio）
    def _zscores(vals: List[float]) -> List[float]:
        mu = sum(vals) / len(vals)
        var = sum((v - mu) ** 2 for v in vals) / max(1, len(vals))
        sd = var ** 0.5
        return [((v - mu) / sd) if sd > 1e-9 else 0.0 for v in vals]

    z_m20 = _zscores([r["chg20"] for r in raw_rows])
    z_t20 = _zscores([r["ma20_bias"] for r in raw_rows])
    z_vr = _zscores([r["vol_ratio"] for r in raw_rows])
    for idx, r in enumerate(raw_rows):
        raw_s = 0.45 * z_m20[idx] + 0.35 * z_t20[idx] + 0.20 * z_vr[idx]
        r["score"] = round(ind.clamp(50.0 + raw_s * 18.0, 5.0, 98.0), 1)

    raw_rows.sort(key=lambda x: -x["score"])

    strong_leaders: List[Dict[str, Any]] = []
    low_start: List[Dict[str, Any]] = []
    avoid: List[Dict[str, Any]] = []

    for r in raw_rows:
        # 1) 高危回避判定（高位杀跌 / 极端拥挤滞涨 / 5日超涨急拉）
        if (r["chg20"] > 12.0 and r["dd20"] < -6.0 and r["chg1"] < 0):
            r["bucket"] = "avoid"
            r["tag"] = "🚫 高位杀跌"
            r["hint"] = f"20日{r['chg20']:+.1f}%后回撤{r['dd20']:.1f}%，严禁抄底"
            avoid.append(r)
        elif (r["crowd_rank"] >= 90.0 and r["chg1"] <= 0):
            r["bucket"] = "avoid"
            r["tag"] = "⚠️ 极端拥挤"
            r["hint"] = f"成交占比分位{r['crowd_rank']:.0f}%且走弱，防踩踏"
            avoid.append(r)
        elif r["chg5"] > max_chg5 + 2.0:
            r["bucket"] = "avoid"
            r["tag"] = "⚡ 短线过热"
            r["hint"] = f"5日已涨{r['chg5']:+.1f}%，等回踩不追高"
            avoid.append(r)
        # 2) 低位刚启动（符合第1条 + 5D护栏 + 非拥挤）
        elif (-12.0 <= r["chg20"] <= 6.0 and 0.0 < r["chg5"] <= max_chg5 and r["vol_ratio"] >= 0.95 and r["crowd_rank"] < 85.0):
            r["bucket"] = "low_start"
            r["tag"] = "🟢 低位启动"
            r["hint"] = f"20日{r['chg20']:+.1f}%·5日{r['chg5']:+.1f}%·量能{r['vol_ratio']:.2f}×，位置安全"
            low_start.append(r)
        # 3) 主线强势区（按实证高 IC 得分领先且站上 MA20）
        elif r["score"] >= 55.0 and r["ma20_bias"] > 0 and len(strong_leaders) < 4:
            r["bucket"] = "strong"
            crowd_warn = " · 拥挤偏高勿追" if r["crowd_rank"] >= 85.0 else ""
            r["tag"] = "🔥 主线强势"
            r["hint"] = f"综合{r['score']:.0f}分 · 持仓移动止盈 -{r['trailing_stop_pct']:.1f}%{crowd_warn}"
            strong_leaders.append(r)
        else:
            r["bucket"] = "neutral"
            r["tag"] = "⚪ 震荡观察"
            r["hint"] = f"综合{r['score']:.0f}分 · 拥挤度{r['crowd_rank']:.0f}%分位"

    return {
        "date": target_date,
        "unavailable": False,
        "model_note": "基于 2024–2026 12大行业实证寻优模型（45% 20日动量 + 35% MA20强弱 + 20% 量能加速，IC=+0.125）+ 独立拥挤度红灯",
        "rows": raw_rows,
        "strong_leaders": strong_leaders[:4],
        "low_start": low_start[:4],
        "avoid": avoid[:4],
    }

def fetch_snapshot(target_date: str, base_snapshot: Optional[Dict[str, Any]] = None,
                   source_mode: str = "public_http", cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or config.load_config()
    sess = _session()
    snap = base_snapshot if base_snapshot else empty_snapshot(target_date, source_mode=source_mode)
    snap["date"] = target_date
    snap["source_mode"] = source_mode
    warnings: List[str] = []

    # 1) 6 大指数 + 影子 K 线
    kline_cache = store.load_cache("kline_cache.json")
    all_symbols = list(cfg["indices"]) + [
        {"key": v["code"], "name": v["name"], "secid": v["secid"]}
        for v in (cfg.get("shadow_symbols") or {}).values()
    ]
    for item in all_symbols:
        key = item["key"]
        lmt = 600 if key in ("sh000001", "sz399001", "sh601995") else 280
        try:
            bars = fetch_kline_series(item["secid"], lmt=lmt, fqt=1, sess=sess)
            bars = gates.filter_bars_for_close(bars, target_date, close_hhmm=cfg.get("market_close_hhmm", "15:05"))
            if bars:
                kline_cache[key] = bars
                snap["klines"][key] = bars[-300:]
                if any(x["key"] == key for x in cfg["indices"]) and key not in snap["indices"]:
                    last_bar = bars[-1]
                    if last_bar["date"] == target_date:
                        snap["indices"][key] = {
                            "name": item["name"],
                            "close": round(last_bar["close"], 2),
                            "pct": round(last_bar["pct"] or 0.0, 2),
                            "amount": last_bar["amount"],
                            "date": target_date,
                            "source": "qq_or_em_kline",
                        }
        except Exception as e:
            cached = gates.filter_bars_for_close(
                kline_cache.get(key) or [], target_date, close_hhmm=cfg.get("market_close_hhmm", "15:05")
            ) if kline_cache.get(key) else []
            if cached and cached[-1]["date"] == target_date:
                snap["klines"][key] = cached[-300:]
                if any(x["key"] == key for x in cfg["indices"]) and key not in snap["indices"]:
                    last_bar = cached[-1]
                    snap["indices"][key] = {
                        "name": item["name"],
                        "close": round(last_bar["close"], 2),
                        "pct": round(last_bar["pct"] or 0.0, 2),
                        "amount": last_bar["amount"],
                        "date": target_date,
                        "source": "kline_cache",
                    }
            else:
                warnings.append(f"K线 {key} 抓取或校验失败: {e}")

    # 验证上证当日 K 线存在
    sh_bars = snap["klines"].get("sh000001") or []
    if not sh_bars or sh_bars[-1]["date"] != target_date:
        raise ValueError(f"基准日 {target_date} 缺失上证完整收盘 K 线")
    prev_trade_date = sh_bars[-2]["date"] if len(sh_bars) >= 2 else None

    # 2) 涨跌停股池（保留 MCP/缓存优先或公开池补齐，并尝试缓存前一交易日涨停数供第10条同源环比）
    zt_cache = store.load_cache("zt_dt_cache.json")
    lp = fetch_limit_pools(target_date, sess=sess)
    if lp:
        zt_cache[target_date] = lp
        snap["limit_pool"] = lp
    elif snap.get("limit_pool"):
        pass
    elif target_date in zt_cache:
        snap["limit_pool"] = zt_cache[target_date]
    else:
        warnings.append(f"{target_date} 涨跌停股池未取得（push2ex 保留窗外且无缓存）")

    if prev_trade_date:
        prev_lp = zt_cache.get(prev_trade_date) or fetch_limit_pools(prev_trade_date, sess=sess)
        if prev_lp and prev_lp.get("uplimit") is not None:
            zt_cache[prev_trade_date] = prev_lp
            snap["prev_uplimit"] = int(prev_lp["uplimit"])
            cur_lp = snap.get("limit_pool") or {}
            if cur_lp and prev_lp["uplimit"] > 0 and cur_lp.get("consec2_count") is not None:
                cur_lp["promotion_rate_pct"] = round(
                    int(cur_lp["consec2_count"]) / int(prev_lp["uplimit"]) * 100.0, 1
                )

    # 3) 市场广度（缓存/MCP 优先；无则尝试实时接口 + H-1 时间戳严格校验）
    breadth_cache = store.load_cache("breadth_cache.json")
    if not snap.get("breadth") or snap["breadth"].get("up_ratio") is None:
        if target_date in breadth_cache and breadth_cache[target_date].get("up_ratio") is not None:
            snap["breadth"] = breadth_cache[target_date]
        else:
            br, br_warn = fetch_live_breadth(target_date, cfg, sess=sess)
            if br:
                breadth_cache[target_date] = br
                snap["breadth"] = br
            elif br_warn:
                warnings.append(br_warn)

    # 4) 两融历史序列（补全余额、买入额、杠杆率）
    margin_cache = store.load_cache("margin_cache.json")
    try:
        fresh_m = fetch_margin_history(pages=1, page_size=300, sess=sess)
        margin_cache.update(fresh_m)
    except Exception as e:
        warnings.append(f"东财两融抓取异常: {e}")
    sz_bars = snap["klines"].get("sz399001") or []
    m_payload = build_margin_payload(target_date, margin_cache, sh_bars, sz_bars)
    if m_payload:
        snap["margin"] = m_payload
    else:
        warnings.append(f"{target_date} 两融数据不可用")

    # 5) 宽基 ETF 份额与行情
    shares_cache = store.load_cache("etf_shares_cache.json")
    try:
        etf_obj = fetch_etf_basket_and_overview(target_date, prev_trade_date, cfg, shares_cache, sess=sess)
        old_etf = snap.get("etf_basket") or {}
        if (
            not old_etf
            or old_etf.get("unsettled", True)
            or not etf_obj.get("unsettled")
            or len(etf_obj.get("etf_overview") or []) >= len(old_etf.get("etf_overview") or [])
        ):
            snap["etf_basket"] = etf_obj
    except Exception as e:
        warnings.append(f"ETF 篮子抓取异常: {e}")

    # 6) 板块位置（规则 1）
    if not snap.get("sector_position"):
        try:
            snap["sector_position"] = fetch_sector_position(target_date, cfg, sess=sess)
        except Exception as e:
            warnings.append(f"板块位置分析失败: {e}")

    # 7) ETF 分时拉锯（规则 3：双锚监控 510300 + 159915，仅当分时日期 == target_date）
    if not snap.get("intraday_etf"):
        try:
            snap["intraday_etf"] = fetch_intraday_etf("sh510300", target_date, sess=sess)
        except Exception as e:
            warnings.append(f"ETF 分时拉锯检测跳过: {e}")
    if not snap.get("intraday_etf_cyb"):
        try:
            snap["intraday_etf_cyb"] = fetch_intraday_etf("sz159915", target_date, sess=sess)
        except Exception:
            pass

    # 8) 全球快讯（LITE）
    if not snap.get("global_news"):
        try:
            snap["global_news"] = fetch_global_news(target_date, topk=cfg["render"]["news_topk"], sess=sess)
        except Exception as e:
            warnings.append(f"新闻抓取失败: {e}")

    # 9) v3.1 ERP 估值锚、隔夜外盘风控灯、12 大行业 ETF 板块雷达
    try:
        erp_obj = fetch_erp_valuation(target_date, sess=sess)
        if erp_obj:
            snap["erp"] = erp_obj
    except Exception as e:
        warnings.append(f"ERP估值获取跳过: {e}")

    try:
        us10y = (snap.get("erp") or {}).get("us10y_pct")
        snap["overnight"] = fetch_overnight_macro(sess=sess, us10y_pct=us10y)
    except Exception as e:
        warnings.append(f"隔夜外盘风控灯跳过: {e}")

    try:
        snap["sector_radar"] = fetch_sector_etf_radar(target_date, cfg, kline_cache, sess=sess)
    except Exception as e:
        warnings.append(f"12行业板块雷达跳过: {e}")

    # 索引缺口说明
    missing_idx = [x["name"] for x in cfg["indices"] if x["key"] not in snap["indices"]]
    if missing_idx:
        snap["idx_notes"] = [f"缺失指数（未用他日顶替）：{'、'.join(missing_idx)}"]
    else:
        snap["idx_notes"] = []

    snap["audit"]["warnings"] = list(dict.fromkeys(warnings))
    snap["audit"]["completeness"] = {x["key"]: x["status"] for x in gates.check_data_completeness(snap)}

    # 持久化缓存与快照
    store.save_cache("kline_cache.json", kline_cache)
    store.save_cache("zt_dt_cache.json", zt_cache)
    store.save_cache("breadth_cache.json", breadth_cache)
    store.save_cache("margin_cache.json", margin_cache)
    store.save_cache("etf_shares_cache.json", shares_cache)
    store.save_snapshot(snap)
    return snap


def fetch_intraday_live(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """场景 2 盘中快诊：只读不落库！返回实时指数、广度、涨跌停池、ETF 1 分钟分时拉锯。"""
    cfg = cfg or config.load_config()
    sess = _session()
    now = gates.now_cst()
    today_str = now.strftime("%Y-%m-%d")

    # 实时指数（东财主源 + 腾讯/财联社兜底）
    url_idx = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get"
        "?fltt=2&invt=2&secids=1.000001,0.399001,0.399006,1.000688,0.899050,2.931643"
        "&fields=f12,f14,f2,f3,f104,f105,f106,f124"
    )
    try:
        js_idx = _get_json(sess, url_idx, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=5, retries=0)
        diffs = ((js_idx or {}).get("data") or {}).get("diff") or []
    except Exception:
        diffs = []

    if diffs:
        indices = [
            {"code": d.get("f12"), "name": d.get("f14"), "price": to_float(d.get("f2")), "pct": to_float(d.get("f3"))}
            for d in diffs
        ]
        up_n = sum(to_int(d.get("f104"), 0) for d in diffs if d.get("f12") in ("000001", "399001", "899050"))
        dn_n = sum(to_int(d.get("f105"), 0) for d in diffs if d.get("f12") in ("000001", "399001", "899050"))
        fl_n = sum(to_int(d.get("f106"), 0) for d in diffs if d.get("f12") in ("000001", "399001", "899050"))
    else:
        r_qq = requests.get(
            "https://qt.gtimg.cn/q=sh000001,sz399001,sz399006,sh000688,bj899050",
            headers={"User-Agent": UA, "Connection": "close"},
            timeout=8,
        )
        r_qq.raise_for_status()
        indices = []
        for line in r_qq.text.strip().splitlines():
            ps = line.split("~")
            if len(ps) > 32:
                indices.append({
                    "code": ps[2],
                    "name": ps[1],
                    "price": to_float(ps[3]),
                    "pct": to_float(ps[32]),
                })
        js_cls = _get_json(
            sess, "https://x-quote.cls.cn/quote/index/home?app=CailianpressWeb&os=web&sv=8.4.6", timeout=8, retries=1
        )
        udd = ((js_cls or {}).get("data") or {}).get("up_down_dis") or {}
        up_n = to_int(udd.get("rise_num"), 0)
        dn_n = to_int(udd.get("fall_num"), 0)
        fl_n = to_int(udd.get("flat_num"), 0)
    tot = up_n + dn_n + fl_n
    up_ratio = round(up_n / tot * 100.0, 2) if tot else None

    lp = fetch_limit_pools(today_str, sess=sess) or {}
    minute_510300 = fetch_intraday_etf("sh510300", today_str, sess=sess)

    return {
        "time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": today_str,
        "read_only": True,
        "indices": indices,
        "breadth": {"up": up_n, "down": dn_n, "flat": fl_n, "up_ratio": up_ratio},
        "uplimit": lp.get("uplimit"),
        "dnlimit": lp.get("dnlimit"),
        "intraday_etf_510300": minute_510300,
    }
