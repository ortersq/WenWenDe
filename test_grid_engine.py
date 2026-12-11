# -*- coding: utf-8 -*-
import unittest

from grid_engine import (
    advance_active_rung_offset,
    analyze_grid_regime,
    build_desired_grid_orders,
    compute_dynamic_grid_params,
    compute_grid_capital_split,
    compute_grid_rung_price,
    evaluate_grid_risk,
    reconcile_grid_orders,
)


def _make_candles(closes):
    out = []
    for i, cl in enumerate(closes):
        prev = closes[i - 1] if i > 0 else cl
        hi = max(prev, cl) * 1.012
        lo = min(prev, cl) * 0.988
        out.append({"h": hi, "l": lo, "c": cl})
    return out


class TestGridEngine(unittest.TestCase):
    def test_analyze_regime_bearish_and_step_bounds(self):
        # 持续阴跌：EMA8 明显低于 EMA24
        closes = [1800.0 - i * 18.0 for i in range(30)]
        regime = analyze_grid_regime(_make_candles(closes))
        self.assertEqual(regime["trend_bias"], "BEARISH")
        self.assertGreaterEqual(regime["step_pct"], 0.0060)
        self.assertLessEqual(regime["step_pct"], 0.0220)

    def test_bearish_grid_params_skew_more_sells_than_buys(self):
        regime = {"trend_bias": "BEARISH", "step_pct": 0.010}
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime=regime,
            levels_each_side=4,
            annual_funding_pct=5.0,
        )
        self.assertLess(params["buy_levels"], params["sell_levels"])
        self.assertGreater(params["buy_step_pct"], params["sell_step_pct"])
        self.assertLess(params["band_lower"], 1500.0)
        self.assertGreater(params["band_upper"], 1500.0)

    def test_desired_orders_strictly_maker_behind_bbo_and_capped_leverage(self):
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.010},
            levels_each_side=4,
            annual_funding_pct=0.0,
        )
        orders = build_desired_grid_orders(
            account_val_usd=1570.0,
            mark_px=1500.0,
            best_bid=1499.8,
            best_ask=1500.0,
            current_szi=0.0,
            grid_params=params,
            sz_decimals=4,
            max_leverage=1.5,
        )
        buys = [o for o in orders if o["is_buy"]]
        sells = [o for o in orders if not o["is_buy"]]
        self.assertTrue(len(buys) >= 3)
        self.assertTrue(len(sells) >= 3)
        for o in buys:
            self.assertLess(o["px"], 1500.0)
            self.assertGreaterEqual(o["notional_usd"], 10.5)
        for o in sells:
            self.assertGreater(o["px"], 1499.8)
            self.assertGreaterEqual(o["notional_usd"], 10.5)

    def test_inventory_cap_halts_new_increasing_orders_only_allows_reduce(self):
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.010},
            levels_each_side=4,
            annual_funding_pct=0.0,
        )
        # 已有接近 1.5x 上限的多单 (1.42 ETH * 1500 = $2130, 占 1570 * 1.5 = $2355 的 90.4%)
        orders = build_desired_grid_orders(
            account_val_usd=1570.0,
            mark_px=1500.0,
            best_bid=1499.8,
            best_ask=1500.0,
            current_szi=1.42,
            grid_params=params,
            sz_decimals=4,
            max_leverage=1.5,
        )
        buys = [o for o in orders if o["is_buy"]]
        sells = [o for o in orders if not o["is_buy"]]
        self.assertEqual(len(buys), 0)
        self.assertTrue(len(sells) >= 3)
        self.assertTrue(all(o["reduce_only"] for o in sells))

    def test_reconcile_grid_orders_keeps_matching_cancels_stale(self):
        existing = [
            {"oid": 101, "side": "B", "limitPx": "1485.0", "sz": "0.18"},
            {"oid": 102, "side": "B", "limitPx": "1410.0", "sz": "0.18"},
        ]
        desired = [
            {"side": "B", "is_buy": True, "px": 1485.1, "sz": 0.18, "notional_usd": 267.3, "reduce_only": False},
            {"side": "A", "is_buy": False, "px": 1515.0, "sz": 0.18, "notional_usd": 272.7, "reduce_only": False},
        ]
        diff = reconcile_grid_orders(existing_orders=existing, desired_orders=desired)
        self.assertEqual(len(diff["matched"]), 1)
        self.assertEqual(diff["matched"][0]["oid"], 101)
        self.assertEqual(len(diff["to_cancel"]), 1)
        self.assertEqual(diff["to_cancel"][0]["oid"], 102)
        self.assertEqual(len(diff["to_place"]), 1)
        self.assertEqual(diff["to_place"][0]["side"], "A")

    def test_risk_drawdown_stop_and_breakout_derisk(self):
        d1 = evaluate_grid_risk(
            now_ts=1000.0,
            mark_px=1420.0,
            account_val_usd=1490.0,
            peak_equity_usd=1600.0,  # 6.875% drawdown >= 6%
            margin_ratio=0.35,
            notional_leverage=1.2,
            liq_distance_pct=0.55,
            current_szi=0.5,
            anchor_px=1500.0,
            band_lower=1430.0,
            band_upper=1570.0,
            base_step_pct=0.01,
            price_move_30m_pct=0.01,
            price_move_2h_pct=0.02,
            out_of_band_since=None,
            last_recenter_ts=100.0,
            max_drawdown_pct=6.0,
        )
        self.assertEqual(d1["action"], "DRAWDOWN_STOP")

        d2 = evaluate_grid_risk(
            now_ts=1250.0,
            mark_px=1410.0,
            account_val_usd=1560.0,
            peak_equity_usd=1580.0,
            margin_ratio=0.35,
            notional_leverage=1.2,
            liq_distance_pct=0.55,
            current_szi=0.6,  # 向下破网仍持有多单
            anchor_px=1500.0,
            band_lower=1430.0,
            band_upper=1570.0,
            base_step_pct=0.01,
            price_move_30m_pct=0.015,
            price_move_2h_pct=0.03,
            out_of_band_since=1000.0,  # 250s >= 180s
            last_recenter_ts=100.0,
            max_drawdown_pct=6.0,
            breakout_confirm_sec=180,
        )
        self.assertEqual(d2["action"], "BREAKOUT_DERISK")

    def test_grid_capital_split_1500u(self):
        sp = compute_grid_capital_split(total_capital_usd=1500.0, reserve_cfg="auto")
        self.assertEqual(sp["arb_reserve_usd"], 480.0)
        self.assertEqual(sp["target_hl_usd"], 1020.0)
        sp_manual = compute_grid_capital_split(total_capital_usd=1500.0, reserve_cfg="10")
        self.assertEqual(sp_manual["arb_reserve_usd"], 10.0)
        self.assertEqual(sp_manual["target_hl_usd"], 1490.0)

    def test_rung_stepping_prevents_rebuy_and_places_one_step_take_profit(self):
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.010},
            levels_each_side=4,
            annual_funding_pct=0.0,
        )
        rung_minus1_px = compute_grid_rung_price(
            1500.0, -1, params["buy_step_pct"], params["sell_step_pct"]
        )
        # 价格跌到 -1 档 ($1485) 成交后推进中心档位至 -1
        next_offset = advance_active_rung_offset(
            prev_offset=0,
            anchor_px=1500.0,
            buy_step_pct=params["buy_step_pct"],
            sell_step_pct=params["sell_step_pct"],
            mark_px=rung_minus1_px,
            prev_szi=0.0,
            current_szi=0.18,
        )
        self.assertEqual(next_offset, -1)

        # 价格小幅回弹到 $1492（未到 $1500 止盈位）：既不重买 -1 档，又在 rung 0 ($1500) 挂出 +1 档止盈卖单
        orders = build_desired_grid_orders(
            account_val_usd=1065.0,
            mark_px=1492.0,
            best_bid=1491.8,
            best_ask=1492.2,
            current_szi=0.18,
            grid_params=params,
            sz_decimals=4,
            max_leverage=1.5,
            active_rung_offset=next_offset,
        )
        buys = [o for o in orders if o["is_buy"]]
        sells = [o for o in orders if not o["is_buy"]]
        self.assertTrue(all(o["rung_idx"] <= -2 for o in buys))
        self.assertTrue(all(o["px"] < rung_minus1_px - 5.0 for o in buys))
        self.assertEqual(sells[0]["rung_idx"], 0)
        self.assertAlmostEqual(sells[0]["px"], 1500.0, delta=0.5)

    def test_wick_fill_advances_offset_via_szi_delta_even_if_price_reverted(self):
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.010},
            levels_each_side=4,
            annual_funding_pct=0.0,
        )
        # 轮询间隙插针打穿 $1485 成交买单并迅速弹回 $1494
        offset_after_buy_wick = advance_active_rung_offset(
            prev_offset=0,
            anchor_px=1500.0,
            buy_step_pct=params["buy_step_pct"],
            sell_step_pct=params["sell_step_pct"],
            mark_px=1494.0,
            prev_szi=0.0,
            current_szi=0.18,
        )
        self.assertEqual(offset_after_buy_wick, -1)

        # 随后向上插针触发 rung 0 止盈平仓后回到空仓，档位恢复为 0
        offset_after_tp_wick = advance_active_rung_offset(
            prev_offset=-1,
            anchor_px=1500.0,
            buy_step_pct=params["buy_step_pct"],
            sell_step_pct=params["sell_step_pct"],
            mark_px=1494.0,
            prev_szi=0.18,
            current_szi=0.0,
        )
        self.assertEqual(offset_after_tp_wick, 0)


if __name__ == "__main__":
    unittest.main()
