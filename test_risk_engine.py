# -*- coding: utf-8 -*-
import unittest
from risk_engine import (
    compute_adaptive_eth_range_from_candles,
    evaluate_autonomous_risk,
    normalize_external_candles,
)


def _make_candles(closes, spread=0.004):
    res = []
    for cl in closes:
        res.append({"h": str(cl * (1 + spread)), "l": str(cl * (1 - spread)), "c": str(cl)})
    return res


class TestRiskEngine(unittest.TestCase):
    def test_adaptive_range_manual_override(self):
        pct, reason = compute_adaptive_eth_range_from_candles([], "0.18")
        self.assertAlmostEqual(pct, 0.18)
        self.assertIn("18%", reason)

        pct_pct, _ = compute_adaptive_eth_range_from_candles([], "25")
        self.assertAlmostEqual(pct_pct, 0.25)

    def test_adaptive_range_high_volatility_selects_20pct(self):
        # 7d 大幅下跌，振幅 > 20%
        closes = [1700 - i * 10 for i in range(42)]
        pct, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.01), "auto")
        self.assertEqual(pct, 0.20)

    def test_adaptive_range_calm_market_selects_12pct(self):
        # 低波动窄幅震荡 (振幅 ~3%)
        closes = [1400 + ((i % 4) - 1.5) * 6 for i in range(42)]
        pct, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.002), "auto")
        self.assertEqual(pct, 0.12)

    def test_emergency_fast_hedge_bypasses_normal_cooldown(self):
        decision = evaluate_autonomous_risk(
            now_ts=1000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=80.0,  # > 525 * 0.12 = 63
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0001,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=20.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=940.0,  # 仅 60s (< 300s normal cooldown, >= 45s fast lock)
            trades_24h_count=2,
        )
        self.assertEqual(decision["hedge_action"], "EMERGENCY_FAST")
        self.assertIsNone(decision["emergency_reason"])

    def test_auto_recenter_triggers_only_after_confirm_window(self):
        base_kwargs = dict(
            lp_in_range=False,
            lp_val_usd=525.0,
            delta_usd=0.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.003,
            margin_ratio=0.48,
            arb_idle_usdc=10.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
        )
        # 第 5 分钟不急着重开（防假突破）
        d1 = evaluate_autonomous_risk(now_ts=1300.0, out_of_range_since=1000.0, **base_kwargs)
        self.assertFalse(d1["recenter_eth"])

        # 持续出圈 >= 15 分钟 (900s) 后触发全自动重开
        d2 = evaluate_autonomous_risk(now_ts=1950.0, out_of_range_since=1000.0, **base_kwargs)
        self.assertTrue(d2["recenter_eth"])

    def test_black_swan_depeg_and_margin_rescue(self):
        # 保证金 >= 78% 且钱包有闲置 USDC -> 自动跨链追保
        d_rescue = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.80,
            arb_idle_usdc=50.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            last_margin_rescue_ts=0.0,
        )
        self.assertGreaterEqual(d_rescue["rescue_deposit_usdc"], 40.0)
        self.assertIsNone(d_rescue["emergency_reason"])

        # 稳定币连续 3 次脱锚 >= 1.5% -> 触发黑天鹅全自动避险撤离
        d_depeg = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=False,
            stable_price=0.975,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=50.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=2,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            last_margin_rescue_ts=0.0,
        )
        self.assertIsNotNone(d_depeg["emergency_reason"])
        self.assertIn("STABLECOIN_DEPEG", d_depeg["emergency_reason"])

    def test_margin_critical_and_extreme_divergence_and_stable_recenter(self):
        d_crit = evaluate_autonomous_risk(
            now_ts=3000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.87,
            arb_idle_usdc=50.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
        )
        self.assertIsNotNone(d_crit["emergency_reason"])
        self.assertIn("MARGIN_CRITICAL", d_crit["emergency_reason"])

        d_div = evaluate_autonomous_risk(
            now_ts=4000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=25.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.042,
            margin_ratio=0.50,
            arb_idle_usdc=20.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=3650.0,  # > 300s
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
        )
        self.assertIsNotNone(d_div["emergency_reason"])
        self.assertIn("EXTREME_DIVERGENCE", d_div["emergency_reason"])

        d_stable = evaluate_autonomous_risk(
            now_ts=5000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=0.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=False,
            stable_price=1.0012,
            price_divergence=0.001,
            margin_ratio=0.45,
            arb_idle_usdc=20.0,
            out_of_range_since=None,
            stable_oor_since=3100.0,  # 1900s >= 1800s
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
        )
        self.assertTrue(d_stable["recenter_stable"])

    def test_external_candle_normalization_for_fallback_feeds(self):
        bn = [[1700000000000, "1400", "1450", "1390", "1440", "100"]] * 8
        norm_bn = normalize_external_candles("binance", bn)
        self.assertEqual(len(norm_bn), 8)
        self.assertEqual(norm_bn[0]["c"], 1440.0)

        okx = {
            "code": "0",
            "data": [
                ["1700014400000", "1410", "1425", "1400", "1420", "100"],
                ["1700000000000", "1400", "1415", "1395", "1410", "90"],
            ],
        }
        norm_okx = normalize_external_candles("okx", okx)
        self.assertEqual(len(norm_okx), 2)
        self.assertEqual(norm_okx[0]["c"], 1410.0)
        self.assertEqual(norm_okx[1]["c"], 1420.0)


if __name__ == "__main__":
    unittest.main()
