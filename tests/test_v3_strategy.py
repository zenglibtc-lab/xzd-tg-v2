"""测试 v3.0 策略核心升级：二维体制×情绪矩阵、3日迟滞、GJD净赎回硬压制、S1对数去饱和、四维配置与10%死区。"""
import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.engine import indicators as ind
from xzd.engine import rules, sentiment as si_engine


def _make_trend_bars(n=80, start_px=3500.0, step=4.0, end="2026-12-01"):
    bars = []
    d = datetime.date.fromisoformat(end) - datetime.timedelta(days=n * 2)
    px = start_px
    while len(bars) < n:
        if d.weekday() < 5:
            px = max(100.0, px + step)
            bars.append({
                "date": d.isoformat(),
                "open": px - 2, "close": px, "high": px + 10, "low": px - 10,
                "volume": 1e8, "amount": 8e11, "pct": step / max(1.0, px - step) * 100.0,
            })
        d += datetime.timedelta(days=1)
    # 末尾强制对齐 target_date
    diff = (datetime.date.fromisoformat(end) - datetime.date.fromisoformat(bars[-1]["date"])).days
    for b in bars:
        b["date"] = (datetime.date.fromisoformat(b["date"]) + datetime.timedelta(days=diff)).isoformat()
    return bars


class TestV3Strategy(unittest.TestCase):
    def test_s1_log_desaturated_distinguishes_40_vs_226_vs_417(self):
        s40, _ = si_engine._s1_log_desaturated(40, 0, [], 1.0)
        s226, _ = si_engine._s1_log_desaturated(226, 0, [], 1.0)
        s417, _ = si_engine._s1_log_desaturated(417, 0, [], 1.0)
        self.assertGreater(s226 - s40, 1.0)
        self.assertGreaterEqual(s417, s226)

    def test_dual_anchor_regime_bull_and_bear_hysteresis(self):
        bull_bars = _make_trend_bars(80, 3200.0, +5.0, "2026-12-01")
        r_bull = ind.compute_dual_anchor_regime({"sh000300": bull_bars, "sz399006": bull_bars}, "2026-12-01", 3)
        self.assertEqual(r_bull["code"], "BULL")
        self.assertEqual(r_bull["regime"], 1)

        bear_bars = _make_trend_bars(80, 4200.0, -6.0, "2026-12-01")
        r_bear = ind.compute_dual_anchor_regime({"sh000300": bear_bars, "sz399006": bear_bars}, "2026-12-01", 3)
        self.assertEqual(r_bear["code"], "BEAR")
        self.assertEqual(r_bear["regime"], -1)

    def test_bear_ice_never_gives_80_and_gjd_redemption_cuts_cap(self):
        # 熊市冰点最高仅给 35%，彻底解决旧版熊市 DIDI 打到 80% 的漏洞
        cap_bear_ice, _ = rules.compute_position_cap(
            {"state": "DIDI", "trend_confirmed": False, "regime": {"code": "BEAR", "label": "熊市下行"},
             "emotion_e": 18.0, "emotion_band": "ICE"},
            {},
        )
        self.assertEqual(cap_bear_ice, 35)

        # 牛市/震荡过热叠加 GJD 净赎回 >=100亿，硬压 -15%
        cap_no_gjd, _ = rules.compute_position_cap(
            {"state": "HOT", "trend_confirmed": True, "regime": {"code": "BULL", "label": "牛市右侧"},
             "emotion_e": 78.0, "emotion_band": "HOT"},
            {"gjd_redemption_danger": False},
        )
        cap_with_gjd, _ = rules.compute_position_cap(
            {"state": "HOT", "trend_confirmed": True, "regime": {"code": "BULL", "label": "牛市右侧"},
             "emotion_e": 78.0, "emotion_band": "HOT"},
            {"gjd_redemption_danger": True},
        )
        self.assertEqual(cap_no_gjd, 70)
        self.assertEqual(cap_with_gjd, 55)

    def test_four_dim_allocation_sums_100_and_deadband_holds(self):
        bull_bars = _make_trend_bars(80, 3200.0, +4.0, "2026-12-01")
        klines = {"sh000300": bull_bars, "sz399006": bull_bars, "sh512890": bull_bars, "sh518880": bull_bars}
        a1 = ind.compute_four_dim_allocation("BULL", 55, klines, "2026-12-01")
        self.assertEqual(sum(a1["weights"].values()), 100)
        self.assertEqual(a1["equity_total"], 55)
        self.assertGreaterEqual(a1["weights"]["cash"], 15)
        # 变动为 0% < 10% 死区，必须触发 deadband_hold
        a2 = ind.compute_four_dim_allocation("BULL", 55, klines, "2026-12-01", prev_alloc=a1)
        self.assertTrue(a2["deadband_hold"])
        self.assertEqual(a2["turnover_pct"], 0.0)

    def test_erp_valuation_adjusts_position_cap(self):
        base_sig = {
            "state": "NORMAL", "trend_confirmed": True,
            "regime": {"code": "RANGE", "label": "震荡箱体"},
            "emotion_e": 50.0, "emotion_band": "NEUTRAL",
        }
        cap_exp, _ = rules.compute_position_cap(dict(base_sig, erp={"rank_5y": 15.0}), {})
        cap_cheap, _ = rules.compute_position_cap(dict(base_sig, erp={"rank_5y": 82.0}), {})
        self.assertEqual(cap_exp, 40)   # 50% - 10%
        self.assertEqual(cap_cheap, 55) # 50% + 5%

    def test_horizon_3_6_12m_valuation_monotonicity_and_modes(self):
        from xzd.engine import horizon as h_eng

        up_bars = _make_trend_bars(260, 1.0, +0.001, "2026-12-01")
        dn_bars = _make_trend_bars(260, 4.0, -0.002, "2026-12-01")
        klines = {
            "sh000300": dn_bars,
            "sz399006": dn_bars,
            "sh512890": up_bars,
            "sh511260": up_bars,
            "sh518880": dn_bars,
        }
        sig = {"regime": {"code": "RANGE", "label": "震荡箱体"}, "si": 50.0}
        dec = {"position_cap": 50}
        snap_cheap = {
            "date": "2026-12-01",
            "klines": klines,
            "erp": {
                "erp_pct": 6.6, "rank_5y": 85.0, "pe_hs300": 12.2, "cgb10y_pct": 1.6,
                "erp_bucket_label": "≥6.5%高赔率",
                "hs300_stats": {"ma60_bias": -4.0, "ma120_bias": -8.0, "ma250_bias": -10.0, "dd250": -18.0, "vol60": 15.5},
                "history_stats": {
                    "3m": {"n_obs": 120, "win_rate_pct": 68.0, "mean_ret_pct": 5.5, "median_ret_pct": 5.0},
                    "6m": {"n_obs": 120, "win_rate_pct": 77.0, "mean_ret_pct": 5.4, "median_ret_pct": 4.1},
                    "12m": {"n_obs": 120, "win_rate_pct": 98.0, "mean_ret_pct": 16.5, "median_ret_pct": 13.9},
                },
            },
            "sector_radar": {"rows": []},
        }
        snap_exp = dict(snap_cheap, erp={
            "erp_pct": 3.9, "rank_5y": 10.0, "pe_hs300": 17.5, "cgb10y_pct": 1.8,
            "erp_bucket_label": "<4.5%偏贵",
            "hs300_stats": {"ma60_bias": 9.0, "ma120_bias": 14.0, "ma250_bias": 18.0, "dd250": -2.0, "vol60": 26.0},
            "history_stats": {},
        })
        res_cheap = h_eng.compute_horizon_advice(snap_cheap, sig, dec, mode="personal")
        res_exp = h_eng.compute_horizon_advice(snap_exp, sig, dec, mode="personal")
        res_comp = h_eng.compute_horizon_advice(snap_cheap, sig, dec, mode="compliant")

        self.assertEqual([h["key"] for h in res_cheap["horizons"]], ["3m", "6m", "12m"])
        self.assertEqual(len(res_cheap["assets"]), 5)
        self.assertGreater(res_cheap["horizons"][2]["score"], res_exp["horizons"][2]["score"] + 30.0)
        self.assertIn("1.5×", res_cheap["horizons"][2]["dca_pace"])
        self.assertIn("参考区间", res_comp["horizons"][2]["action"])
        self.assertIn("98%", res_cheap["horizons"][2]["hist_ref"])


if __name__ == "__main__":
    unittest.main()
