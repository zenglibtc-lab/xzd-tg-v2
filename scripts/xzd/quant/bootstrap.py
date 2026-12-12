"""一次性初始化全A数据底座：python scripts/xzd/quant/bootstrap.py"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from xzd.quant import data as qd  # noqa: E402


def main() -> None:
    import pandas as pd

    t0 = time.time()
    snap_p = qd.QDIR / "universe_snapshot.parquet"
    if snap_p.exists():
        snap = pd.read_parquet(snap_p)
        print(f"[universe] loaded cached {len(snap)} A-shares", flush=True)
    else:
        snap = qd.fetch_market_snapshot()
        snap = snap[snap["code"].map(qd.board_of) != "bj"].reset_index(drop=True)
        snap.to_parquet(snap_p)
        print(f"[universe] {len(snap)} A-shares (excl. BJ)", flush=True)

    fund_p = qd.QDIR / "fundamentals.parquet"
    if fund_p.exists():
        fund = pd.read_parquet(fund_p)
        print(f"[fund] loaded cached {len(fund)} rows", flush=True)
    else:
        fund = qd.fetch_fundamentals()
        fund.to_parquet(fund_p)
        print(f"[fund] {len(fund)} rows, {fund['SECURITY_CODE'].nunique() if len(fund) else 0} codes", flush=True)

    wide = qd.build_panel(snap["code"].tolist(), workers=16)
    qd.save_panel(wide)
    c = wide["close"]
    print(f"[panel] {c.shape[1]} codes x {c.shape[0]} days ({c.index[0]} ~ {c.index[-1]})", flush=True)

    qd.save_meta({
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "codes": int(c.shape[1]),
        "days": int(c.shape[0]),
        "first_date": str(c.index[0]),
        "last_date": str(c.index[-1]),
        "industries": qd.industry_map(fund),
        "names": dict(zip(snap["code"], snap["name"])),
    })
    print(f"[done] {time.time()-t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
