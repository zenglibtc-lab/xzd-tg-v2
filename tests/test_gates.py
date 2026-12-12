"""测试五道质量闸门（H-1 日历/盘中拦截、H-2 ETF全0转null、H-3 跨日口径切换披露）。"""
import datetime
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd import gates
from xzd.schema import TemporalGateError


class TestGates(unittest.TestCase):
    def test_h1_calendar_gate_during_intraday(self):
        now_intraday = datetime.datetime(2026, 11, 19, 9, 45, tzinfo=gates.CST)
        dates = ["2026-11-17", "2026-11-18", "2026-11-19"]
        self.assertEqual(gates.resolve_latest_close_date(dates, now_dt=now_intraday), "2026-11-18")
        with self.assertRaises(TemporalGateError):
            gates.filter_bars_for_close([{"date": "2026-11-19"}], "2026-11-19", now_dt=now_intraday)

        now_closed = datetime.datetime(2026, 11, 19, 15, 10, tzinfo=gates.CST)
        self.assertEqual(gates.resolve_latest_close_date(dates, now_dt=now_closed), "2026-11-19")

    def test_h2_etf_zero_flows_become_null(self):
        raw = {
            "date": "2026-11-18",
            "dates": ["2026-11-18"],
            "baskets": {
                "SZ50": {"daily": {"2026-11-18": {"net_yi": 0.0}}, "total_yi": 0.0},
                "HS300": {"daily": {"2026-11-18": {"net_yi": 0.0}}, "total_yi": 0.0},
            },
            "day_total": {"2026-11-18": 0.0},
            "grand_total_yi": 0.0,
        }
        clean = gates.sanitize_etf_flows(raw)
        self.assertTrue(clean["unsettled"])
        self.assertIsNone(clean["baskets"]["SZ50"]["daily"]["2026-11-18"]["net_yi"])
        self.assertIsNone(clean["grand_total_yi"])

    def test_h3_source_discontinuity_disclosure(self):
        cur = {"dnlimit_source": "em_dt_pool", "uplimit_source": "em_zt_pool", "algo": "v2.0-open"}
        prev = {"dnlimit_source": "updown_dnlimit", "uplimit_source": "updown_uplimit", "algo": "v2.0-open"}
        msg = gates.detect_source_discontinuity(cur, prev)
        self.assertIsNotNone(msg)
        self.assertIn("口径切换提示", msg)


if __name__ == "__main__":
    unittest.main()
