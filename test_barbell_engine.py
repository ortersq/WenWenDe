# -*- coding: utf-8 -*-
import unittest

from barbell_engine import (
    compute_barbell_capital_split,
    compute_barbell_indicators,
    evaluate_barbell_signal,
    normalize_barbell_coin,
    round_barbell_sz,
)


def _make_candles(closes, spread=0.005):
    return [
        {"h": cl * (1.0 + spread), "l": cl * (1.0 - spread), "c": cl}
        for cl in closes
    ]


class TestBarbellEngine(unittest.TestCase):
    def test_normalization_and_capital_split(self):
        self.assertEqual(normalize_barbell_coin("sol"), "SOL")
        self.assertEqual(normalize_barbell_coin("gold"), "PAXG")
        self.assertEqual(normalize_barbell_coin("WBTC"), "BTC")
        self.assertEqual(normalize_barbell_coin("unknown"), "SOL")
        self.assertAlmostEqual(round_barbell_sz(1.2399, 2), 1.23)

        # Disabled -> 100% Cash Cow
        off = compute_barbell_capital_split(
            total_capital_usd=2000.0,
            barbell_enabled=False,
            barbell_alloc_pct=20.0,
            cash_cow_stable_pct=0.0,
            cash_cow_hedged_pct=78.0,
            cash_cow_hl_pct=22.0,
        )
        self.assertEqual(off["barbell_enabled"], 0.0)
        self.assertAlmostEqual(off["cash_cow_usd"], 2000.0)
        self.assertEqual(off["barbell_budget_usd"], 0.0)
        self.assertAlmostEqual(off["effective_hedged_lp_pct"], 78.0)

        # Enabled 20% Barbell + 80% Cash Cow (0/78/22 inside Cash Cow)
        split = compute_barbell_capital_split(
            total_capital_usd=2000.0,
            barbell_enabled=True,
            barbell_alloc_pct=20.0,
            cash_cow_stable_pct=0.0,
            cash_cow_hedged_pct=78.0,
            cash_cow_hl_pct=22.0,
        )
        self.assertEqual(split["barbell_enabled"], 1.0)
        self.assertAlmostEqual(split["barbell_budget_usd"], 400.0)
        self.assertAlmostEqual(split["cash_cow_usd"], 1600.0)
        self.assertAlmostEqual(split["effective_hedged_lp_pct"], 62.4)
        self.assertAlmostEqual(split["effective_cash_cow_hl_pct"], 17.6)
        self.assertAlmostEqual(split["effective_total_hl_pct"], 37.6)

    def test_donchian_breakout_open_long_and_open_short(self):
        # Bullish breakout
        bull_closes = [100.0 + i * 0.6 for i in range(28)] + [125.0]
        ind_bull = compute_barbell_indicators(_make_candles(bull_closes, spread=0.004), lookback=20)
        self.assertTrue(ind_bull["ready"])
        self.assertEqual(ind_bull["trend_bias"], "BULLISH")

        sig_long = evaluate_barbell_signal(
            enabled=True,
            now_ts=10000.0,
            mark_px=126.0,
            indicators=ind_bull,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=0.0,
            sz_decimals=2,
        )
        self.assertEqual(sig_long["action"], "OPEN_LONG")
        self.assertGreater(sig_long["target_szi"], 10.0)
        self.assertLess(sig_long["stop_px"], 126.0)

        # Bearish breakdown
        bear_closes = [140.0 - i * 0.7 for i in range(28)] + [108.0]
        ind_bear = compute_barbell_indicators(_make_candles(bear_closes, spread=0.004), lookback=20)
        self.assertTrue(ind_bear["ready"])
        self.assertEqual(ind_bear["trend_bias"], "BEARISH")

        sig_short = evaluate_barbell_signal(
            enabled=True,
            now_ts=10000.0,
            mark_px=107.0,
            indicators=ind_bear,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=0.0,
            sz_decimals=2,
        )
        self.assertEqual(sig_short["action"], "OPEN_SHORT")
        self.assertLess(sig_short["target_szi"], -10.0)
        self.assertGreater(sig_short["stop_px"], 107.0)

    def test_trailing_stop_profit_lock_hard_stop_and_budget_cap(self):
        bull_closes = [100.0 + i * 0.5 for i in range(28)]
        ind = compute_barbell_indicators(_make_candles(bull_closes, spread=0.005), lookback=20)

        # 1) Price pumps from 115 -> 132: trailing stop ratchets above entry_px
        hold = evaluate_barbell_signal(
            enabled=True,
            now_ts=11000.0,
            mark_px=132.0,
            indicators=ind,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=14.0,
            entry_px=115.0,
            unrealized_pnl_usd=238.0,
            peak_px=115.0,
            stop_px=112.0,
        )
        self.assertEqual(hold["action"], "HOLD")
        self.assertGreater(hold["stop_px"], 115.0)
        self.assertEqual(hold["peak_px"], 132.0)

        # 2) Pulls back below Chandelier trail -> CLOSE_TRAIL (profit lock) + cooldown
        trail_exit = evaluate_barbell_signal(
            enabled=True,
            now_ts=12000.0,
            mark_px=hold["stop_px"] - 0.1,
            indicators=ind,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=14.0,
            entry_px=115.0,
            unrealized_pnl_usd=180.0,
            peak_px=hold["peak_px"],
            stop_px=hold["stop_px"],
        )
        self.assertEqual(trail_exit["action"], "CLOSE_TRAIL")
        self.assertEqual(trail_exit["target_szi"], 0.0)
        self.assertGreater(trail_exit["cooldown_until_ts"], 12000.0)

        # 3) Budget cap (-35% of $400 = -$140) forces CLOSE_BUDGET_CAP immediately
        cap_exit = evaluate_barbell_signal(
            enabled=True,
            now_ts=13000.0,
            mark_px=112.5,
            indicators=ind,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=14.0,
            entry_px=115.0,
            unrealized_pnl_usd=-145.0,
            peak_px=115.0,
            stop_px=110.0,
            max_budget_loss_pct=35.0,
        )
        self.assertEqual(cap_exit["action"], "CLOSE_BUDGET_CAP")
        self.assertEqual(cap_exit["target_szi"], 0.0)

        # 4) Cooldown blocks new entry until expired
        cd = evaluate_barbell_signal(
            enabled=True,
            now_ts=13100.0,
            mark_px=140.0,
            indicators=ind,
            budget_usd=400.0,
            leverage=5.0,
            current_szi=0.0,
            cooldown_until_ts=16600.0,
        )
        self.assertEqual(cd["action"], "COOLDOWN")
        self.assertEqual(cd["target_szi"], 0.0)

        # 5) Turning Barbell OFF closes any remaining isolated position safely
        close_off = evaluate_barbell_signal(
            enabled=False,
            now_ts=14000.0,
            mark_px=118.0,
            indicators=ind,
            budget_usd=400.0,
            current_szi=5.0,
        )
        self.assertEqual(close_off["action"], "CLOSE_DISABLED")
        self.assertEqual(close_off["target_szi"], 0.0)


if __name__ == "__main__":
    unittest.main()
