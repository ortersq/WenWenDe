# -*- coding: utf-8 -*-
import unittest

from grid_engine import (
    advance_active_rung_offset,
    allocate_dual_grid_budgets,
    analyze_grid_regime,
    analyze_l2_microstructure,
    build_desired_grid_orders,
    compute_drawdown_throttle,
    compute_dual_weight_shift,
    compute_dynamic_grid_params,
    compute_grid_capital_split,
    compute_grid_rung_price,
    evaluate_grid_risk,
    evaluate_halted_recovery,
    evaluate_trailing_profit_lock,
    reconcile_grid_orders,
    seed_price_history_from_candles,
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

    def test_front_loaded_rung_sizing_cuts_deep_crash_inventory_without_shrinking_rung1(self):
        params = compute_dynamic_grid_params(
            anchor_px=1500.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.008},
            levels_each_side=4,
            annual_funding_pct=0.0,
        )
        orders = build_desired_grid_orders(
            account_val_usd=1056.0,
            mark_px=1500.0,
            best_bid=1499.8,
            best_ask=1500.2,
            current_szi=0.0,
            grid_params=params,
            sz_decimals=4,
            max_leverage=1.5,
        )
        buys = sorted([o for o in orders if o["is_buy"]], key=lambda x: x["level_idx"])
        self.assertEqual(len(buys), 4)
        # 1 档保持高仓位吃高频盈利，深档位 (3/4档) 逐级缩量降低接飞刀回撤
        self.assertGreater(buys[0]["notional_usd"], buys[2]["notional_usd"])
        self.assertGreater(buys[2]["notional_usd"], buys[3]["notional_usd"])

    def test_earlier_shock_brake_and_light_inventory_recenter(self):
        # 30 分钟急跌 3.2% (>= 3.0%) 立即开启防飞刀刹车，仅冻结新开仓
        d_shock = evaluate_grid_risk(
            now_ts=2000.0,
            mark_px=1470.0,
            account_val_usd=1056.0,
            peak_equity_usd=1058.0,
            margin_ratio=0.05,
            notional_leverage=0.25,
            liq_distance_pct=None,
            current_szi=0.18,
            anchor_px=1493.7,
            band_lower=1449.8,
            band_upper=1537.6,
            base_step_pct=0.0066,
            price_move_30m_pct=0.032,
            price_move_2h_pct=0.035,
            out_of_band_since=None,
            last_recenter_ts=500.0,
            max_drawdown_pct=6.0,
            max_leverage=1.5,
        )
        self.assertTrue(d_shock["shock_hold"])
        self.assertTrue(d_shock["halt_buy_open"])

        # 轻仓且偏离 ~1.43% (>= max(1.2%, 2.1*0.66%=1.386%)) 触发平滑重锚
        d_recenter = evaluate_grid_risk(
            now_ts=2000.0,
            mark_px=1472.3,
            account_val_usd=1056.0,
            peak_equity_usd=1058.0,
            margin_ratio=0.05,
            notional_leverage=0.25,
            liq_distance_pct=None,
            current_szi=0.18,
            anchor_px=1493.7,
            band_lower=1449.8,
            band_upper=1537.6,
            base_step_pct=0.0066,
            price_move_30m_pct=0.008,
            price_move_2h_pct=0.012,
            out_of_band_since=None,
            last_recenter_ts=500.0,
            max_drawdown_pct=6.0,
            max_leverage=1.5,
        )
        self.assertEqual(d_recenter["action"], "RECENTER_GRID")

    def test_extract_new_grid_fills_and_format_tg_message(self):
        from grid_engine import extract_new_grid_fills, format_grid_fill_tg_message

        seen = set()
        hist = [
            {"tid": 1001, "time": 1000, "coin": "ETH", "side": "B", "px": "1453.7", "sz": "0.1771", "fee": "0.0386", "closedPnl": "0.0"},
            {"tid": 1002, "time": 2000, "coin": "BTC", "side": "A", "px": "47500", "sz": "0.01", "fee": "0.1", "closedPnl": "1.0"},
        ]
        # 启动初始化：记录已有成交，不重复发历史通知
        init_fills = extract_new_grid_fills(fills=hist, coin="ETH", seen_keys=seen, initialized=False)
        self.assertEqual(init_fills, [])
        self.assertIn("tid:1001", seen)
        self.assertNotIn("tid:1002", seen)

        # 新增一笔卖单止盈成交
        new_batch = hist + [
            {"tid": 1003, "time": 3000, "coin": "ETH", "side": "A", "px": "1488.8", "sz": "0.1731", "fee": "0.0387", "closedPnl": "6.0758", "dir": "Close Long"},
        ]
        delta = extract_new_grid_fills(fills=new_batch, coin="ETH", seen_keys=seen, initialized=True)
        self.assertEqual(len(delta), 1)
        self.assertEqual(delta[0]["tid"], 1003)
        # 再次轮询同一批成交不再重复触发
        self.assertEqual(extract_new_grid_fills(fills=new_batch, coin="ETH", seen_keys=seen, initialized=True), [])

        msg = format_grid_fill_tg_message(
            fill=delta[0],
            coin="ETH",
            current_szi=0.004,
            entry_px=1453.7,
            notional_leverage=0.01,
            account_val_usd=1056.66,
            realized_24h_usd=6.08,
        )
        self.assertIn("网格止盈平仓成交", msg)
        self.assertIn("$1488.80", msg)
        self.assertIn("+6.0758 USDC", msg)

    def test_l2_microstructure_imbalance_and_spread_guard(self):
        # 正常盘口：双边允许挂单
        normal = analyze_l2_microstructure(
            [
                [{"px": "1499.8", "sz": "10.0"}, {"px": "1499.5", "sz": "15.0"}],
                [{"px": "1500.0", "sz": "10.0"}, {"px": "1500.3", "sz": "15.0"}],
            ]
        )
        self.assertFalse(normal["halt_buy_open"])
        self.assertFalse(normal["halt_sell_open"])

        # 卖压砸盘失衡 (ask_depth >= 3.2x bid_depth)：只冻结接飞刀买单，不阻断卖出
        dump_book = analyze_l2_microstructure(
            [
                [{"px": "1499.8", "sz": "2.0"}, {"px": "1499.5", "sz": "3.0"}],
                [{"px": "1500.0", "sz": "15.0"}, {"px": "1500.3", "sz": "25.0"}],
            ]
        )
        self.assertTrue(dump_book["halt_buy_open"])
        self.assertFalse(dump_book["halt_sell_open"])

        # 点差异常扩大 (>= 0.15%)：流动性枯竭，双边暂停新开仓
        wide_spread = analyze_l2_microstructure(
            [
                [{"px": "1497.0", "sz": "10.0"}],
                [{"px": "1500.0", "sz": "10.0"}],
            ]
        )
        self.assertTrue(wide_spread["halt_buy_open"])
        self.assertTrue(wide_spread["halt_sell_open"])

    def test_news_spike_1m_5m_shock_brake_and_adverse_pre_cut(self):
        # 1 分钟突然异动 0.95% (>= 0.85%) 立即触发脉冲刹车
        d_1m = evaluate_grid_risk(
            now_ts=3000.0,
            mark_px=1485.0,
            account_val_usd=1056.0,
            peak_equity_usd=1060.0,
            margin_ratio=0.05,
            notional_leverage=0.25,
            liq_distance_pct=None,
            current_szi=0.18,
            anchor_px=1493.7,
            band_lower=1449.8,
            band_upper=1537.6,
            base_step_pct=0.008,
            price_move_30m_pct=0.01,
            price_move_2h_pct=0.015,
            out_of_band_since=None,
            last_recenter_ts=500.0,
            max_drawdown_pct=3.5,
            max_leverage=1.5,
            price_move_1m_pct=0.0095,
            price_move_5m_pct=0.011,
            unrealized_pnl_usd=-4.0,
        )
        self.assertTrue(d_1m["shock_hold"])
        self.assertTrue(d_1m["halt_buy_open"])
        self.assertEqual(d_1m["action"], "RUN")

        # 5 分钟暴跌 1.8% 且重仓逆势浮亏 -$20（超过 -3.5% 硬止损的一半预控线）：立即半仓预止损
        d_pre_cut = evaluate_grid_risk(
            now_ts=3000.0,
            mark_px=1465.0,
            account_val_usd=1056.0,
            peak_equity_usd=1065.0,  # 当前仅回撤 0.85%，尚未触发 -3.5%
            margin_ratio=0.15,
            notional_leverage=0.65,  # inv_ratio = 0.65 / 1.5 = 43.3% >= 30%
            liq_distance_pct=0.65,
            current_szi=0.47,
            anchor_px=1493.7,
            band_lower=1449.8,
            band_upper=1537.6,
            base_step_pct=0.008,
            price_move_30m_pct=0.02,
            price_move_2h_pct=0.025,
            out_of_band_since=None,
            last_recenter_ts=500.0,
            max_drawdown_pct=3.5,
            max_leverage=1.5,
            price_move_1m_pct=0.005,
            price_move_5m_pct=0.018,
            unrealized_pnl_usd=-20.0,
        )
        self.assertEqual(d_pre_cut["action"], "ADVERSE_PRE_CUT")

    def test_black_swan_deep_breakout_bypasses_wait_timer(self):
        # 黑天鹅瞬间砸穿网格下沿 > 2x 格距，即使 out_of_band_since=None (0秒) 也立刻触发 BREAKOUT_DERISK
        d_swan = evaluate_grid_risk(
            now_ts=4000.0,
            mark_px=1410.0,  # band_lower=1450, 2*0.008=1.6% -> 1426.8 以下直接触发
            account_val_usd=1040.0,
            peak_equity_usd=1060.0,
            margin_ratio=0.12,
            notional_leverage=0.45,
            liq_distance_pct=0.70,
            current_szi=0.33,
            anchor_px=1495.0,
            band_lower=1450.0,
            band_upper=1540.0,
            base_step_pct=0.008,
            price_move_30m_pct=0.035,
            price_move_2h_pct=0.045,
            out_of_band_since=None,
            last_recenter_ts=500.0,
            max_drawdown_pct=3.5,
            max_leverage=1.5,
            breakout_confirm_sec=180,
        )
        self.assertEqual(d_swan["action"], "BREAKOUT_DERISK")

    def test_inner_dense_micro_grid_and_funding_carry_bias(self):
        # 内密外疏结构：1档紧凑 (0.62x * 0.8% ≈ 0.496%) 抓高频，外档逐级拉宽
        params = compute_dynamic_grid_params(
            anchor_px=2000.0,
            regime={"trend_bias": "NEUTRAL", "step_pct": 0.008},
            levels_each_side=5,
            annual_funding_pct=15.0,  # 高正费率：贴近做空收费
            inner_dense=True,
        )
        self.assertLess(params["sell_step_pct"], params["buy_step_pct"])
        rung1_buy = compute_grid_rung_price(2000.0, -1, params["buy_step_pct"], params["sell_step_pct"], inner_dense=True)
        rung5_buy = compute_grid_rung_price(2000.0, -5, params["buy_step_pct"], params["sell_step_pct"], inner_dense=True)
        rung1_gap = (2000.0 - rung1_buy) / 2000.0
        rung4_to_5_gap = (
            compute_grid_rung_price(2000.0, -4, params["buy_step_pct"], params["sell_step_pct"], inner_dense=True)
            - rung5_buy
        ) / 2000.0
        self.assertGreaterEqual(rung1_gap, 0.0038)
        self.assertLess(rung1_gap, 0.0065)
        self.assertGreater(rung4_to_5_gap, rung1_gap * 2.0)

    def test_trailing_profit_lock_prevents_round_trip(self):
        # 浮盈曾达 $7.20 (>= max($3, $1000*0.45%=$4.50))，尚未触发平仓
        armed = evaluate_trailing_profit_lock(
            current_szi=0.25,
            mark_px=2000.0,
            unrealized_pnl_usd=7.20,
            peak_unrealized_usd=0.0,
            allocated_equity_usd=1000.0,
        )
        self.assertFalse(armed["should_lock"])
        self.assertEqual(armed["next_peak_unrealized_usd"], 7.20)

        # 回吐 >= 48% 跌回 $3.60 (<= 7.20 * 0.52 = 3.744) -> 立刻锁盈平仓 60%
        triggered = evaluate_trailing_profit_lock(
            current_szi=0.25,
            mark_px=1985.0,
            unrealized_pnl_usd=3.60,
            peak_unrealized_usd=armed["next_peak_unrealized_usd"],
            allocated_equity_usd=1000.0,
        )
        self.assertTrue(triggered["should_lock"])
        self.assertEqual(triggered["close_fraction"], 0.60)
        self.assertEqual(triggered["next_peak_unrealized_usd"], 0.0)

    def test_halted_recovery_requires_cooldown_and_calm_market(self):
        # 冷却不足 2h -> 不恢复
        early = evaluate_halted_recovery(
            now_ts=10000.0,
            halted_since_ts=5000.0,
            cooldown_sec=7200,
            price_move_5m_pct=0.003,
            price_move_30m_pct=0.008,
            l2_spread_pct=0.0002,
        )
        self.assertFalse(early["should_resume"])

        # 冷却 >= 2h 但 30m 仍剧烈波动 (>= 2.2%) -> 不恢复
        volatile = evaluate_halted_recovery(
            now_ts=13000.0,
            halted_since_ts=5000.0,
            cooldown_sec=7200,
            price_move_5m_pct=0.006,
            price_move_30m_pct=0.025,
            l2_spread_pct=0.0002,
        )
        self.assertFalse(volatile["should_resume"])

        # 冷却 >= 2h 且市场平复 -> 以 70% 轻杠杆试探自恢复
        calm = evaluate_halted_recovery(
            now_ts=13000.0,
            halted_since_ts=5000.0,
            cooldown_sec=7200,
            price_move_5m_pct=0.004,
            price_move_30m_pct=0.011,
            l2_spread_pct=0.0003,
        )
        self.assertTrue(calm["should_resume"])
        self.assertEqual(calm["temp_leverage_scale"], 0.70)

    def test_lean_capital_split_and_dual_coin_portfolio_allocation(self):
        lean = compute_grid_capital_split(total_capital_usd=1550.0, reserve_cfg="lean")
        self.assertAlmostEqual(lean["arb_reserve_usd"], 85.25, delta=0.5)
        self.assertAlmostEqual(lean["target_hl_usd"], 1464.75, delta=0.5)

        dual = allocate_dual_grid_budgets(
            total_hl_usd=1465.0,
            primary_coin="ETH",
            secondary_coin="PAXG",
            primary_alloc_pct=65.0,
        )
        self.assertTrue(dual["dual_active"])
        self.assertAlmostEqual(dual["budgets_usd"]["ETH"], 952.25, delta=0.5)
        self.assertAlmostEqual(dual["budgets_usd"]["PAXG"], 512.75, delta=0.5)

        # 资金过小自动回退单币，不触发 Hyperliquid 最小单限制
        small = allocate_dual_grid_budgets(
            total_hl_usd=180.0,
            primary_coin="ETH",
            secondary_coin="PAXG",
            primary_alloc_pct=65.0,
        )
        self.assertFalse(small["dual_active"])
        self.assertEqual(small["budgets_usd"], {"ETH": 180.0})

    def test_kaufman_er_chop_compression_vs_trend_widening(self):
        # 震荡来回拉锯 (低 ER <= 0.30) -> CHOP 压缩格距提升周转
        chop_closes = [1500.0 + (18.0 if i % 2 == 0 else -18.0) for i in range(28)]
        chop_regime = analyze_grid_regime(_make_candles(chop_closes))
        self.assertEqual(chop_regime["regime_style"], "CHOP")
        self.assertLessEqual(chop_regime["efficiency_ratio"], 0.30)

        # 单边直线上涨 (高 ER >= 0.62) -> TREND 拉宽格距降趋势回撤
        trend_closes = [1500.0 + i * 22.0 for i in range(28)]
        trend_regime = analyze_grid_regime(_make_candles(trend_closes))
        self.assertEqual(trend_regime["regime_style"], "TREND")
        self.assertGreaterEqual(trend_regime["efficiency_ratio"], 0.62)
        self.assertGreater(trend_regime["step_pct"], chop_regime["step_pct"])

    def test_reconcile_tight_005pct_tolerance_cancels_drifted_rungs(self):
        existing = [
            {"oid": 201, "side": "B", "limitPx": "1500.0", "sz": "0.18"},
            {"oid": 202, "side": "A", "limitPx": "1520.0", "sz": "0.18"},
        ]
        # 1501.2 相对 1500.0 偏离 0.08% > 0.05% 默认容差，应精准撤重挂；1520.5 偏离 0.033% <= 0.05% 保留
        desired = [
            {"side": "B", "is_buy": True, "px": 1501.2, "sz": 0.18, "notional_usd": 270.2, "reduce_only": False},
            {"side": "A", "is_buy": False, "px": 1520.5, "sz": 0.18, "notional_usd": 273.7, "reduce_only": False},
        ]
        diff = reconcile_grid_orders(existing_orders=existing, desired_orders=desired)
        self.assertEqual([m["oid"] for m in diff["matched"]], [202])
        self.assertEqual([c["oid"] for c in diff["to_cancel"]], [201])
        self.assertEqual(len(diff["to_place"]), 1)

    def test_drawdown_progressive_throttle_zones(self):
        full = compute_drawdown_throttle(drawdown_pct=1.0, max_drawdown_pct=3.5)
        soft = compute_drawdown_throttle(drawdown_pct=1.6, max_drawdown_pct=3.5)
        defensive = compute_drawdown_throttle(drawdown_pct=2.6, max_drawdown_pct=3.5)
        self.assertEqual(full["zone"], "FULL")
        self.assertEqual(full["leverage_scale"], 1.0)
        self.assertEqual(soft["zone"], "SOFT_THROTTLE")
        self.assertEqual(soft["leverage_scale"], 0.70)
        self.assertEqual(defensive["zone"], "DEFENSIVE")
        self.assertEqual(defensive["leverage_scale"], 0.45)

    def test_seed_price_history_from_candles_eliminates_cold_start_blindness(self):
        now_ts = 100000.0
        candles = [
            {"t": (now_ts - 8000) * 1000, "h": 1400, "l": 1390, "c": 1395},  # 过期 (>7200s) 应忽略
            {"t": (now_ts - 600) * 1000, "h": 1520, "l": 1475, "c": 1480},
            {"t": (now_ts - 60) * 1000, "h": 1495, "l": 1480, "c": 1490},
        ]
        pts = seed_price_history_from_candles(candles, now_ts=now_ts, max_age_sec=7200)
        self.assertGreaterEqual(len(pts), 6)
        prices = [p for _, p in pts]
        self.assertNotIn(1395, prices)
        self.assertIn(1520, prices)
        self.assertIn(1475, prices)
        move_30m = (max(prices) - min(prices)) / min(prices)
        self.assertGreater(move_30m, 0.03)

    def test_dynamic_dual_weight_shift_rotates_into_calm_choppy_coin(self):
        # 主币触发冻结/单边趋势且副币在震荡 -> 自动向稳健副币偏移最多 -10% 主币权重 (65% -> 55%)
        shift_frozen = compute_dual_weight_shift(
            primary_regime={"regime_style": "BALANCED"},
            secondary_regime={"regime_style": "CHOP"},
            primary_frozen=True,
            secondary_frozen=False,
        )
        self.assertEqual(shift_frozen, -10.0)
        shifted_budget = allocate_dual_grid_budgets(
            total_hl_usd=1000.0,
            primary_coin="ETH",
            secondary_coin="PAXG",
            primary_alloc_pct=65.0,
            primary_weight_shift_pct=shift_frozen,
        )
        self.assertTrue(shifted_budget["dual_active"])
        self.assertEqual(shifted_budget["budgets_usd"]["ETH"], 550.0)
        self.assertEqual(shifted_budget["budgets_usd"]["PAXG"], 450.0)

        # 主币低 ER 震荡黄金局且副币单边趋势 -> 向主币加仓 +8% (65% -> 73%)
        shift_chop = compute_dual_weight_shift(
            primary_regime={"regime_style": "CHOP"},
            secondary_regime={"regime_style": "TREND"},
        )
        self.assertEqual(shift_chop, 8.0)


if __name__ == "__main__":
    unittest.main()

