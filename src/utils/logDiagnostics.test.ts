import test from 'node:test';
import assert from 'node:assert/strict';
import {
  analyzeBackendLogs,
  DEFAULT_ARB_ETH_RECENTER_GAS_ETH,
  formatDiagnosticsCliReport,
} from './logDiagnostics';

test('analyzeBackendLogs accurately parses legacy logs, epoch jumps, fees, and recenter wear', () => {
  const logs = [
    // Epoch 1 ($100) on 12-05 morning
    '2026-12-05 09:00:00,000 [INFO] [巡检] 总资产=$99.20 (净盈亏 -0.80 / -0.80%) | LP=0.0120 ETH + 20.00 USDC (InRange=True, 区间=[$1350, $1500]) | HL空单=-0.0120 ETH (净值=$20.00, 保证金=45.0%)',
    // Epoch 2 ($1500) restart on 12-06
    '2026-12-06 08:00:00,000 [INFO] 🔄 执行模式 3：【一键重新开始（安全清仓 + 重建新仓）】',
    '2026-12-06 08:01:00,000 [INFO] 💾 已记录初始总本金 INITIAL_CAPITAL_USD=1500.00 到 .env',
    '2026-12-06 23:55:00,000 [INFO] [巡检] 总资产=$1501.50 (净盈亏 +1.50 / +0.10%) | LP=0.4000 ETH + 400.00 USDC (InRange=True, 区间=[$1380, $1560]) | HL空单=-0.4000 ETH (净值=$450.00, 保证金=45.0%)',
    // 12-07 compound + legacy recenter + orders
    '2026-12-07 10:00:00,000 [INFO] 🌾 [自动利滚利复投] 正在领取 LP #5795648 手续费 (~$3.50) 并按区间比例原地复投...',
    '2026-12-07 14:00:00,000 [INFO] ⚡ 发送真实订单: 卖出加空 (Short) 0.0300 ETH (~$45.00), 限价=$1500.0 (滑点上限 0.50%)',
    '2026-12-07 16:38:28,776 [INFO] 🔄 正在执行【ETH LP 重置到新台阶】(持续出圈 10 分钟自动重开 | ±7%)...',
    '2026-12-07 16:39:01,070 [INFO] 💱 Swap 完成: 收到 200000000000000000 最小单位代币 (0x82aF49447D8a07e3bd95BD0d56f35241523fBab1)',
    '2026-12-07 16:39:11,841 [INFO] 🎉 成功铸造 Uniswap V3 LP NFT! Token ID = 5799385',
    '2026-12-07 16:39:17,085 [INFO] ⚡ 发送真实订单: 卖出加空 (Short) 0.0400 ETH (~$60.00), 限价=$1500.0 (滑点上限 1.20%)',
    '2026-12-07 23:55:00,000 [INFO] [巡检] 总资产=$1505.20 (净盈亏 +5.20 / +0.35%) | LP=0.4100 ETH + 410.00 USDC (InRange=True, 区间=[$1395, $1605]) | HL空单=-0.4100 ETH (净值=$452.00, 保证金=46.0%)',
    // 12-08 exact measured [重开结算]
    '2026-12-08 11:00:00,000 [INFO] 🔄 正在执行【ETH LP 重置到新台阶】(区间收窄集中提效 (±11.1% -> ±6.0%))...',
    '2026-12-08 11:00:40,000 [INFO] 📊 [重开结算] NFT #5799385->#5800001 | 领取手续费=$2.1000 | 换币规模=$420.00 | 滑点与池费磨损=$0.4500 | Gas磨损=$0.3000 (0.000200 ETH) | 合计磨损=$0.7500 | 新区间=[$1410, $1590]',
    '2026-12-08 23:55:00,000 [INFO] [巡检] 总资产=$1509.00 (净盈亏 +9.00 / +0.60%) | LP=0.4200 ETH + 420.00 USDC (InRange=True, 区间=[$1410, $1590]) | HL空单=-0.4200 ETH (净值=$455.00, 保证金=46.0%)',
  ];

  const report = analyzeBackendLogs({
    rawLogLines: logs,
    days: 4,
    referenceDateYmd: '2026-12-08',
    botState: {
      timestamp: new Date(2026, 11, 8, 23, 59, 0).toISOString(),
      pnl: {
        initial_capital_usd: 1500,
        total_portfolio_usd: 1509.5,
        net_pnl_usd: 9.5,
        net_pnl_pct: 0.63,
        total_unclaimed_fees_usd: 1.4,
        eth_lp_fees_usd: 1.4,
        stable_pool_fees_usd: 0,
        hl_unrealized_pnl_usd: 0,
        arb_gas_eth: 0.005,
        arb_idle_usdc: 40,
      },
      hyperliquid: {
        account_val: 455,
        margin_ratio_pct: 46,
        eth_szi: -0.42,
        mark_px: 1500,
        annual_funding_pct: 10,
      },
    },
  });

  // 2 recenters total (1 legacy estimated on 12-07, 1 measured on 12-08)
  assert.equal(report.summary.totalRecenters, 2);
  assert.equal(report.summary.measuredRecenterCount, 1);
  assert.equal(report.summary.estimatedRecenterCount, 1);

  // Fee income: compound ($3.50) + measured recenter ($2.10) + active unclaimed ($1.40) = $7.00
  assert.equal(report.summary.claimedCompoundFeesUsd, 3.5);
  assert.equal(report.summary.recenterCollectedFeesUsd, 2.1);
  assert.equal(report.summary.activeUnclaimedFeesUsd, 1.4);
  assert.equal(report.summary.totalFeeIncomeUsd, 7.0);

  // Legacy 12-07 recenter swap was 0.2 ETH * $1500 = $300 + HL $60
  const expectedLegacySlip = 300 * 0.0008 + 60 * 0.0005; // 0.27
  const expectedLegacyGas = DEFAULT_ARB_ETH_RECENTER_GAS_ETH * 1500; // 0.27
  assert.ok(Math.abs(report.summary.totalRecenterGasUsd - (expectedLegacyGas + 0.3)) < 0.01);
  assert.ok(Math.abs(report.summary.totalRecenterSlippageUsd - (expectedLegacySlip + 0.45)) < 0.01);

  // Epoch-aware daily net PnL checks:
  // 12-05: -0.80 (Epoch 1)
  // 12-06: +1.50 (Epoch 2 started, does NOT subtract 12-05's -0.80 or jump by +1400)
  // 12-07: +5.20 - 1.50 = +3.70
  // 12-08: +9.50 - 5.20 = +4.30 (includes live botState at 23:59)
  const d05 = report.dailySeries.find((d) => d.date === '2026-12-05');
  const d06 = report.dailySeries.find((d) => d.date === '2026-12-06');
  const d07 = report.dailySeries.find((d) => d.date === '2026-12-07');
  const d08 = report.dailySeries.find((d) => d.date === '2026-12-08');
  assert.equal(d05?.dailyNetPnlUsd, -0.8);
  assert.equal(d06?.dailyNetPnlUsd, 1.5);
  assert.equal(d07?.dailyNetPnlUsd, 3.7);
  assert.equal(d08?.dailyNetPnlUsd, 4.3);
  assert.equal(report.summary.periodNetPnlUsd, 8.7);
  assert.equal(d08?.cumulativeNetPnlUsd, 8.7);

  const cliText = formatDiagnosticsCliReport(report);
  assert.ok(cliText.includes('自动重开频率'));
  assert.ok(cliText.includes('手续费收入总额'));
  assert.ok(cliText.includes('重开磨损拆解'));
});

test('analyzeBackendLogs handles structured bot_events.jsonl without double counting', () => {
  const ts = new Date(2026, 11, 8, 12, 0, 0).getTime();
  const report = analyzeBackendLogs({
    rawLogLines: [
      '2026-12-08 12:00:00,000 [INFO] 🔄 正在执行【ETH LP 重置到新台阶】(持续出圈 10 分钟自动重开)...',
    ],
    eventJsonlLines: [
      JSON.stringify({
        ts: ts + 15_000,
        type: 'eth_recenter',
        trigger_source: '持续出圈 10 分钟自动重开',
        old_nft_id: 100,
        new_nft_id: 101,
        collected_fees_usd: 4.2,
        swap_notional_usd: 510,
        hl_align_notional_usd: 120,
        slippage_usd: 0.62,
        gas_eth: 0.0002,
        gas_usd: 0.31,
        total_wear_usd: 0.93,
      }),
    ],
    days: 3,
    referenceDateYmd: '2026-12-08',
  });

  assert.equal(report.summary.totalRecenters, 1);
  assert.equal(report.summary.measuredRecenterCount, 1);
  assert.equal(report.summary.estimatedRecenterCount, 0);
  assert.equal(report.summary.totalRecenterWearUsd, 0.93);
  assert.equal(report.summary.recenterCollectedFeesUsd, 4.2);
});

test('analyzeBackendLogs tracks Maker ALO fills and fee savings vs IOC Taker orders', () => {
  const ts = new Date(2026, 11, 8, 15, 0, 0).getTime();
  const report = analyzeBackendLogs({
    rawLogLines: [
      '2026-12-08 15:00:00,000 [INFO] 🎯 Maker ALO 成交: 卖出加空 (Short) 0.1000 ETH (~$150.00), 成交价=$1500.00 | 省费 +$0.0450',
      '2026-12-08 16:00:00,000 [INFO] ⚡ 发送真实订单 [IOC_NORMAL]: 买入平空 (Reduce) 0.0500 ETH (~$75.00), 限价=$1505.0 (滑点上限 0.50%)',
    ],
    eventJsonlLines: [
      // Matching Maker ALO event inside 30s dedup window must not double count
      JSON.stringify({
        ts: ts + 2_000,
        type: 'hl_order',
        exec_mode: 'MAKER_ALO',
        notional_usd: 150,
        est_fee_slip_usd: 0.0225,
        saved_vs_taker_usd: 0.045,
      }),
      // Separate structured Maker event
      JSON.stringify({
        ts: ts + 7_200_000,
        type: 'hl_order',
        exec_mode: 'MAKER_ALO',
        notional_usd: 200,
        est_fee_slip_usd: 0.03,
        saved_vs_taker_usd: 0.06,
      }),
    ],
    days: 3,
    referenceDateYmd: '2026-12-08',
  });

  assert.equal(report.summary.totalHedgeTrades, 3);
  assert.equal(report.summary.makerOrderCount, 2);
  assert.equal(report.summary.takerOrderCount, 1);
  assert.ok(Math.abs((report.summary.makerSharePct ?? 0) - 66.67) < 0.02);
  assert.ok(Math.abs(report.summary.totalSavedVsTakerUsd - 0.105) < 0.001);
});

test('analyzeBackendLogs tracks hl_grid patrols and pure Maker grid fills', () => {
  const report = analyzeBackendLogs({
    rawLogLines: [
      '2026-12-13 08:00:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1548.84 (净盈亏 +0.00 / +0.00%) | ETH=$1480.00',
      '2026-12-13 09:00:00,000 [INFO] 🔔 [网格成交 · ETH] BUY 0.2000 @ $1470.00 | 已实现=+0.0000 | 持仓=+0.2000',
      '2026-12-13 10:00:00,000 [INFO] 🔔 [网格成交 · PAXG] SELL 0.1000 @ $2680.00 | 已实现=+1.1000 | 持仓=+0.0000',
      '2026-12-13 11:00:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1551.20 (净盈亏 +2.36 / +0.15%) | ETH=$1482.00',
    ],
    days: 2,
    referenceDateYmd: '2026-12-13',
  });

  assert.equal(report.summary.totalHedgeTrades, 2);
  assert.equal(report.summary.makerOrderCount, 2);
  assert.equal(report.summary.makerSharePct, 100);
  assert.equal(report.summary.periodNetPnlUsd, 2.36);
  const d13 = report.dailySeries.find((d) => d.date === '2026-12-13');
  assert.equal(d13?.rebalanceCount, 2);
  assert.equal(d13?.dailyNetPnlUsd, 2.36);
});

