"""测试卡片数据合成与 HTML 模板注入（确保 trend.ratio 保留、null 安全）。"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.engine import rules
from xzd.render import card_builder
from xzd.schema import empty_snapshot


class TestRender(unittest.TestCase):
    def test_build_card_data_preserves_trend_ratio_and_renders_html(self):
        snap = empty_snapshot("2026-11-09")
        snap["indices"]["sh000001"] = {"name": "上证指数", "close": 3660.79, "pct": 0.32}
        sig = {
            "date": "2026-11-09", "algo": "v2.0-open", "si": 62.5, "state": "NORMAL",
            "trend_confirmed": True, "consecutive_confirmed": False, "state_reason": "正常区间",
            "sh_pct": 0.32, "up_ratio": 45.2, "uplimit": 50, "dnlimit": 1,
            "factors": {"S1": 8.0, "S2": 4.5, "S3": 5.5, "S4": 6.5, "S5": 6.0, "S6": 5.5},
            "factor_contrib": {"S1": 16.0, "S2": 9.0, "S3": 8.25, "S4": 13.0, "S5": 9.0, "S6": 5.5},
            "thr": {"p15": 30.0, "hot": 70.0, "p85": 80.0},
            "thr_note": "先验阈值",
            "z_factor": {"status": "无信号"},
            "weekly_ma5": {"week_end_date": "2026-11-06", "wma5": 3650.0, "status": "初站上待确认", "dist_pct": 0.3},
        }
        hist = [dict(sig)]
        dec = rules.evaluate_all_rules(snap, sig, mode="compliant")
        cdata = card_builder.build_card_data(snap, sig, dec, hist, card_date="2026-11-10", mode="compliant")

        self.assertEqual(cdata["trend"][0]["ratio"], 45.2)
        self.assertEqual(cdata["mode"], "compliant")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "test.html"
            card_builder.render_html(cdata, out)
            txt = out.read_text(encoding="utf-8")
            self.assertNotIn("/*__DATA__*/{}", txt)
            self.assertIn("62.5", txt)


if __name__ == "__main__":
    unittest.main()
