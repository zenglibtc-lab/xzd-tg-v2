"""测试 v2.0-open SI 模型计算、fail-closed 与降级模式、趋势/连续确认分离。"""
import sys
import unittest
import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.engine import sentiment as si_engine
from xzd.schema import MissingRequiredDataError, empty_snapshot


def _make_bars(n=60, end="2026-11-09", trend_up=True):
    bars = []
    d = datetime.date.fromisoformat(end) - datetime.timedelta(days=n * 2)
    c = 3400.0
    while len(bars) < n or d.isoformat() <= end:
        if d.weekday() < 5:
            c = c + (6.0 if trend_up else -6.0)
            bars.append({
                "date": d.isoformat(),
                "open": c - 2, "close": c, "high": c + 5, "low": c - 5,
                "volume": 1e8, "amount": 7e11, "pct": 0.4 if trend_up else -0.4,
            })
        d += datetime.timedelta(days=1)
        if d.isoformat() > end:
            break
    bars[-1]["date"] = end
    return bars


class TestSentiment(unittest.TestCase):
    def _base_snap(self, date="2026-11-09", with_breadth=True):
        snap = empty_snapshot(date)
        bars = _make_bars(60, date, trend_up=True)
        snap["klines"] = {"sh000001": bars, "sz399001": bars, "sh601995": bars}
        snap["limit_pool"] = {
            "date": date, "uplimit": 55, "dnlimit": 2,
            "zt_rows": [{"连板数": 4, "炸板次数": 0, "最后封板时间": "100000"}],
            "dt_rows": [], "uplimit_source": "em_zt_pool", "dnlimit_source": "em_dt_pool",
        }
        if with_breadth:
            snap["breadth"] = {"date": date, "up_ratio": 75.0, "ratio_updown": 3.0, "new_high20": 200, "total_count": 5500}
        snap["margin"] = {"date": date, "buy_ratio_rank_55d": 65.0}
        return snap

    def test_fail_closed_when_breadth_missing(self):
        snap = self._base_snap(with_breadth=False)
        with self.assertRaises(MissingRequiredDataError):
            si_engine.compute_signal(snap, allow_partial_breadth=False)

    def test_partial_breadth_degraded_mode(self):
        snap = self._base_snap(with_breadth=False)
        sig = si_engine.compute_signal(snap, allow_partial_breadth=True)
        self.assertTrue(sig["degraded"])
        self.assertIsNone(sig["factors"]["S2"])
        self.assertGreater(sig["si"], 0.0)

    def test_s2_cross_suppression(self):
        snap = self._base_snap(with_breadth=True)
        snap["breadth"]["up_ratio"] = 18.0  # S2 = 1.8 < 3.0
        snap["limit_pool"]["uplimit"] = 120
        snap["limit_pool"]["dnlimit"] = 0
        sig = si_engine.compute_signal(snap)
        self.assertTrue(sig["s2_suppression_applied"])
        self.assertLessEqual(sig["factors"]["S1"], 6.0)
        self.assertLessEqual(sig["factors"]["S6"], 4.0)


if __name__ == "__main__":
    unittest.main()
