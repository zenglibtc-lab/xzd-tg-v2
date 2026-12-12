"""测试十条铁律决策引擎（确保修复 BIBI 仓位反转、量能背离与分时诚实 Bug）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.engine import rules
from xzd.schema import empty_snapshot


class TestRules(unittest.TestCase):
    def test_bibi_position_cap_not_inverted(self):
        # BIBI + 趋势确认 -> 30%（修复旧版写反成 not trend_ok -> 30% 的 Bug）
        cap_conf, _ = rules.compute_position_cap({"state": "BIBI", "trend_confirmed": True}, {})
        cap_unconf, _ = rules.compute_position_cap({"state": "BIBI", "trend_confirmed": False}, {})
        self.assertEqual(cap_conf, 30)
        self.assertEqual(cap_unconf, 40)

    def test_rule3_never_fabricates_intraday_sawtooth(self):
        snap = empty_snapshot("2026-11-09")
        snap["intraday_etf"] = None
        sig = {"date": "2026-11-09", "sh_pct": 0.3, "amount_yi": 14000, "amount_ma20_yi": 15000}
        res = rules.rule3_sell_point(snap, sig, None, {"growth_pct": 0.2, "cyb_pct": 0.2, "kc_pct": 0.3}, "personal")
        self.assertNotIn("分时无异常拉锯", res["text"])
        self.assertIn("未取得", res["text"])

    def test_rule8_positive_price_no_contradiction(self):
        # 当日上证 +0.32% 且放量平稳时，绝不能说「价格条件不成立」
        sig = {"sh_pct": 0.32}
        ks = {"ratio_5_20": 1.05, "day_ratio": 1.02, "dist_hi_pct": -4.0, "chg3": 1.2}
        res = rules.rule8_volume_divergence(empty_snapshot("2026-11-09"), sig, ks, "personal")
        self.assertNotIn("价格条件不成立", res["text"])
        self.assertIn("未触发", res["title"])

    def test_compliant_mode_differs_from_personal(self):
        snap = empty_snapshot("2026-11-09")
        sig = {
            "date": "2026-11-09", "si": 72.0, "state": "HOT", "trend_confirmed": False,
            "consecutive_confirmed": False, "state_reason": "过热", "sh_pct": 0.5,
            "uplimit": 50, "dnlimit": 2, "up_ratio": 60.0, "thr": {"p15": 30, "hot": 70, "p85": 80},
        }
        r_p = rules.evaluate_all_rules(snap, sig, mode="personal")
        r_c = rules.evaluate_all_rules(snap, sig, mode="compliant")
        self.assertIn("逢急涨减", r_p["verdict"])
        self.assertIn("敞口", r_c["verdict"])


if __name__ == "__main__":
    unittest.main()
