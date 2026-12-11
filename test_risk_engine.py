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

    def test_adaptive_range_high_volatility_selects_turbo_yield_and_conservative_bands(self):
        closes = [1700 - i * 10 for i in range(42)]
        pct_turbo, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.01), "auto")
        self.assertEqual(pct_turbo, 0.07)

        pct_yield, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.01), "auto", profile="yield")
        self.assertEqual(pct_yield, 0.14)

        pct_cons, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.01), "auto", profile="conservative")
        self.assertEqual(pct_cons, 0.20)

    def test_adaptive_range_calm_market_selects_tighter_turbo_yield_and_conservative_bands(self):
        closes = [1400 + ((i % 4) - 1.5) * 6 for i in range(42)]
        pct_turbo, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.002), "auto")
        self.assertEqual(pct_turbo, 0.05)

        pct_yield, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.002), "auto", profile="yield")
        self.assertEqual(pct_yield, 0.06)

        pct_cons, _ = compute_adaptive_eth_range_from_candles(_make_candles(closes, 0.002), "auto", profile="conservative")
        self.assertEqual(pct_cons, 0.12)

    def test_emergency_fast_hedge_bypasses_normal_cooldown(self):
        decision = evaluate_autonomous_risk(
            now_ts=1000.0,
            lp_in_range=True,
            lp_val_usd=525.0,
            delta_usd=80.0,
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
            last_trade_ts=940.0,
            trades_24h_count=2,
        )
        self.assertEqual(decision["hedge_action"], "EMERGENCY_FAST")
        self.assertIsNone(decision["emergency_reason"])

    def test_crash_shock_freezes_recenter_and_holds_zero_il_hedge(self):
        # 暴跌 50% 急跌途中 (30m 波动 18% >= 8%)，即使出圈 >= 15 分钟也严禁重开，保持 1:1 零无常对冲
        d_shock = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=False,
            lp_val_usd=450.0,
            delta_usd=0.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.005,
            margin_ratio=0.25,
            arb_idle_usdc=20.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            price_move_30m_pct=0.18,
        )
        self.assertTrue(d_shock["shock_hold"])
        self.assertFalse(d_shock["recenter_eth"])

    def test_auto_recenter_triggers_when_calm_after_confirm_window(self):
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
            price_move_30m_pct=0.02,
        )
        d1 = evaluate_autonomous_risk(now_ts=1300.0, out_of_range_since=1000.0, **base_kwargs)
        self.assertFalse(d1["recenter_eth"])

        d2 = evaluate_autonomous_risk(now_ts=1650.0, out_of_range_since=1000.0, **base_kwargs)
        self.assertTrue(d2["recenter_eth"])

    def test_black_swan_depeg_and_margin_rescue(self):
        d_rescue = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=True,
            lp_val_usd=700.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.70,  # >= 0.68 提前追保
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

        # 稳定币连续 2 次脱锚 >= 1.2% -> 触发黑天鹅避险
        d_depeg = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=True,
            lp_val_usd=700.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=False,
            stable_price=0.985,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=50.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=1,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            last_margin_rescue_ts=0.0,
        )
        self.assertIsNotNone(d_depeg["emergency_reason"])
        self.assertIn("STABLECOIN_DEPEG", d_depeg["emergency_reason"])

    def test_true_leverage_liq_distance_and_unblockable_reduce_short(self):
        # 即使 margin_ratio 低，真实杠杆 >= 2.6x 或 强平距离 <= 22% 仍强制避险
        d_lev = evaluate_autonomous_risk(
            now_ts=3000.0,
            lp_in_range=True,
            lp_val_usd=700.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.30,
            notional_leverage=2.8,
            liq_distance_pct=0.35,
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
        self.assertIn("LEVERAGE_CRITICAL", d_lev["emergency_reason"])

        d_liq = evaluate_autonomous_risk(
            now_ts=3000.0,
            lp_in_range=True,
            lp_val_usd=700.0,
            delta_usd=5.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.55,
            notional_leverage=1.8,
            liq_distance_pct=0.18,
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
        self.assertIn("LIQ_DISTANCE_CRITICAL", d_liq["emergency_reason"])

        # 日内达到交易上限后，减仓平空 (is_reducing_short=True) 绝不被限额阻断
        d_reduce = evaluate_autonomous_risk(
            now_ts=4000.0,
            lp_in_range=True,
            lp_val_usd=700.0,
            delta_usd=120.0,
            effective_threshold_usd=15.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.025,
            margin_ratio=0.60,
            arb_idle_usdc=0.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=3900.0,
            trades_24h_count=40,
            max_daily_trades=36,
            is_reducing_short=True,
        )
        self.assertEqual(d_reduce["hedge_action"], "EMERGENCY_FAST")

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

    def test_capital_reserves_for_2000u_initial_and_topup(self):
        from risk_engine import compute_capital_reserves

        # 场景1: 全新 2000U 投入且钱包 Gas 仅 $0.80 -> 自动补 $7.20 Gas 至 $8 并留 $40 闲置 USDC
        r1 = compute_capital_reserves(
            total_capital_est_usd=2000.0,
            available_usdc_usd=2000.0,
            arb_gas_usd=0.8,
            is_topup=False,
        )
        self.assertAlmostEqual(r1["gas_topup_usd"], 7.2)
        self.assertAlmostEqual(r1["reserve_usdc_usd"], 40.0)
        self.assertAlmostEqual(r1["deployable_usd"], 1952.8)

        # 场景2: Gas 已在 $5~$10 ($6.50) 内，不重复兑换，仅留 $40 备用金
        r2 = compute_capital_reserves(
            total_capital_est_usd=2000.0,
            available_usdc_usd=2000.0,
            arb_gas_usd=6.5,
            is_topup=False,
        )
        self.assertEqual(r2["gas_topup_usd"], 0.0)
        self.assertAlmostEqual(r2["reserve_usdc_usd"], 40.0)
        self.assertAlmostEqual(r2["deployable_usd"], 1960.0)

        # 场景3: 已建仓且钱包保留了 $40 备用金，重复点击一键执行时绝不挪用 $40 救仓金
        r3 = compute_capital_reserves(
            total_capital_est_usd=2000.0,
            available_usdc_usd=40.0,
            arb_gas_usd=7.0,
            is_topup=True,
        )
        self.assertEqual(r3["gas_topup_usd"], 0.0)
        self.assertEqual(r3["deployable_usd"], 0.0)

        # 场景4: 钱包在 $40 基础上新转入 $500 USDC 且 Gas 降到 $3 -> 补 $5 Gas，保留 $40，投入 $495
        r4 = compute_capital_reserves(
            total_capital_est_usd=2500.0,
            available_usdc_usd=540.0,
            arb_gas_usd=3.0,
            is_topup=True,
        )
        self.assertAlmostEqual(r4["gas_topup_usd"], 5.0)
        self.assertAlmostEqual(r4["reserve_usdc_usd"], 40.0)
        self.assertAlmostEqual(r4["deployable_usd"], 495.0)

    def test_idle_sweep_plan_protects_reserve_and_sweeps_surplus(self):
        from risk_engine import compute_idle_sweep_plan

        # 仅剩 $40 追保备用金 + $3 零钱，不打扰备用金也不浪费 Gas
        p1 = compute_idle_sweep_plan(
            arb_idle_usdc=43.0,
            arb_idle_usdt=1.5,
            arb_idle_weth=0.0,
            eth_mark_px=1500.0,
        )
        self.assertEqual(p1["eth_lp_sweep_usd"], 0.0)
        self.assertEqual(p1["stable_lp_sweep_usd"], 0.0)

        # 钱包溢出 $16 USDC + 0.005 WETH ($7.5) + $8 USDT0 -> 全数归集生息并精准保留 $40
        p2 = compute_idle_sweep_plan(
            arb_idle_usdc=56.0,
            arb_idle_usdt=8.0,
            arb_idle_weth=0.005,
            eth_mark_px=1500.0,
        )
        self.assertAlmostEqual(p2["sweep_usdc_usd"], 16.0)
        self.assertAlmostEqual(p2["sweep_weth_usd"], 7.5)
        self.assertAlmostEqual(p2["eth_lp_sweep_usd"], 23.5)
        self.assertAlmostEqual(p2["stable_lp_sweep_usd"], 8.0)

    def test_adaptive_rebalance_threshold_scales_with_capital_and_lp(self):
        from risk_engine import (
            compute_adaptive_rebalance_threshold,
            resolve_rebalance_threshold_config,
        )

        # 旧模板默认值 28.0 / 15.0 自动升级为 auto；自定义非默认值（如 22.5）保留
        self.assertEqual(resolve_rebalance_threshold_config("28.0"), ("auto", True))
        self.assertEqual(resolve_rebalance_threshold_config("15.0"), ("auto", True))
        self.assertEqual(resolve_rebalance_threshold_config("auto"), ("auto", False))
        self.assertEqual(resolve_rebalance_threshold_config("22.5"), ("22.5", False))

        # 100U 小资金 -> 贴底 HL 最小门槛 $11.0
        th_100, _ = compute_adaptive_rebalance_threshold(total_portfolio_usd=100.0, lp_val_usd=40.0, config_value="auto")
        self.assertAlmostEqual(th_100, 11.0)

        # 282U 当前实盘资金 (LP $115.38) -> 自动收紧至 ~$14.73（告别 $28 过宽阈值）
        th_282, _ = compute_adaptive_rebalance_threshold(total_portfolio_usd=282.05, lp_val_usd=115.38, config_value="auto")
        self.assertGreaterEqual(th_282, 13.0)
        self.assertLessEqual(th_282, 15.5)

        # 1500U 规模 (LP $945) -> 防锯齿基础 8.5% LP (~$80.33)
        th_1500, _ = compute_adaptive_rebalance_threshold(total_portfolio_usd=1500.0, lp_val_usd=945.0, config_value="auto")
        self.assertAlmostEqual(th_1500, 80.33, places=1)

        # 2000U 规模 (LP $1270) -> 按 LP 8.5% 自动扩至 ~$107.95
        th_2000, _ = compute_adaptive_rebalance_threshold(total_portfolio_usd=2000.0, lp_val_usd=1270.0, config_value="auto")
        self.assertAlmostEqual(th_2000, 107.95, places=1)

        # 清仓未建池状态 (LP=0) 不崩溃
        th_unwound, _ = compute_adaptive_rebalance_threshold(total_portfolio_usd=282.0, lp_val_usd=0.0, config_value="auto")
        self.assertGreaterEqual(th_unwound, 13.0)

    def test_hl_cross_leverage_calibration_and_alloc_migration(self):
        from risk_engine import resolve_alloc_pcts_config, resolve_hl_cross_leverage, resolve_auto_compound_min_config

        # 全仓杠杆默认 3x（不改变强平价，解决 2x 下 1.31x 真实杠杆虚高至 65.4% 误报问题）
        self.assertEqual(resolve_hl_cross_leverage(""), 3)
        self.assertEqual(resolve_hl_cross_leverage("3"), 3)
        self.assertEqual(resolve_hl_cross_leverage("1"), 2)
        self.assertEqual(resolve_hl_cross_leverage("10"), 5)

        # 旧版含稳健池默认 10/65/25 与 10/60/30 自动升级为 0/68/32；自定义比例（如 40/40/20、0/65/35）原样保留
        self.assertEqual(resolve_alloc_pcts_config("10", "65", "25"), (0.0, 68.0, 32.0, True))
        self.assertEqual(resolve_alloc_pcts_config("10", "60", "30"), (0.0, 68.0, 32.0, True))
        self.assertEqual(resolve_alloc_pcts_config("", "", ""), (0.0, 68.0, 32.0, False))
        self.assertEqual(resolve_alloc_pcts_config("40", "40", "20"), (40.0, 40.0, 20.0, False))
        self.assertEqual(resolve_alloc_pcts_config("0", "65", "35"), (0.0, 65.0, 35.0, False))

        # 复投门槛旧默认值 3.0 自动升级为 8.0，减少小额滑点磨损；自定义保留
        self.assertEqual(resolve_auto_compound_min_config("3.0"), (8.0, True))
        self.assertEqual(resolve_auto_compound_min_config(""), (8.0, True))
        self.assertEqual(resolve_auto_compound_min_config("12"), (12.0, False))

        # 实盘 1576U 场景复现（HL净值=$386.76, 空单名义=$506.11, 真实杠杆=1.31x）:
        # 2x 下 margin_ratio = 65.4% 立即触发预警/接近 68% 追保；3x 下 margin_ratio = 43.6% 不误报
        account_val = 386.76117
        notional = 506.11462
        notional_lev = notional / account_val
        margin_ratio_3x = (notional / 3.0) / account_val
        self.assertLess(margin_ratio_3x, 0.45)

        d_live_3x = evaluate_autonomous_risk(
            now_ts=5000.0,
            lp_in_range=True,
            lp_val_usd=995.09,
            delta_usd=6.63,
            effective_threshold_usd=29.85,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0005,
            price_divergence=0.0007,
            margin_ratio=margin_ratio_3x,
            notional_leverage=notional_lev,
            liq_distance_pct=0.731,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=4000.0,
            trades_24h_count=1,
        )
        self.assertEqual(d_live_3x["rescue_deposit_usdc"], 0.0)
        self.assertIsNone(d_live_3x["emergency_reason"])

        # 即使跌至 -11% 区间下沿 (100% ETH ~$895, HL 净值 ~$450 -> 真实杠杆 ~1.99x)，3x 下占保 66.3% 仍不会误触发 78% 黑天鹅强平
        margin_ratio_bottom_3x = (895.0 / 3.0) / 450.0
        d_bottom_3x = evaluate_autonomous_risk(
            now_ts=5000.0,
            lp_in_range=True,
            lp_val_usd=895.0,
            delta_usd=0.0,
            effective_threshold_usd=28.0,
            stable_present=True,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.001,
            margin_ratio=margin_ratio_bottom_3x,
            notional_leverage=895.0 / 450.0,
            liq_distance_pct=0.50,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=4000.0,
            trades_24h_count=2,
        )
        self.assertIsNone(d_bottom_3x["emergency_reason"])

    def test_full_capital_and_ratio_self_adaptation(self):
        from risk_engine import (
            compute_adaptive_rebalance_threshold,
            compute_adaptive_hl_cross_leverage,
            validate_and_balance_alloc_pcts,
            resolve_idle_reserve_config,
            compute_adaptive_idle_reserve_usd,
            compute_waterfill_topup_allocation,
        )

        # 1. 区间越窄 (Gamma 越陡) 调仓门槛必须同步收紧防止扛单放大 LVR；震荡次数增多时才施加阻尼防高频锯齿
        th_wide, _ = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1575.0, lp_val_usd=1050.0, config_value="auto", lp_range_width_pct=0.11, trades_24h=2
        )
        th_7pct, _ = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1575.0, lp_val_usd=1050.0, config_value="auto", lp_range_width_pct=0.07, trades_24h=2
        )
        th_narrow, _ = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1575.0, lp_val_usd=1050.0, config_value="auto", lp_range_width_pct=0.06, trades_24h=2
        )
        th_chop, _ = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1575.0, lp_val_usd=1050.0, config_value="auto", lp_range_width_pct=0.07, trades_24h=10
        )
        self.assertAlmostEqual(th_narrow, 58.28, places=1)
        self.assertAlmostEqual(th_wide, 87.15, places=1)
        self.assertLess(th_narrow, th_7pct)
        self.assertLess(th_7pct, th_wide)
        self.assertGreater(th_chop, th_7pct)

        # 2. 比例变化或真实杠杆升高时，HL 全仓杠杆自动适配 3x/4x/5x，避免误触发保证金报警
        lev_std, _ = compute_adaptive_hl_cross_leverage("auto", hedged_pct=68.0, margin_pct=32.0, notional_leverage=1.45)
        lev_tight, _ = compute_adaptive_hl_cross_leverage("auto", hedged_pct=68.0, margin_pct=24.0, notional_leverage=1.80)
        lev_heavy, _ = compute_adaptive_hl_cross_leverage("auto", hedged_pct=65.0, margin_pct=20.0, notional_leverage=2.10)
        self.assertEqual(lev_std, 3)
        self.assertEqual(lev_tight, 4)
        self.assertEqual(lev_heavy, 5)

        # 3. 比例自动安全校验与纠偏：安全比例原样保留；极端高危比例 (如 10/75/15) 自动拉回安全边际
        ok_st, ok_lp, ok_hl, ok_note = validate_and_balance_alloc_pcts(0.0, 68.0, 32.0)
        self.assertEqual((ok_st, ok_lp, ok_hl), (0.0, 68.0, 32.0))
        self.assertIsNone(ok_note)

        fix_st, fix_lp, fix_hl, fix_note = validate_and_balance_alloc_pcts(10.0, 75.0, 15.0)
        self.assertAlmostEqual(fix_st + fix_lp + fix_hl, 100.0, places=1)
        self.assertGreaterEqual(fix_hl, 26.0)
        self.assertIsNotNone(fix_note)

        # 4. 追保应急备用金随总本金自适应 ($40 旧固定值自动升级为 auto)
        self.assertEqual(resolve_idle_reserve_config("40.0"), ("auto", True))
        self.assertEqual(resolve_idle_reserve_config("120"), ("120", False))
        self.assertAlmostEqual(compute_adaptive_idle_reserve_usd(150.0, "auto")[0], 0.0)
        self.assertAlmostEqual(compute_adaptive_idle_reserve_usd(282.0, "auto")[0], 25.0)
        self.assertAlmostEqual(compute_adaptive_idle_reserve_usd(1575.0, "auto")[0], 39.38)
        self.assertAlmostEqual(compute_adaptive_idle_reserve_usd(5000.0, "auto")[0], 125.0)
        self.assertAlmostEqual(compute_adaptive_idle_reserve_usd(15000.0, "auto")[0], 250.0)

        # 5. 缺口优先 (Waterfill) 分配：用户将比例从 10/60/30 调成 20/50/30 后追加 $300，优先补足落后的稳健池与 HL
        wf = compute_waterfill_topup_allocation(
            cur_stable_usd=150.0,
            cur_eth_lp_usd=900.0,
            cur_hl_usd=450.0,
            deployable_usd=300.0,
            stable_pct=20.0,
            hedged_pct=50.0,
            margin_pct=30.0,
        )
        self.assertAlmostEqual(wf["add_stable_usd"] + wf["add_eth_usd"] + wf["add_hl_usd"], 300.0, places=2)
        self.assertGreater(wf["add_stable_usd"], wf["add_eth_usd"])
        self.assertGreater(wf["add_hl_usd"], wf["add_eth_usd"])

    def test_anti_whipsaw_reversal_hysteresis_and_persistence_filter(self):
        base = dict(
            lp_val_usd=1050.0,
            effective_threshold_usd=130.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            trades_24h_count=2,
        )

        # A. 刚平空买入完 2 小时，出现反向小偏差 ($145，介于 1.0x~1.45x=$188.5 之间) -> 反向防锯齿抑制
        d_rev = evaluate_autonomous_risk(
            now_ts=10000.0,
            lp_in_range=True,
            delta_usd=145.0,
            last_trade_ts=2800.0,
            proposed_trade_side="SELL",
            last_trade_side="BUY",
            is_reducing_short=False,
            **base,
        )
        self.assertEqual(d_rev["hedge_action"], "NONE")
        self.assertTrue(d_rev["anti_whipsaw_hold"])
        self.assertAlmostEqual(d_rev["required_threshold_usd"], 188.5, places=1)

        # B. 顺向突破阈值 ($140)，首次触及 -> 进入 180s 插针去噪确认期，不立即抢单
        d_first = evaluate_autonomous_risk(
            now_ts=10000.0,
            lp_in_range=True,
            delta_usd=140.0,
            last_trade_ts=2800.0,
            proposed_trade_side="SELL",
            last_trade_side="SELL",
            pending_hedge_since=None,
            **base,
        )
        self.assertEqual(d_first["hedge_action"], "NONE")
        self.assertTrue(d_first["anti_whipsaw_hold"])
        self.assertEqual(d_first["pending_hedge_since"], 10000.0)

        # 持续 95 秒仍在 180s 去噪期内 -> 继续按兵不动
        d_mid = evaluate_autonomous_risk(
            now_ts=10095.0,
            lp_in_range=True,
            delta_usd=140.0,
            last_trade_ts=2800.0,
            proposed_trade_side="SELL",
            last_trade_side="SELL",
            pending_hedge_since=d_first["pending_hedge_since"],
            **base,
        )
        self.assertEqual(d_mid["hedge_action"], "NONE")
        self.assertTrue(d_mid["anti_whipsaw_hold"])

        # 持续 185 秒仍存在偏差 -> 确认有效偏离，放行执行 NORMAL 对冲
        d_confirmed = evaluate_autonomous_risk(
            now_ts=10185.0,
            lp_in_range=True,
            delta_usd=140.0,
            last_trade_ts=2800.0,
            proposed_trade_side="SELL",
            last_trade_side="SELL",
            pending_hedge_since=d_first["pending_hedge_since"],
            **base,
        )
        self.assertEqual(d_confirmed["hedge_action"], "NORMAL")
        self.assertFalse(d_confirmed["anti_whipsaw_hold"])

        # C. 出圈后减仓平空（即使 20 分钟前刚刚做空过），直接放行，绝不被反向迟滞卡住
        d_oor_close = evaluate_autonomous_risk(
            now_ts=10000.0,
            lp_in_range=False,
            delta_usd=145.0,
            last_trade_ts=8800.0,
            proposed_trade_side="BUY",
            last_trade_side="SELL",
            is_reducing_short=True,
            pending_hedge_since=None,
            **base,
        )
        self.assertEqual(d_oor_close["hedge_action"], "NORMAL")

    def test_topup_capital_adjustment_excludes_internal_reallocations(self):
        from risk_engine import compute_topup_capital_adjustment

        # 1. 自动撤出旧稳健池 ($153.62) 触发按比例重分配 -> 本金基准必须保持 $1576.94 不变
        r_unwind = compute_topup_capital_adjustment(
            old_init_usd=1576.94,
            pre_total_portfolio_usd=1575.00,
            prev_total_portfolio_usd=1575.22,
            pre_arb_usdc=194.00,
            prev_arb_idle_usdc=40.32,
            internal_redeploy_usd=153.62,
            reserve_usdc_usd=39.38,
            actual_gas_spent_usd=0.0,
            had_prev_state=True,
            prev_stable_val_usd=153.62,
            pre_stable_val_usd=0.0,
        )
        self.assertEqual(r_unwind["net_added_usd"], 0.0)
        self.assertAlmostEqual(r_unwind["new_init_usd"], 1576.94)

        # 2. 即使重启或状态滞后导致 internal_redeploy_usd 未传，只要总资产未真正跳增且稳健池从有到无，也不误加本金
        r_unwind_inferred = compute_topup_capital_adjustment(
            old_init_usd=1576.94,
            pre_total_portfolio_usd=1574.90,
            prev_total_portfolio_usd=1575.22,
            pre_arb_usdc=194.00,
            prev_arb_idle_usdc=40.32,
            internal_redeploy_usd=0.0,
            had_prev_state=True,
            prev_stable_val_usd=153.62,
            pre_stable_val_usd=0.0,
        )
        self.assertEqual(r_unwind_inferred["net_added_usd"], 0.0)
        self.assertAlmostEqual(r_unwind_inferred["new_init_usd"], 1576.94)

        # 3. 真实向 Arbitrum 钱包转入 $500 USDC（其中 $4 自动补 Gas）-> 净累加 $496
        r_arb_deposit = compute_topup_capital_adjustment(
            old_init_usd=1576.94,
            pre_total_portfolio_usd=2075.22,
            prev_total_portfolio_usd=1575.22,
            pre_arb_usdc=540.32,
            prev_arb_idle_usdc=40.32,
            actual_gas_spent_usd=4.0,
            had_prev_state=True,
        )
        self.assertAlmostEqual(r_arb_deposit["net_added_usd"], 496.0)
        self.assertAlmostEqual(r_arb_deposit["new_init_usd"], 2072.94)

        # 4. 真实直接向 Hyperliquid 充入 $300 USDC -> 识别跨链总净值跳增，净累加 $300
        r_hl_deposit = compute_topup_capital_adjustment(
            old_init_usd=1576.94,
            pre_total_portfolio_usd=1875.22,
            prev_total_portfolio_usd=1575.22,
            pre_arb_usdc=40.32,
            prev_arb_idle_usdc=40.32,
            actual_gas_spent_usd=0.0,
            had_prev_state=True,
        )
        self.assertAlmostEqual(r_hl_deposit["net_added_usd"], 300.0)
        self.assertAlmostEqual(r_hl_deposit["new_init_usd"], 1876.94)

    def test_asymmetric_trend_skewed_ranges_and_funding_guard(self):
        from risk_engine import (
            compute_asymmetric_eth_range_from_candles,
            compute_adaptive_rebalance_threshold,
            evaluate_recenter_economics,
            fetch_adaptive_eth_range_bounds,
        )

        # 上涨趋势 K 线 -> 向上偏置 (upper_pct > lower_pct)
        bull_closes = [1450 + i * 3.5 for i in range(42)]
        bull_bounds = compute_asymmetric_eth_range_from_candles(_make_candles(bull_closes, 0.004), "auto", profile="turbo")
        self.assertEqual(bull_bounds["trend_bias"], "BULLISH")
        self.assertGreater(bull_bounds["upper_pct"], bull_bounds["lower_pct"])

        # 下跌趋势 K 线 -> 向下偏置 (lower_pct > upper_pct)
        bear_closes = [1650 - i * 3.5 for i in range(42)]
        bear_bounds = compute_asymmetric_eth_range_from_candles(_make_candles(bear_closes, 0.004), "auto", profile="turbo")
        self.assertEqual(bear_bounds["trend_bias"], "BEARISH")
        self.assertGreater(bear_bounds["lower_pct"], bear_bounds["upper_pct"])

        # 深负资金费率护栏 (-22% <= -18% APR): turbo 自动切 yield 宽带降低磨损；手动配置不被覆盖
        from unittest.mock import patch
        calm_closes = [1500 + ((i % 4) - 1.5) * 4 for i in range(42)]
        with patch("risk_engine._fetch_eth_candles_with_fallback", return_value=(_make_candles(calm_closes, 0.002), "Test")):
            guarded = fetch_adaptive_eth_range_bounds("auto", profile="turbo", annual_funding_pct=-22.0, funding_guard_enabled=True)
            self.assertEqual(guarded["sym_pct"], 0.06)  # yield calm_w = 0.06 vs turbo calm_w = 0.05
            self.assertIn("深负费率护栏", guarded["reason"])

        # 负资金费率阻尼：空头年化贴水 -20% 时，允许的 delta 阈值应适当抬高以减少频繁调仓磨损
        th_neutral, _ = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1500.0, lp_val_usd=1000.0, config_value="auto", lp_range_width_pct=0.06, annual_funding_pct=5.0
        )
        th_neg_fund, fund_reason = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=1500.0, lp_val_usd=1000.0, config_value="auto", lp_range_width_pct=0.06, annual_funding_pct=-20.0
        )
        self.assertGreater(th_neg_fund, th_neutral)
        self.assertIn("负费率阻尼", fund_reason)

        # 主动收窄区间经济账校验：从 ±12% 收窄到 ±6% 回本很快 -> worth_it=True；微调 ±6.5% -> ±6% 不值得换币 -> worth_it=False
        econ_good = evaluate_recenter_economics(lp_val_usd=1000.0, cur_width_pct=0.12, target_width_pct=0.06)
        self.assertTrue(econ_good["worth_it"])
        self.assertLessEqual(econ_good["payback_hours"], 48.0)

        econ_marginal = evaluate_recenter_economics(lp_val_usd=1000.0, cur_width_pct=0.065, target_width_pct=0.06)
        self.assertFalse(econ_marginal["worth_it"])

    def test_oor_hysteresis_and_pre_recenter_lookahead(self):
        # A. 刚贴边出圈仅 0.15% (< 0.30% 迟滞阈值)：暂不开启出圈重开计时器
        d_edge = evaluate_autonomous_risk(
            now_ts=1000.0,
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=20.0,
            effective_threshold_usd=90.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            oor_edge_distance_pct=0.0015,
        )
        self.assertTrue(d_edge["oor_hysteresis_hold"])
        self.assertIsNone(d_edge["out_of_range_since"])
        self.assertFalse(d_edge["recenter_eth"])

        # B. 出圈确认已过 300s (共需 600s，还剩 300s 即将自动重开)，此时常规小额 Delta 对冲 ($110 < emergency_trigger $180) 暂缓避免双倍磨损
        d_pre = evaluate_autonomous_risk(
            now_ts=1300.0,
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=110.0,
            effective_threshold_usd=90.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            oor_edge_distance_pct=0.008,
        )
        self.assertTrue(d_pre["pre_recenter_hold"])
        self.assertEqual(d_pre["hedge_action"], "NONE")

    def test_maker_alo_limit_pricing_and_funding_cashflow_summary(self):
        from risk_engine import compute_maker_alo_limit_px, summarize_hl_funding_entries

        # Buy Alo must stay strictly below best_ask
        buy_px = compute_maker_alo_limit_px(is_buy=True, best_bid=1500.0, best_ask=1500.8, sz_decimals=4)
        self.assertIsNotNone(buy_px)
        self.assertGreaterEqual(buy_px, 1500.0)
        self.assertLess(buy_px, 1500.8)

        # Sell Alo must stay strictly above best_bid
        sell_px = compute_maker_alo_limit_px(is_buy=False, best_bid=1500.0, best_ask=1500.8, sz_decimals=4)
        self.assertIsNotNone(sell_px)
        self.assertLessEqual(sell_px, 1500.8)
        self.assertGreater(sell_px, 1500.0)

        # Tight 1-tick spread clamps safely to bid / ask; passive_ticks backs off cleanly on ALO bounce
        tight_buy = compute_maker_alo_limit_px(is_buy=True, best_bid=1500.0, best_ask=1500.1, sz_decimals=4)
        self.assertEqual(tight_buy, 1500.0)
        backed_off_sell = compute_maker_alo_limit_px(
            is_buy=False, best_bid=1483.8, best_ask=1483.9, sz_decimals=4, passive_ticks=1
        )
        self.assertEqual(backed_off_sell, 1484.0)
        backed_off_buy = compute_maker_alo_limit_px(
            is_buy=True, best_bid=1483.8, best_ask=1483.9, sz_decimals=4, passive_ticks=2
        )
        self.assertEqual(backed_off_buy, 1483.6)

        # userFunding summary sums last 24h ETH cashflows cleanly
        now_ms = 1_700_100_000_000
        entries = [
            {"time": now_ms - 3_600_000, "delta": {"coin": "ETH", "usdc": "0.18"}},
            {"time": now_ms - 7_200_000, "delta": {"coin": "ETH", "usdc": "-0.05"}},
            {"time": now_ms - 10_000_000, "delta": {"coin": "BTC", "usdc": "99.0"}},
            {"time": now_ms - 90_000_000, "delta": {"coin": "ETH", "usdc": "0.50"}},
        ]
        summary = summarize_hl_funding_entries(entries, now_ms=now_ms, coin="ETH")
        self.assertAlmostEqual(summary["funding_24h_usd"], 0.13)
        self.assertAlmostEqual(summary["funding_window_usd"], 0.63)
        self.assertEqual(summary["funding_events_24h"], 2)

        # Safe orderStatus parsing: timeout/empty orderStatus must NEVER be misread as 100% filled
        from risk_engine import parse_hl_order_fill_delta, should_tighten_inrange_band
        self.assertEqual(parse_hl_order_fill_delta(None, remaining_sz=0.05, default_px=1500.0), (0.0, 1500.0))
        self.assertEqual(parse_hl_order_fill_delta({"order": {"order": {}}}, remaining_sz=0.05, default_px=1500.0), (0.0, 1500.0))
        self.assertEqual(
            parse_hl_order_fill_delta(
                {"order": {"status": "canceled", "order": {"origSz": "0.05", "sz": "0.03", "limitPx": "1501.2"}}},
                remaining_sz=0.05,
                default_px=1500.0,
            ),
            (0.02, 1501.2),
        )

        # In-range tightening is blocked during high volatility (>=75%) or fresh position (<6h)
        self.assertFalse(
            should_tighten_inrange_band(
                lp_in_range=True, cur_width_pct=0.10, target_width_pct=0.06, annual_vol_pct=90.0, since_last_recenter_sec=30000
            )
        )
        self.assertFalse(
            should_tighten_inrange_band(
                lp_in_range=True, cur_width_pct=0.10, target_width_pct=0.07, annual_vol_pct=50.0, since_last_recenter_sec=30000
            )
        )
        self.assertTrue(
            should_tighten_inrange_band(
                lp_in_range=True, cur_width_pct=0.12, target_width_pct=0.06, annual_vol_pct=50.0, since_last_recenter_sec=25000
            )
        )

    def test_oracle_guarded_min_out_and_asymmetric_ticks(self):
        import sys
        import types
        import importlib

        # Stub lightweight web3 module if sandbox lacks third-party web3
        injected_stub = False
        if "web3" not in sys.modules:
            fake_web3_mod = types.ModuleType("web3")

            class _FakeWeb3:
                @staticmethod
                def to_checksum_address(addr):
                    return addr

            fake_web3_mod.Web3 = _FakeWeb3
            sys.modules["web3"] = fake_web3_mod
            injected_stub = True

        try:
            univ3 = importlib.import_module("univ3_helpers")
            # Asymmetric bullish ticks have wider upper distance than lower distance
            tl, tu = univ3.compute_ticks_for_asymmetric_range(-202000, 10, 0.049, 0.071)
            self.assertEqual(tl % 10, 0)
            self.assertEqual(tu % 10, 0)
            self.assertGreater(tu - (-202000), (-202000) - tl)

            # Normal slippage check anchored against external oracle passes
            min_out, _ = univ3.compute_oracle_guarded_min_out(
                amount_in_raw=100_000_000,  # 100 USDC
                token_in_is_token0=False,
                pool_raw_price_1_per_0=1500.0 / 1e12,
                pool_eth_usd=1500.0,
                dec0=18,
                dec1=6,
                fee=500,
                max_slippage=0.005,
                external_ref_eth_usd=1501.0,
            )
            self.assertGreater(min_out, 0)

            # Manipulated pool slot0 (> 2.5% divergence vs HL mark_px) raises protective error
            with self.assertRaises(RuntimeError):
                univ3.compute_oracle_guarded_min_out(
                    amount_in_raw=100_000_000,
                    token_in_is_token0=False,
                    pool_raw_price_1_per_0=1620.0 / 1e12,
                    pool_eth_usd=1620.0,
                    dec0=18,
                    dec1=6,
                    fee=500,
                    max_slippage=0.005,
                    external_ref_eth_usd=1500.0,
                )
        finally:
            if injected_stub:
                sys.modules.pop("web3", None)

    def test_extreme_storm_shield_2h_shock_freeze_and_oor_delta_cap(self):
        from unittest.mock import patch
        from risk_engine import fetch_adaptive_eth_range_bounds

        # 1. 极端高波动风暴 (>= 105% 年化波动率)：turbo 自动触发 ±10% 风暴护盾且强制保持对称中性区间
        storm_closes = [1500.0 * (1.035 if i % 2 == 0 else 0.965) for i in range(42)]
        pct_storm, reason_storm = compute_adaptive_eth_range_from_candles(_make_candles(storm_closes, 0.025), "auto", profile="turbo")
        self.assertEqual(pct_storm, 0.10)
        self.assertIn("风暴护盾", reason_storm)

        with patch("risk_engine._fetch_eth_candles_with_fallback", return_value=(_make_candles(storm_closes, 0.025), "Test")):
            storm_bounds = fetch_adaptive_eth_range_bounds("auto", profile="turbo")
            self.assertEqual(storm_bounds["trend_bias"], "NEUTRAL")
            self.assertEqual(storm_bounds["lower_pct"], storm_bounds["upper_pct"])

        # 2. 高波动 (>=90%) 叠加负资金费率 (-12% <= -10%)：自动切 yield 宽带降低倒贴+重开双杀
        with patch("risk_engine._fetch_eth_candles_with_fallback", return_value=(_make_candles(storm_closes, 0.012), "Test")):
            guarded_hi_vol = fetch_adaptive_eth_range_bounds(
                "auto", profile="turbo", annual_funding_pct=-12.0, funding_guard_enabled=True
            )
            self.assertEqual(guarded_hi_vol["sym_pct"], 0.14)
            self.assertIn("高波+负费率双防", guarded_hi_vol["reason"])

        # 3. 2 小时缓步暴涨/暴跌 (>= 12%) 即使 30m < 8% 也触发剧烈冲击刹车
        d_2h_shock = evaluate_autonomous_risk(
            now_ts=2000.0,
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=0.0,
            effective_threshold_usd=55.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.40,
            arb_idle_usdc=40.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            price_move_30m_pct=0.03,
            price_move_2h_pct=0.13,
        )
        self.assertTrue(d_2h_shock["shock_hold"])
        self.assertFalse(d_2h_shock["recenter_eth"])

        # 4. 出圈等待重开期间：小偏差 (< 8.5% LP) 暂缓防抵消，但大偏差 (>= max(1.45*th, 8.5% LP)) 绝不扛单
        d_oor_small = evaluate_autonomous_risk(
            now_ts=1300.0,
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=65.0,
            effective_threshold_usd=55.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            oor_edge_distance_pct=0.008,
        )
        self.assertTrue(d_oor_small["pre_recenter_hold"])
        self.assertEqual(d_oor_small["hedge_action"], "NONE")

        d_oor_large = evaluate_autonomous_risk(
            now_ts=1300.0,
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=105.0,
            effective_threshold_usd=55.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            oor_edge_distance_pct=0.008,
        )
        self.assertFalse(d_oor_large["pre_recenter_hold"])
        self.assertEqual(d_oor_large["hedge_action"], "NORMAL")

    def test_hl_unified_vs_segregated_equity(self):
        import importlib
        import sys
        import types
        from risk_engine import compute_hl_combined_equity

        # 1. Unified Account 实盘持仓场景：spot.total (375.93972) 已包含 perp_val (176.423016) 与浮盈亏，绝不叠加
        user_open = {
            "marginSummary": {"accountValue": "176.423016", "totalMarginUsed": "178.89415"},
            "withdrawable": "0.0",
        }
        spot_open = {
            "balances": [{"coin": "USDC", "total": "375.93972", "hold": "178.924733"}],
            "tokenToAvailableAfterMaintenance": [[0, "365.24167"]],
        }
        eq_unified = compute_hl_combined_equity(user_open, spot_open, abstraction="unifiedAccount")
        self.assertTrue(eq_unified["is_unified"])
        self.assertAlmostEqual(eq_unified["account_val"], 375.93972, places=4)
        self.assertAlmostEqual(eq_unified["margin_ratio"], 178.89415 / 375.93972, places=5)
        self.assertAlmostEqual(eq_unified["withdrawable"], 375.93972 - 178.924733, places=4)

        # 2. Unified Account 空仓场景：仅 Spot 余额 $488.08
        eq_idle = compute_hl_combined_equity(
            {"marginSummary": {"accountValue": "0.0", "totalMarginUsed": "0.0"}, "withdrawable": "0.0"},
            {"balances": [{"coin": "USDC", "total": "488.08", "hold": "0.0"}], "tokenToAvailableAfterMaintenance": [[0, "488.08"]]},
            abstraction="unifiedAccount",
        )
        self.assertTrue(eq_idle["is_unified"])
        self.assertAlmostEqual(eq_idle["account_val"], 488.08, places=4)
        self.assertEqual(eq_idle["margin_ratio"], 0.0)
        self.assertAlmostEqual(eq_idle["withdrawable"], 488.08, places=4)

        # 3. Portfolio Margin 与 abstraction 缺省时的自动推断
        eq_pm = compute_hl_combined_equity(user_open, spot_open, abstraction="portfolioMargin")
        self.assertTrue(eq_pm["is_unified"])
        self.assertAlmostEqual(eq_pm["account_val"], 375.93972, places=4)

        eq_inferred = compute_hl_combined_equity(user_open, spot_open, abstraction=None)
        self.assertTrue(eq_inferred["is_unified"])
        self.assertAlmostEqual(eq_inferred["account_val"], 375.93972, places=4)

        # 4. 传统分仓模式 (disabled)：Perp 与 Spot 资金独立累加，占保率按 Perp 净值计算
        eq_seg = compute_hl_combined_equity(
            {"marginSummary": {"accountValue": "300.0", "totalMarginUsed": "150.0"}, "withdrawable": "120.0"},
            {"balances": [{"coin": "USDC", "total": "100.0", "hold": "0.0"}]},
            abstraction="disabled",
        )
        self.assertFalse(eq_seg["is_unified"])
        self.assertAlmostEqual(eq_seg["account_val"], 400.0, places=4)
        self.assertAlmostEqual(eq_seg["margin_ratio"], 0.5, places=5)
        self.assertAlmostEqual(eq_seg["withdrawable"], 220.0, places=4)

        # 5. get_hl_combined_account_state 集成缓存与 query_user_abstraction_state 调用
        injected_stub = False
        if "web3" not in sys.modules:
            fake_web3_mod = types.ModuleType("web3")

            class _FakeWeb3:
                @staticmethod
                def to_checksum_address(addr):
                    return addr

            fake_web3_mod.Web3 = _FakeWeb3
            sys.modules["web3"] = fake_web3_mod
            injected_stub = True

        try:
            univ3 = importlib.import_module("univ3_helpers")
            univ3._HL_ABSTRACTION_CACHE.clear()

            class _FakeInfo:
                def __init__(self):
                    self.abs_calls = 0

                def user_state(self, _addr):
                    return user_open

                def spot_user_state(self, _addr):
                    return spot_open

                def query_user_abstraction_state(self, _addr):
                    self.abs_calls += 1
                    return "unifiedAccount"

            fake_info = _FakeInfo()
            res1 = univ3.get_hl_combined_account_state(fake_info, "0x5e916C9B12694dA2098cD4F1dd7A97318Dd07cF3")
            res2 = univ3.get_hl_combined_account_state(fake_info, "0x5e916C9B12694dA2098cD4F1dd7A97318Dd07cF3")
            self.assertEqual(fake_info.abs_calls, 1)
            self.assertAlmostEqual(res1["account_val"], 375.93972, places=4)
            self.assertAlmostEqual(res2["account_val"], 375.93972, places=4)
        finally:
            if injected_stub:
                sys.modules.pop("web3", None)

    def test_step1_capital_efficiency_and_downside_lock_hold(self):
        from risk_engine import (
            compute_adaptive_hl_cross_leverage,
            get_lp_pool_spec,
            resolve_alloc_pcts_config,
            validate_and_balance_alloc_pcts,
        )

        self.assertEqual(get_lp_pool_spec("WBTC/USDC")["pair_id"], "WBTC_USDC")
        self.assertEqual(get_lp_pool_spec("WBTC_WETH")["pair_id"], "WBTC_ETH")
        self.assertTrue(get_lp_pool_spec("WBTC_ETH")["is_dual_volatile"])
        self.assertEqual(get_lp_pool_spec("ETH_USDC")["base_coin"], "ETH")

        # High efficiency allocation presets & migration
        self.assertEqual(
            resolve_alloc_pcts_config("", "", "", efficiency_mode="high", pool_pair="WBTC_USDC"),
            (0.0, 78.0, 22.0, False),
        )
        self.assertEqual(
            resolve_alloc_pcts_config("", "", "", efficiency_mode="high", pool_pair="WBTC_ETH"),
            (0.0, 72.0, 28.0, False),
        )
        self.assertEqual(
            resolve_alloc_pcts_config("10", "65", "25", efficiency_mode="high", pool_pair="WBTC_USDC"),
            (0.0, 78.0, 22.0, True),
        )

        # Validation allows 0/78/22 and 0/72/28 in high-efficiency mode
        self.assertEqual(
            validate_and_balance_alloc_pcts(0.0, 78.0, 22.0, efficiency_mode="high"),
            (0.0, 78.0, 22.0, None),
        )
        self.assertEqual(
            validate_and_balance_alloc_pcts(0.0, 72.0, 28.0, efficiency_mode="high", pool_pair="WBTC_ETH"),
            (0.0, 72.0, 28.0, None),
        )

        # Auto 5x cross leverage at compressed margin (22%) / dual-volatile higher leverage
        lev_hi, _ = compute_adaptive_hl_cross_leverage(
            "auto", hedged_pct=78.0, margin_pct=22.0, notional_leverage=2.2
        )
        self.assertEqual(lev_hi, 5)
        lev_dual, _ = compute_adaptive_hl_cross_leverage(
            "auto", hedged_pct=72.0, margin_pct=28.0, notional_leverage=1.8, is_dual_volatile=True
        )
        self.assertGreaterEqual(lev_dual, 4)

        # Downside Zero-IL Lock-Hold: DOWN holds for 7200s while UP recenters at 600s
        common = dict(
            lp_in_range=False,
            lp_val_usd=1000.0,
            delta_usd=5.0,
            effective_threshold_usd=50.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            arb_idle_usdc=40.0,
            out_of_range_since=1000.0,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            price_move_30m_pct=0.01,
            oor_edge_distance_pct=0.015,
            downside_oor_confirm_sec=7200,
        )
        d_down_wait = evaluate_autonomous_risk(now_ts=2800.0, oor_direction="DOWN", **common)
        self.assertFalse(d_down_wait["recenter_eth"])
        self.assertTrue(d_down_wait["downside_lock_hold"])
        self.assertEqual(d_down_wait["effective_oor_confirm_sec"], 7200)

        d_down_ready = evaluate_autonomous_risk(now_ts=8250.0, oor_direction="DOWN", **common)
        self.assertTrue(d_down_ready["recenter_eth"])

        d_up_ready = evaluate_autonomous_risk(now_ts=1650.0, oor_direction="UP", **common)
        self.assertTrue(d_up_ready["recenter_eth"])
        self.assertFalse(d_up_ready["downside_lock_hold"])
        self.assertEqual(d_up_ready["effective_oor_confirm_sec"], 600)

        # High-efficiency leverage cutoff raised to 3.6x
        d_lev_ok = evaluate_autonomous_risk(
            now_ts=3000.0,
            lp_in_range=True,
            lp_val_usd=1000.0,
            delta_usd=5.0,
            effective_threshold_usd=50.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            notional_leverage=3.2,
            liq_distance_pct=0.40,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            max_notional_leverage=3.6,
        )
        self.assertIsNone(d_lev_ok["emergency_reason"])

        d_lev_crit = evaluate_autonomous_risk(
            now_ts=3000.0,
            lp_in_range=True,
            lp_val_usd=1000.0,
            delta_usd=5.0,
            effective_threshold_usd=50.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.002,
            margin_ratio=0.45,
            notional_leverage=3.7,
            liq_distance_pct=0.40,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=0.0,
            trades_24h_count=0,
            max_notional_leverage=3.6,
        )
        self.assertIn("LEVERAGE_CRITICAL", d_lev_crit["emergency_reason"])

    def test_step2_wbtc_eth_dual_pool_ratio_bands_and_metrics(self):
        import importlib
        import sys
        import types
        from risk_engine import build_ratio_candles, compute_idle_sweep_plan

        btc_candles = [{"t": 1000 + i * 3600, "h": str(90000 + (i % 3) * 150), "l": str(89800 - (i % 3) * 150), "c": str(89950 + (i % 4) * 50)} for i in range(42)]
        eth_candles = [{"t": 1000 + i * 3600, "h": str(3005 + (i % 3) * 5), "l": str(2995 - (i % 3) * 5), "c": str(3000 + (i % 4) * 1.5)} for i in range(42)]
        ratio_candles = build_ratio_candles(btc_candles, eth_candles)
        self.assertEqual(len(ratio_candles), 42)
        sym_dual, reason_dual = compute_adaptive_eth_range_from_candles(ratio_candles, "auto", profile="dual_pair")
        self.assertIn(sym_dual, (0.04, 0.05, 0.065, 0.085))
        self.assertIn("4%", reason_dual)

        sweep_btc = compute_idle_sweep_plan(
            arb_idle_usdc=45.0,
            arb_idle_usdt=0.0,
            arb_idle_weth=0.0,
            eth_mark_px=3000.0,
            idle_usdc_reserve_target=40.0,
            arb_idle_wbtc=0.0002,
            btc_mark_px=90000.0,
        )
        self.assertAlmostEqual(sweep_btc["sweep_wbtc_usd"], 18.0)
        self.assertAlmostEqual(sweep_btc["eth_lp_sweep_usd"], 23.0)

        injected_stub = False
        if "web3" not in sys.modules:
            fake_web3_mod = types.ModuleType("web3")

            class _FakeWeb3:
                @staticmethod
                def to_checksum_address(addr):
                    return addr

            fake_web3_mod.Web3 = _FakeWeb3
            sys.modules["web3"] = fake_web3_mod
            injected_stub = True

        try:
            univ3 = importlib.import_module("univ3_helpers")
            lp_dual = {
                "token0": univ3.ARB_WBTC,
                "token1": univ3.ARB_WETH,
                "dec0": 8,
                "dec1": 18,
                "amount0": 0.008,
                "amount1": 0.24,
                "price_lower": 28.5,
                "price_upper": 31.5,
                "pool_price": 30.0,
                "fees0": 0.00001,
                "fees1": 0.0003,
            }
            m_dual = univ3.extract_lp_pool_metrics(lp_dual, eth_mark_px=3000.0, btc_mark_px=90000.0)
            self.assertEqual(m_dual["pair_id"], "WBTC_ETH")
            self.assertTrue(m_dual["is_dual_volatile"])
            self.assertEqual(m_dual["hedge_coins"], ("BTC", "ETH"))
            self.assertAlmostEqual(m_dual["target_shorts"]["BTC"], 0.008)
            self.assertAlmostEqual(m_dual["target_shorts"]["ETH"], 0.24)
            self.assertAlmostEqual(m_dual["lp_value_usd"], 0.008 * 90000.0 + 0.24 * 3000.0)
            self.assertAlmostEqual(m_dual["ext_ref_display"], 30.0)

            lp_wbtc = {
                "token0": univ3.ARB_WBTC,
                "token1": univ3.ARB_USDC,
                "dec0": 8,
                "dec1": 6,
                "amount0": 0.01,
                "amount1": 450.0,
                "price_lower": 85000.0,
                "price_upper": 95000.0,
                "pool_price": 90000.0,
                "fees0": 0.00002,
                "fees1": 1.5,
            }
            m_wbtc = univ3.extract_lp_pool_metrics(lp_wbtc, eth_mark_px=3000.0, btc_mark_px=90000.0)
            self.assertEqual(m_wbtc["pair_id"], "WBTC_USDC")
            self.assertFalse(m_wbtc["is_dual_volatile"])
            self.assertEqual(m_wbtc["hedge_coins"], ("BTC",))
            self.assertAlmostEqual(m_wbtc["target_shorts"]["BTC"], 0.01)
            self.assertAlmostEqual(m_wbtc["target_shorts"]["ETH"], 0.0)
            self.assertAlmostEqual(m_wbtc["lp_value_usd"], 1350.0)
        finally:
            if injected_stub:
                sys.modules.pop("web3", None)

    def test_isolated_barbell_margin_exclusion_prevents_false_emergency(self):
        from risk_engine import compute_hl_combined_equity, compute_lp_hedge_margin_metrics

        # Replicate live diagnostic snapshot (2026-12-11 22:55):
        # WBTC/ETH cross hedges ($87.27 + $76.88 = $164.16 marginUsed, $820.79 notional)
        # + SOL 5x isolated Barbell (-22.97 SOL, $265.31 marginUsed) on $711.76 unifiedAccount
        user_state = {
            "marginSummary": {"accountValue": "430.721415", "totalMarginUsed": "429.464403"},
            "withdrawable": "282.292643",
            "assetPositions": [
                {
                    "position": {
                        "coin": "ETH",
                        "leverage": {"type": "cross", "value": 5},
                        "marginUsed": "87.2732",
                    }
                },
                {
                    "position": {
                        "coin": "BTC",
                        "leverage": {"type": "cross", "value": 5},
                        "marginUsed": "76.884824",
                    }
                },
                {
                    "position": {
                        "coin": "SOL",
                        "leverage": {"type": "isolated", "value": 5},
                        "marginUsed": "265.306379",
                    }
                },
            ],
        }
        spot_state = {
            "balances": [{"coin": "USDC", "total": "711.757046", "hold": "429.464403"}],
            "tokenToAvailableAfterMaintenance": [[0, "690.0"]],
        }
        combo = compute_hl_combined_equity(user_state, spot_state, abstraction="unifiedAccount")
        # Naive account-wide ratio was 60.34% (dangerously close to 65% alert / 68% rescue)
        self.assertGreater(combo["margin_ratio"], 0.60)

        metrics = compute_lp_hedge_margin_metrics(
            margin_base=combo["account_val"],
            total_margin_used=combo["margin_used"],
            asset_positions=user_state["assetPositions"],
            hedge_coins=("BTC", "ETH"),
            lp_notional_usd=436.366 + 384.42412,
        )
        self.assertAlmostEqual(metrics["isolated_margin_used"], 265.306379, places=4)
        self.assertAlmostEqual(metrics["lp_account_val"], 711.757046 - 265.306379, places=4)
        self.assertAlmostEqual(metrics["lp_margin_used"], 164.158024, places=4)
        # True LP cross margin ratio is ~36.77%, true cash-cow leverage is ~1.84x
        self.assertAlmostEqual(metrics["lp_margin_ratio"], 0.367696, places=4)
        self.assertAlmostEqual(metrics["lp_notional_leverage"], 1.838479, places=3)

        # High efficiency (0/72/28) + 25% Barbell stress test: total_margin_ratio >= 78%,
        # yet true LP cross margin ratio remains ~45% -> MUST NOT trigger MARGIN_RESCUE or MARGIN_CRITICAL
        stress = compute_lp_hedge_margin_metrics(
            margin_base=650.0,
            total_margin_used=520.0,  # 80.0% naive -> would false-trigger MARGIN_CRITICAL (>=78%)!
            asset_positions=[
                {"position": {"coin": "ETH", "leverage": {"type": "cross", "value": 5}, "marginUsed": "95.0"}},
                {"position": {"coin": "BTC", "leverage": {"type": "cross", "value": 5}, "marginUsed": "85.0"}},
                {"position": {"coin": "SOL", "leverage": {"type": "isolated", "value": 5}, "marginUsed": "340.0"}},
            ],
            hedge_coins=("BTC", "ETH"),
            lp_notional_usd=900.0,
        )
        self.assertGreater(stress["total_margin_ratio"], 0.78)
        self.assertLess(stress["lp_margin_ratio"], 0.60)
        d = evaluate_autonomous_risk(
            now_ts=5000.0,
            lp_in_range=True,
            lp_val_usd=900.0,
            delta_usd=10.0,
            effective_threshold_usd=49.0,
            stable_present=False,
            stable_in_range=True,
            stable_price=1.0,
            price_divergence=0.001,
            margin_ratio=stress["lp_margin_ratio"],
            notional_leverage=stress["lp_notional_leverage"],
            liq_distance_pct=0.55,
            arb_idle_usdc=40.0,
            out_of_range_since=None,
            stable_oor_since=None,
            severe_depeg_streak=0,
            severe_div_since=None,
            last_recenter_ts=0.0,
            recenter_count_24h=0,
            last_trade_ts=4000.0,
            trades_24h_count=2,
            max_notional_leverage=3.6,
        )
        self.assertIsNone(d["emergency_reason"])
        self.assertEqual(d["rescue_deposit_usdc"], 0.0)


if __name__ == "__main__":
    unittest.main()



