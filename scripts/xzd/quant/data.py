"""全A数据底座：股票池、日K面板（宽表 parquet）、日更快照、PIT 业绩报表与行业。"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[3]
QDIR = ROOT / "data" / "quant"
QDIR.mkdir(parents=True, exist_ok=True)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
FIELDS = ("open", "high", "low", "close", "volume", "amount")
HIST_START = "2022-01-01"


def _get(url: str, timeout: float = 10.0, retries: int = 2, referer: Optional[str] = None):
    last = None
    for i in range(retries + 1):
        try:
            h = {"User-Agent": UA, "Connection": "close"}
            if referer:
                h["Referer"] = referer
            r = requests.get(url, timeout=timeout, headers=h)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.4 * (i + 1))
    raise last  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 1. 全A实时/收盘快照（腾讯排行，28 页 × 200）
# ---------------------------------------------------------------------------

def board_of(code: str) -> str:
    c = code[-6:]
    if c.startswith("688") or c.startswith("689"):
        return "kcb"
    if c.startswith("300") or c.startswith("301"):
        return "cyb"
    if c.startswith(("8", "4", "92")):
        return "bj"
    return "main"


def limit_pct(code: str, name: str = "") -> float:
    b = board_of(code)
    if b in ("kcb", "cyb"):
        return 20.0
    if b == "bj":
        return 30.0
    if "ST" in (name or "").upper():
        return 5.0
    return 10.0


def fetch_market_snapshot() -> pd.DataFrame:
    """全A当前快照（盘中=实时，收盘后=当日收盘）。字段：code,name,price,pct,volume(手),amount(元),turnover,mcap_float(亿),mcap(亿),pe_ttm,state。"""
    rows: List[dict] = []
    offset, total = 0, None
    while total is None or offset < total:
        url = (
            "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
            f"?_appver=11.17.0&board_code=aStock&sort_type=price&direct=down&offset={offset}&count=200"
        )
        js = _get(url, timeout=8).json()
        data = js.get("data") or {}
        total = int(data.get("total") or 0)
        lst = data.get("rank_list") or []
        if not lst:
            break
        rows.extend(lst)
        offset += len(lst)
        time.sleep(0.05)
    out = []
    for r in rows:
        try:
            out.append({
                "code": r["code"],
                "name": r.get("name", ""),
                "price": float(r.get("zxj") or 0),
                "pct": float(r.get("zdf") or 0),
                "volume": float(r.get("volume") or 0),
                "amount": float(r.get("turnover") or 0) * 1e4,
                "turnover": float(r.get("hsl") or 0),
                "mcap_float": float(r.get("ltsz") or 0),
                "mcap": float(r.get("zsz") or 0),
                "pe_ttm": float(r.get("pe_ttm") or 0) if r.get("pe_ttm") not in (None, "", "-") else np.nan,
                "state": str(r.get("state") or ""),
                "stock_type": r.get("stock_type", ""),
            })
        except Exception:  # noqa: BLE001
            continue
    df = pd.DataFrame(out).drop_duplicates("code")
    return df[df["stock_type"].astype(str).str.startswith("GP")].reset_index(drop=True)


def fetch_realtime_ohlc(codes: List[str]) -> pd.DataFrame:
    """批量拉腾讯实时行情（含 open/high/low/prev_close/time），每批 60 只，单批失败自动慢速重试并记录覆盖率。"""
    recs = []
    failed_batches = 0
    total_batches = max(1, (len(codes) + 59) // 60)
    for i in range(0, len(codes), 60):
        batch = codes[i:i + 60]
        txt = None
        for attempt in range(2):
            try:
                txt = _get("https://qt.gtimg.cn/q=" + ",".join(batch), timeout=8, retries=2).text
                break
            except Exception:  # noqa: BLE001
                time.sleep(0.5 * (attempt + 1))
        if txt is None:
            failed_batches += 1
            continue
        for ln in txt.strip().split(";"):
            if "~" not in ln or "=" not in ln:
                continue
            key = ln.split("=")[0].strip().replace("v_", "")
            ps = ln.split('"')[1].split("~") if '"' in ln else []
            if len(ps) < 38:
                continue
            try:
                recs.append({
                    "code": key, "name": ps[1], "close": float(ps[3]), "prev_close": float(ps[4]),
                    "open": float(ps[5]), "volume": float(ps[36]), "amount": float(ps[37]) * 1e4,
                    "high": float(ps[33]), "low": float(ps[34]), "time": ps[30],
                })
            except Exception:  # noqa: BLE001
                continue
    df = pd.DataFrame(recs)
    cov = len(df) / max(1, len(codes))
    df.attrs["coverage"] = round(cov, 4)
    df.attrs["failed_batches"] = failed_batches
    df.attrs["total_batches"] = total_batches
    if failed_batches > 0:
        print(f"  [WARN] fetch_realtime_ohlc failed_batches={failed_batches}/{total_batches} coverage={cov*100:.1f}%", flush=True)
    return df


# ---------------------------------------------------------------------------
# 2. 历史日K（财联社前复权 fd1 主通道：单次拉满 1200 日含真实成交额；腾讯兜底）
# ---------------------------------------------------------------------------

def _cls_kline(code: str, limit: int = 1220) -> Optional[pd.DataFrame]:
    url = (
        "https://x-quote.cls.cn/quote/stock/kline"
        f"?app=CailianpressWeb&os=web&sv=8.4.6&secu_code={code}&type=fd1&limit={limit}"
    )
    js = _get(url, timeout=10, retries=2).json()
    rows = (js or {}).get("data") or []
    if not rows:
        return None
    recs = {}
    for r in rows:
        ds = str(r.get("date") or "")
        if len(ds) != 8:
            continue
        d_iso = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
        if d_iso < HIST_START:
            continue
        try:
            o = float(r["open_px"])
            h = float(r["high_px"])
            l = float(r["low_px"])
            c = float(r["close_px"])
            v = float(r.get("business_amount") or 0.0)
            a = float(r.get("business_balance") or 0.0)
        except Exception:  # noqa: BLE001
            continue
        if c <= 0:
            continue
        recs[d_iso] = (o, h, l, c, v, a)
    if not recs:
        return None
    df = pd.DataFrame.from_dict(recs, orient="index", columns=list(FIELDS))
    df.index.name = "date"
    return df.sort_index()


def _tq_kline(code: str, start: str = "", end: str = "", lmt: int = 800) -> List[list]:
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={code},day,{start},{end},{lmt},qfq"
    js = _get(url, timeout=10, retries=1).json()
    d = ((js.get("data") or {}).get(code)) or {}
    return d.get("qfqday") or d.get("day") or []


def fetch_history(code: str) -> Optional[pd.DataFrame]:
    try:
        df = _cls_kline(code, limit=1220)
        if df is not None and len(df) > 0:
            return df
    except Exception:  # noqa: BLE001
        pass
    try:
        rows = _tq_kline(code, lmt=800)
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    first = rows[0][0]
    if first > HIST_START and len(rows) >= 790:
        end_old = (dt.date.fromisoformat(first) - dt.timedelta(days=1)).isoformat()
        try:
            old = _tq_kline(code, HIST_START, end_old, lmt=640)
            rows = old + rows
        except Exception:  # noqa: BLE001
            pass
    recs = {}
    for r in rows:
        try:
            o, c, h, l, v = (float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
        except Exception:  # noqa: BLE001
            continue
        if c <= 0:
            continue
        recs[r[0]] = (o, h, l, c, v, v * 100.0 * (o + h + l + c) / 4.0)
    if not recs:
        return None
    df = pd.DataFrame.from_dict(recs, orient="index", columns=list(FIELDS))
    df.index.name = "date"
    return df.sort_index()


def build_panel(codes: List[str], workers: int = 16, progress_every: int = 500) -> Dict[str, pd.DataFrame]:
    frames: Dict[str, pd.DataFrame] = {}
    fails: List[str] = []
    t0 = time.time()
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(fetch_history, c): c for c in codes}
        for i, f in enumerate(cf.as_completed(futs), 1):
            c = futs[f]
            try:
                df = f.result()
                if df is not None and len(df) > 0:
                    frames[c] = df
                else:
                    fails.append(c)
            except Exception:  # noqa: BLE001
                fails.append(c)
            if i % progress_every == 0:
                print(f"  [panel] {i}/{len(codes)} done, ok={len(frames)}, fails={len(fails)}, {time.time()-t0:.0f}s", flush=True)
    # 失败重试一次（4线程慢速）
    if fails:
        with cf.ThreadPoolExecutor(4) as ex:
            futs = {ex.submit(fetch_history, c): c for c in list(fails)}
            for f in cf.as_completed(futs):
                c = futs[f]
                try:
                    df = f.result()
                    if df is not None and len(df) > 0:
                        frames[c] = df
                        fails.remove(c)
                except Exception:  # noqa: BLE001
                    pass
    print(f"  [panel] finished {len(frames)} ok / {len(fails)} failed in {time.time()-t0:.0f}s", flush=True)
    wide: Dict[str, pd.DataFrame] = {}
    for fld in FIELDS:
        wide[fld] = pd.DataFrame({c: df[fld] for c, df in frames.items()}).sort_index().astype("float32")
    return wide


def save_panel(wide: Dict[str, pd.DataFrame]) -> None:
    """原子落盘 6 张宽表 Parquet：先校验 shape/index/columns 完全对齐，再写 .tmp 并原子替换，防止半途中断撕裂数据。"""
    ref_fld = FIELDS[0]
    if any(fld not in wide for fld in FIELDS):
        raise ValueError(f"面板字段不完整，缺少: {[f for f in FIELDS if f not in wide]}")
    ref = wide[ref_fld]
    for fld in FIELDS[1:]:
        df = wide[fld]
        if df.shape != ref.shape or not df.index.equals(ref.index) or not df.columns.equals(ref.columns):
            raise ValueError(
                f"面板对齐校验失败: {fld} shape={df.shape} vs {ref_fld} shape={ref.shape}"
            )
    tmp_paths: List[Tuple[Path, Path]] = []
    try:
        for fld in FIELDS:
            dst = QDIR / f"bars_{fld}.parquet"
            tmp = QDIR / f"bars_{fld}.parquet.tmp"
            wide[fld].to_parquet(tmp)
            if not tmp.exists() or tmp.stat().st_size <= 0:
                raise IOError(f"临时 Parquet 文件写入失败: {tmp}")
            tmp_paths.append((tmp, dst))
        for tmp, dst in tmp_paths:
            os.replace(tmp, dst)
    except Exception:
        for tmp, _ in tmp_paths:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass
        raise


def load_panel() -> Dict[str, pd.DataFrame]:
    return {fld: pd.read_parquet(QDIR / f"bars_{fld}.parquet") for fld in FIELDS}


def panel_exists() -> bool:
    return all((QDIR / f"bars_{f}.parquet").exists() for f in FIELDS)


# ---------------------------------------------------------------------------
# 3. 日更：用全A快照追加当日 bar；检测除权（昨收不连续）则整只重拉
# ---------------------------------------------------------------------------

def update_panel_with_day(wide: Dict[str, pd.DataFrame], day: str, ohlc: pd.DataFrame,
                          refetch_limit: int = 1200, workers: int = 8) -> Tuple[Dict[str, pd.DataFrame], dict]:
    """ohlc: fetch_realtime_ohlc 的结果（含 prev_close）。返回更新后的面板与统计。

    v5.0 修复：
    - 并发重拉除权/新增股票并将上限提升至 1200，避免 5-7 月分红高峰期截断丢数；
    - 即使个别股票重拉失败或超限，也会按当日实盘 bar 兜底写入并在 stats 中显式报告，不再留 NaN 断层。
    """
    stats = {"appended": 0, "refetched": 0, "refetch_failed": 0, "refetch_truncated": 0, "new": 0}
    close = wide["close"]
    last_close = close.ffill().iloc[-1] if len(close) else pd.Series(dtype="float32")
    new_row = {f: {} for f in FIELDS}
    refetch: List[str] = []
    ohlc_by_code = {}
    for r in ohlc.itertuples(index=False):
        if r.close <= 0 or r.volume <= 0:
            continue
        ohlc_by_code[r.code] = r
        lc = last_close.get(r.code, np.nan)
        if r.code not in close.columns:
            refetch.append(r.code)
            continue
        if np.isfinite(lc) and lc > 0 and r.prev_close > 0 and abs(r.prev_close / lc - 1.0) > 0.006:
            refetch.append(r.code)  # 除权除息：前复权序列需要整体重算
            continue
        for f, v in (("open", r.open), ("high", r.high), ("low", r.low), ("close", r.close),
                     ("volume", r.volume), ("amount", r.amount)):
            new_row[f][r.code] = v
        stats["appended"] += 1

    to_fetch = refetch[:refetch_limit]
    truncated = refetch[refetch_limit:]
    stats["refetch_truncated"] = len(truncated)
    for c in truncated:
        r = ohlc_by_code.get(c)
        if r is not None and c in close.columns:
            for f, v in (("open", r.open), ("high", r.high), ("low", r.low), ("close", r.close),
                         ("volume", r.volume), ("amount", r.amount)):
                new_row[f][c] = v

    for f in FIELDS:
        row = pd.DataFrame(new_row[f], index=[day]).astype("float32")
        base = wide[f].drop(index=[day], errors="ignore")
        wide[f] = pd.concat([base, row]).sort_index()

    fetched_map: Dict[str, Optional[pd.DataFrame]] = {}
    if to_fetch:
        if workers > 1 and len(to_fetch) > 4:
            with cf.ThreadPoolExecutor(min(workers, len(to_fetch))) as ex:
                futs = {ex.submit(fetch_history, c): c for c in to_fetch}
                for fut in cf.as_completed(futs):
                    c = futs[fut]
                    try:
                        fetched_map[c] = fut.result()
                    except Exception:  # noqa: BLE001
                        fetched_map[c] = None
        else:
            for c in to_fetch:
                try:
                    fetched_map[c] = fetch_history(c)
                except Exception:  # noqa: BLE001
                    fetched_map[c] = None

    for c in to_fetch:
        df = fetched_map.get(c)
        if df is None or df.empty:
            stats["refetch_failed"] += 1
            r = ohlc_by_code.get(c)
            if r is not None and c in wide["close"].columns:
                for f, v in (("open", r.open), ("high", r.high), ("low", r.low), ("close", r.close),
                             ("volume", r.volume), ("amount", r.amount)):
                    wide[f].loc[day, c] = np.float32(v)
            continue
        df = df[df.index <= day]
        for f in FIELDS:
            if c not in wide[f].columns:
                wide[f][c] = np.nan
                stats["new"] += 1 if f == "close" else 0
            s = df[f].reindex(wide[f].index)
            wide[f][c] = s.astype("float32")
        stats["refetched"] += 1
    if stats["refetch_failed"] > 0 or stats["refetch_truncated"] > 0:
        print(
            f"  [WARN] update_panel_with_day refetch_failed={stats['refetch_failed']} "
            f"truncated={stats['refetch_truncated']}",
            flush=True,
        )
    return wide, stats


# ---------------------------------------------------------------------------
# 4. 业绩报表（PIT：按 NOTICE_DATE 生效）+ 行业（东财 PUBLISHNAME）
# ---------------------------------------------------------------------------

def quarter_ends(start_year: int = 2021) -> List[str]:
    today = dt.date.today()
    out = []
    for y in range(start_year, today.year + 1):
        for md in ("03-31", "06-30", "09-30", "12-31"):
            d = f"{y}-{md}"
            if d <= today.isoformat():
                out.append(d)
    return out


def fetch_fundamentals(report_dates: Optional[List[str]] = None) -> pd.DataFrame:
    report_dates = report_dates or quarter_ends(2021)
    recs = []
    cols = "SECURITY_CODE,SECURITY_NAME_ABBR,REPORTDATE,NOTICE_DATE,WEIGHTAVG_ROE,YSTZ,SJLTZ,BASIC_EPS,PUBLISHNAME,XSMLL,MGJYXJJE"
    for rd in report_dates:
        page = 1
        while True:
            url = (
                "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_LICO_FN_CPD"
                f"&columns={cols}&filter=(REPORTDATE='{rd}')&pageNumber={page}&pageSize=500"
                "&sortColumns=SECURITY_CODE&sortTypes=1"
            )
            js = None
            for attempt in range(3):
                try:
                    js = _get(url, timeout=15, retries=2).json()
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(0.8 * (attempt + 1))
            if js is None:
                print(f"  [WARN] fetch_fundamentals failed at {rd} page={page}, aborting report_date cleanly", flush=True)
                raise RuntimeError(f"东财业绩报表分页抓取中断: {rd} page={page}（Fail-Closed 拒写残缺基本面库）")
            res = js.get("result") or {}
            data = res.get("data") or []
            recs.extend(data)
            if page >= int(res.get("pages") or 1):
                break
            page += 1
            time.sleep(0.05)
        print(f"  [fund] {rd}: cumulative {len(recs)}", flush=True)
    df = pd.DataFrame(recs)
    if df.empty:
        return df
    df["REPORTDATE"] = df["REPORTDATE"].str[:10]
    df["NOTICE_DATE"] = df["NOTICE_DATE"].str[:10]
    return df


def to_tq_code(sec_code: str) -> str:
    s = str(sec_code).zfill(6)
    if s.startswith(("6", "9")):
        return "sh" + s
    if s.startswith(("8", "4")) or s.startswith("92"):
        return "bj" + s
    return "sz" + s


def save_meta(meta: dict) -> None:
    (QDIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def load_meta() -> dict:
    p = QDIR / "meta.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def industry_map(fund: pd.DataFrame) -> Dict[str, str]:
    if fund is None or fund.empty:
        return {}
    f = fund.sort_values("REPORTDATE").dropna(subset=["PUBLISHNAME"])
    last = f.groupby("SECURITY_CODE").tail(1)
    return {to_tq_code(r.SECURITY_CODE): str(r.PUBLISHNAME) for r in last.itertuples()}
