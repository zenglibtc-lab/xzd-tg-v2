"""测试指标计算、贝叶斯阈值收缩与影子因子（周线 MA5、Z 因子）。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.engine import indicators as ind


class TestIndicators(unittest.TestCase):
    def test_shrunk_thresholds_prior_and_shrinkage(self):
        # 样本 < 20 使用绝对先验
        t0 = ind.shrunk_thresholds([50.0] * 10)
        self.assertFalse(t0["calibrated"])
        self.assertEqual((t0["p15"], t0["hot"], t0["p85"]), (30.0, 70.0, 80.0))

        # 样本 70 应为 w=0.5 的混合并受护栏约束
        extreme_hist = [10.0] * 35 + [90.0] * 35
        t_mid = ind.shrunk_thresholds(extreme_hist)
        self.assertGreaterEqual(t_mid["p15"], 22.0)
        self.assertLessEqual(t_mid["p85"], 86.0)
        self.assertGreaterEqual(t_mid["hot"] - t_mid["p15"], 15.0)
        self.assertGreaterEqual(t_mid["p85"] - t_mid["hot"], 5.0)

        # 样本 >= 120 启用完全标定
        t_full = ind.shrunk_thresholds([float(i % 100) for i in range(150)])
        self.assertTrue(t_full["calibrated"])
        self.assertEqual(t_full["shrinkage_w"], 1.0)

    def test_weekly_ma5_drops_incomplete_week(self):
        # 构造连续 6 个自然周 + 第 7 周周一（2026-11-09）未收完周
        import datetime
        bars = []
        d = datetime.date(2026, 9, 28)
        price = 3500.0
        while d <= datetime.date(2026, 11, 9):
            if d.weekday() < 5:
                price += 5.0
                bars.append({"date": d.isoformat(), "open": price, "close": price, "high": price + 3, "low": price - 3, "volume": 100, "amount": 1e11})
            d += datetime.timedelta(days=1)
        res = ind.compute_weekly_ma5(bars, "2026-11-09")
        self.assertTrue(res["partial_week_dropped"])
        self.assertEqual(res["week_end_date"], "2026-11-06")
        self.assertTrue(res["above_2w"])
        self.assertFalse(res["weighted"])

    def test_z_factor_windows(self):
        qz = []
        sh = []
        import datetime
        d = datetime.date(2026, 10, 1)
        for i in range(15):
            dt = (d + datetime.timedelta(days=i)).isoformat()
            close_qz = 27.0 if i == 10 else (30.0 if i < 10 else 28.0)
            qz.append({"date": dt, "open": close_qz, "close": close_qz, "high": close_qz, "low": close_qz})
            sh.append({"date": dt, "open": 3600.0, "close": 3600.0 + i, "high": 3620.0, "low": 3590.0})
        res = ind.compute_z_factor(qz, sh, qz[-1]["date"])
        self.assertEqual(res["status"], "强窗口")
        self.assertEqual(res["z"], 1.0)
        self.assertEqual(res["days_since"], 4)


if __name__ == "__main__":
    unittest.main()
