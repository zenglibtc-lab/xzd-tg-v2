"""全量实证校准脚本：
1) 重建 2022–2026 可回放全A大盘温度计，统计各温区未来 1/5/10/20 日全A等权收益与胜率
2) 实证检验 80+ 行业因子 5/10/20/60 日 IC/IR（样本内 2022–2024 vs 样本外 2025–2026），导出最优权重
3) 回测三条船 8 个候选信号层，生成 温区×信号×持有期 矩阵 + 样本外动态卖出规则，自动淘汰失效公式
4) 落盘 data/quant/calibration.json 与 data/quant/temperature_history.parquet
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from xzd.quant import backtest as qbt  # noqa: E402
from xzd.quant import data as qd  # noqa: E402
from xzd.quant import features as qf  # noqa: E402
from xzd.quant import sector_model as qsm  # noqa: E402
from xzd.quant import temperature as qt  # noqa: E402


def main(oos_split: str = "2025-01-01") -> None:
    t0 = time.time()
    print("[1/5] Loading full A-share panel & fundamentals...", flush=True)
    panel = qd.load_panel()
    meta = qd.load_meta()
    fund = pd.read_parquet(qd.QDIR / "fundamentals.parquet")
    names = meta.get("names") or {}
    ind_map = meta.get("industries") or {}
    c = panel["close"]
    print(f"      panel={c.shape[1]} codes x {c.shape[0]} days ({c.index[0]} ~ {c.index[-1]})", flush=True)

    print("[2/5] Computing replayable market temperature...", flush=True)
    comp = qt.compute_components(panel)
    temp_df = qt.compute_temperature(comp)
    temp_df.to_parquet(qd.QDIR / "temperature_history.parquet")
    fwd_df = qt.forward_index_returns(temp_df, horizons=(1, 5, 10, 20))
    temp_stats = {}
    for z in qt.ZONE_ORDER:
        sub = fwd_df[fwd_df["zone"] == z]
        temp_stats[z] = {"days": int(len(sub))}
        for h in (1, 5, 10, 20):
            s = sub[f"fwd{h}"].dropna()
            temp_stats[z][f"fwd{h}"] = {
                "n": int(len(s)),
                "win": round(float((s > 0).mean() * 100.0), 1) if len(s) else 0.0,
                "mean": round(float(s.mean()), 2) if len(s) else 0.0,
                "med": round(float(s.median()), 2) if len(s) else 0.0,
            }
    latest_t = temp_df.iloc[-1]
    print(f"      latest ({temp_df.index[-1]}): T={latest_t['temperature']:.1f} ({latest_t['zone']}) trend={latest_t['trend']}", flush=True)
    for z, st in temp_stats.items():
        print(f"      zone {z:2s} (n={st['days']:3d}): 5D win={st['fwd5']['win']:4.1f}% mean={st['fwd5']['mean']:+5.2f}% | 20D win={st['fwd20']['win']:4.1f}% mean={st['fwd20']['mean']:+5.2f}%", flush=True)

    print("[3/5] Computing stock features, PIT fundamentals & 80+ industry rotation model...", flush=True)
    F = qf.compute_features(panel)
    U = qf.universe_mask(panel, F, names, min_amt=1e8, min_age=120)
    pit = qf.pit_fundamentals(fund, c.index, c.columns)
    F.update(pit)

    ind_panels = qf.industry_panels(F, panel, ind_map, min_members=8)
    sec_eval = qsm.evaluate_sector_factors(ind_panels, oos_split=oos_split)
    sec_scores = qsm.compute_sector_score_panel(ind_panels, sec_eval["weights"])
    IR = qf.stock_industry_rank(sec_scores, c.columns, ind_map)
    print(f"      industries={sec_eval['n_industries']}, weights={sec_eval['weights']}", flush=True)
    print(f"      composite 20D IS={sec_eval['composite_eval']['20d_is']} | OOS={sec_eval['composite_eval']['20d_oos']}", flush=True)

    print("[4/5] Running 3-boat x 8-signal backtest + dynamic exit optimization...", flush=True)
    bt = qbt.evaluate_all_boats(panel, F, U, IR, temp_df, top_k=5, oos_split=oos_split)
    for sid, r in bt["boats"].items():
        be = r["best_exit"]
        flag = "KEEP" if r["survived"] else "DROP"
        print(
            f"  [{flag}] {sid} {r['boat']}·{r['name']} (n={r['total_picks']:4d}) | "
            f"Fixed({r['best_horizon']}d) IS={r['fixed_is']['mean']:+.2f}% OOS={r['fixed_oos']['mean']:+.2f}% | "
            f"BestExit[{be['rule']}] IS={be['is']['mean']:+.2f}%(win {be['is']['win']}%) "
            f"OOS={be['oos']['mean']:+.2f}%(win {be['oos']['win']}%, plr {be['oos']['plr']}) | "
            f"zones={r['good_zones']}",
            flush=True,
        )

    print("[5/5] Saving calibration.json...", flush=True)
    cal = {
        "calibrated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "data_range": [str(c.index[0]), str(c.index[-1])],
        "n_codes": int(c.shape[1]),
        "n_days": int(c.shape[0]),
        "oos_split": oos_split,
        "temperature_stats": temp_stats,
        "sector_model": sec_eval,
        "boats": bt["boats"],
        "zone_matrix": bt["zone_matrix"],
    }
    (qd.QDIR / "calibration.json").write_text(json.dumps(cal, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[DONE] calibration saved in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
