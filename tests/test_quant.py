"""单元测试：可回放温度计、严格 T+1 回测引擎（含一字板/止损/移动止盈）与三船选股卡渲染。"""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from xzd.quant import backtest as qbt
from xzd.quant import render as qren
from xzd.quant import temperature as qt


class TestQuantEngine(unittest.TestCase):
    def test_backtest_skips_one_word_limit_up_and_applies_stop_loss(self):
        # T=0 收10.0；T+1 一字涨停开11.0/高11.0/低11.0 -> 必须跳过（返回 None）
        o = np.array([10.0, 11.0, 11.5, 11.2], dtype=float)
        h = np.array([10.1, 11.0, 11.6, 11.3], dtype=float)
        l = np.array([9.9,  11.0, 11.4, 11.0], dtype=float)
        c = np.array([10.0, 11.0, 11.5, 11.2], dtype=float)
        self.assertIsNone(qbt._sim_trade_fixed(o, h, l, c, 0, 2, 10.0))

        # 正常 T+1 开10.0，T+2 暴跌触及 -7% 止损（盘中低9.1）-> 应在 T+2 触发止损而非扛到期末
        o2 = np.array([10.0, 10.0, 9.8, 8.0, 8.0], dtype=float)
        h2 = np.array([10.1, 10.2, 9.9, 8.2, 8.1], dtype=float)
        l2 = np.array([9.9,  9.9,  9.1, 7.9, 7.8], dtype=float)
        c2 = np.array([10.0, 10.1, 9.2, 8.0, 8.0], dtype=float)
        res = qbt._sim_trade_exit_rule(o2, h2, l2, c2, None, 0, max_hold=3, lim_pct=10.0, stop_loss=-0.07)
        self.assertIsNotNone(res)
        ret, hdays, reason = res
        self.assertEqual(reason, "止损")
        self.assertEqual(hdays, 1)
        self.assertAlmostEqual(ret, -7.2, places=1)  # -7.0% - 0.2% cost

    def test_backtest_defers_exit_on_one_word_limit_down(self):
        # T+1 开10.0买，T+2(卖出日) 一字跌停 9.0 卖不出 -> 顺延到 T+3 收 8.5 卖出
        o = np.array([10.0, 10.0, 9.0, 8.8], dtype=float)
        h = np.array([10.1, 10.2, 9.0, 8.9], dtype=float)
        l = np.array([9.9,  9.9,  9.0, 8.4], dtype=float)
        c = np.array([10.0, 10.0, 9.0, 8.5], dtype=float)
        res = qbt._sim_trade_fixed(o, h, l, c, 0, 1, 10.0)
        self.assertIsNotNone(res)
        ret, hdays = res
        self.assertEqual(hdays, 2)
        self.assertAlmostEqual(ret, -15.2, places=1)

    def test_temperature_zones_and_render_pick_card(self):
        self.assertEqual(qt.zone_of(12.0), "冰点")
        self.assertEqual(qt.zone_of(35.0), "低温")
        self.assertEqual(qt.zone_of(55.0), "常温")
        self.assertEqual(qt.zone_of(72.0), "偏热")
        self.assertEqual(qt.zone_of(88.0), "过热")

        sample = {
            "mode": "eod", "mode_label": "早8点收盘确认版", "date": "2026-12-11",
            "captured_at": "2026-12-11 15:00", "generated_at": "2026-12-12 17:30:00",
            "market": {"temperature": 52.0, "temp_ma5": 50.1, "zone": "常温", "trend": "震荡",
                       "up_ratio": 51.0, "above_ma20": 54.0, "above_ma60": 48.0, "n_uplimit": 55,
                       "n_dnlimit": 8, "amount_yi": 16500, "vol_ratio": 1.05, "zone_cap": 60,
                       "per_stock_pct": 15, "zone_history": {"days": 100, "fwd5": {"win": 55.0, "mean": 0.8}, "fwd20": {"win": 60.0, "mean": 2.1}}},
            "sectors": {"strong": [], "low_start": [], "avoid": [], "total": 80},
            "sector_model_meta": {"n_industries": 80, "oos_20d": {"ic": 0.08, "ls_mean": 2.1}},
            "boats": {"short": {"boat": "短线船", "horizon": "1–5日", "active": False, "signals": []},
                      "swing": {"boat": "波段船", "horizon": "3–20日", "active": False, "signals": []},
                      "mid": {"boat": "中线船", "horizon": "1–3月", "active": False, "signals": []}},
            "featured": [], "watchlist": [], "matrix_rows": [], "dropped_signals": [],
        }
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "pick.html"
            qren.render_pick_html(sample, out)
            txt = out.read_text(encoding="utf-8")
            self.assertNotIn("/*__DATA__*/{}", txt)
            self.assertIn("2026-12-11", txt)

    def test_m1_quality_blocks_negative_eps_and_distorted_roe(self):
        from xzd.quant import boats as qb
        idx = pd.Index(["2026-12-11"])
        cols = pd.Index(["sh688192", "sz003010"])
        U = pd.DataFrame([[True, True]], index=idx, columns=cols)
        IR = pd.DataFrame([[0.8, 0.8]], index=idx, columns=cols)
        F = {
            "_close": pd.DataFrame([[60.0, 35.0]], index=idx, columns=cols),
            "ma60": pd.DataFrame([[55.0, 30.0]], index=idx, columns=cols),
            "ma120": pd.DataFrame([[50.0, 28.0]], index=idx, columns=cols),
            "ret120": pd.DataFrame([[20.0, 25.0]], index=idx, columns=cols),
            "vol60": pd.DataFrame([[25.0, 25.0]], index=idx, columns=cols),
            "roe_ann": pd.DataFrame([[153.9, 38.3]], index=idx, columns=cols),  # 153.9% 失真假高ROE
            "eps": pd.DataFrame([[-0.5, 1.2]], index=idx, columns=cols),         # -0.5 未盈利
            "yoy_rev": pd.DataFrame([[50.0, 30.0]], index=idx, columns=cols),
            "yoy_np": pd.DataFrame([[700.0, 120.0]], index=idx, columns=cols),
        }
        cond, _ = qb.m_quality(F, U, IR)
        self.assertFalse(bool(cond.loc["2026-12-11", "sh688192"]))


if __name__ == "__main__":
    unittest.main()
