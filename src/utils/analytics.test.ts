import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildPnlAttributionSeries,
  buildTerminalAnalytics,
  classifyRebalanceZone,
  parseDailyRebalancesFromLogs,
  parseHistoryJsonlLines,
} from './analytics';

test('classifyRebalanceZone distinguishes normal, elevated, and frequent rebalance bands', () => {
  assert.equal(classifyRebalanceZone(0), 'normal');
  assert.equal(classifyRebalanceZone(6), 'normal');
  assert.equal(classifyRebalanceZone(7), 'elevated');
  assert.equal(classifyRebalanceZone(11), 'elevated');
  assert.equal(classifyRebalanceZone(12), 'frequent');
  assert.equal(classifyRebalanceZone(17), 'frequent');
});

test('parseDailyRebalancesFromLogs rolls 7 days and counts live orders + LP recenters separately', () => {
  const logs = [
    '2026-12-01 10:00:00,000 [INFO] ⚡ 发送真实订单: 买入平空 (Reduce) 0.01 ETH',
    '2026-12-05 20:13:16,898 [INFO] ⚡ 发送真实订单: 卖出加空 (Short) 0.0126 ETH',
    '2026-12-05 20:33:16,897 [INFO] ⚡ 发送真实订单: 卖出加空 (Short) 0.0123 ETH',
    '2026-12-06 01:24:28,589 [INFO] ⚡ 发送真实订单: 买入平空 (Reduce) 0.0121 ETH',
    '2026-12-06 11:09:40,643 [INFO] ✅ ETH LP 已全自动重开新区间',
    '2026-12-07 10:49:40,221 [INFO] ⚡ 发送真实订单: 买入平空 (Reduce) 0.0104 ETH',
    '2026-12-08 08:50:39,437 [INFO] [巡检] 总资产=$1575.33 (净盈亏 -1.61 / -0.10%)',
  ];

  const days = parseDailyRebalancesFromLogs(logs, { days: 7, referenceDateYmd: '2026-12-08' });
  assert.equal(days.length, 7);
  assert.equal(days[0].date, '2026-12-02');
  assert.equal(days[0].rebalanceCount, 0);

  const dec05 = days.find((d) => d.date === '2026-12-05');
  assert.equal(dec05?.rebalanceCount, 2);
  assert.equal(dec05?.zone, 'normal');

  const dec06 = days.find((d) => d.date === '2026-12-06');
  assert.equal(dec06?.rebalanceCount, 1);
  assert.equal(dec06?.recenterCount, 1);

  const dec08 = days.find((d) => d.date === '2026-12-08');
  assert.equal(dec08?.rebalanceCount, 0);
});

test('buildPnlAttributionSeries filters old capital epoch and anchors LP + HL = Net PnL', () => {
  const logs = [
    '2026-12-04 11:47:50,908 [INFO] [巡检] 总资产=$99.20 (净盈亏 -1.15 / -1.15%) | LP=0.0122 ETH + 20.55 USDC (InRange=True, 区间=[$1438, $1758]) | HL空单=-0.0119 ETH (净值=$20.11, 保证金=47.2%)',
    '2026-12-07 21:31:32,561 [INFO] [巡检] 总资产=$1576.49 (净盈亏 -0.45 / -0.03%) | LP=0.3513 ETH + 480.75 USDC (InRange=True, 区间=[$1312, $1638]) | HL空单=-0.3454 ETH (净值=$388.69, 保证金=43.2%)',
    '2026-12-08 08:50:39,437 [INFO] [巡检] 总资产=$1575.33 (净盈亏 -1.61 / -0.10%) | LP=0.4148 ETH + 388.90 USDC (InRange=True, 区间=[$1312, $1638]) | HL空单=-0.4197 ETH (净值=$396.60, 保证金=50.5%)',
  ];

  const series = buildPnlAttributionSeries({
    historyRecords: [],
    rawLogLines: logs,
    botState: {
      timestamp: '2026-12-08T17:21:52Z',
      pnl: {
        initial_capital_usd: 1576.94,
        total_portfolio_usd: 1575.8,
        net_pnl_usd: -1.14,
        net_pnl_pct: -0.07,
        lp_realized_pnl_usd: -11.63,
        total_unclaimed_fees_usd: 2.48,
        eth_lp_fees_usd: 2.4474,
        stable_pool_fees_usd: 0.0372,
        hl_unrealized_pnl_usd: 10.49,
        arb_gas_eth: 0.00538,
        arb_idle_usdc: 40,
      },
      hyperliquid: {
        account_val: 395.67,
        margin_ratio_pct: 48.1,
        eth_szi: -0.3979,
        unrealized_pnl: 10.49,
        mark_px: 1434,
        annual_funding_pct: 11,
      },
    },
  });

  // Old $99.20 epoch must be filtered out; 2 points from 1576U epoch + 1 live botState point
  assert.equal(series.length, 3);
  assert.equal(series[0].totalPortfolio, 1576.49);
  const last = series[series.length - 1];
  assert.equal(last.netPnl, -1.14);
  assert.equal(last.hlUnrealizedPnl, 10.49);
  assert.equal(last.lpRealizedPnl, -11.63);
  // Accounting identity holds at every point
  for (const pt of series) {
    assert.ok(Math.abs(pt.lpRealizedPnl + pt.hlUnrealizedPnl - pt.netPnl) <= 0.02);
  }
});

test('buildTerminalAnalytics prefers structured bot_history.jsonl and summarizes 7d rebalances', () => {
  const jsonl = [
    JSON.stringify({
      ts: 1796600000000,
      initial_capital_usd: 1576.94,
      total_portfolio_usd: 1576.5,
      net_pnl_usd: -0.44,
      hl_unrealized_pnl_usd: 4.1,
      lp_realized_pnl_usd: -4.54,
      unclaimed_fees_usd: 1.2,
    }),
    JSON.stringify({
      ts: 1796603600000,
      initial_capital_usd: 1576.94,
      total_portfolio_usd: 1577.2,
      net_pnl_usd: 0.26,
      hl_unrealized_pnl_usd: -3.2,
      lp_realized_pnl_usd: 3.46,
      unclaimed_fees_usd: 2.8,
    }),
  ];

  const parsed = parseHistoryJsonlLines([...jsonl, '{bad json']);
  assert.equal(parsed.length, 2);

  const analytics = buildTerminalAnalytics({
    rawLogLines: [
      '2026-12-08 01:00:00,000 [INFO] ⚡ 发送真实订单: 卖出加空 0.01 ETH',
      '2026-12-08 02:00:00,000 [INFO] ⚡ 发送真实订单: 买入平空 0.01 ETH',
    ],
    historyJsonlLines: jsonl,
    botState: null,
    referenceDateYmd: '2026-12-08',
  });

  assert.equal(analytics.rebalanceSummary.todayRebalances, 2);
  assert.equal(analytics.rebalanceSummary.totalRebalances7d, 2);
  assert.equal(analytics.pnlHistory.length, 2);
  assert.equal(analytics.pnlHistory[1].netPnl, 0.26);
});

test('analytics parses hl_grid fill events and grid patrol snapshots', () => {
  const logs = [
    '2026-12-13 08:00:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1549.10 (净盈亏 +0.26 / +0.02%) | ETH=$1480.00',
    '2026-12-13 09:15:00,000 [INFO] 🔔 [网格成交 · ETH] BUY 0.1500 @ $1472.00 | 已实现=+0.0000 | 持仓=+0.1500',
    '2026-12-13 10:30:00,000 [INFO] 🔔 [网格成交 · ETH] SELL 0.1500 @ $1484.00 | 已实现=+1.7400 | 持仓=+0.0000',
    '2026-12-13 11:00:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1551.80 (净盈亏 +2.96 / +0.19%) | ETH=$1484.50',
  ];
  const analytics = buildTerminalAnalytics({
    rawLogLines: logs,
    historyJsonlLines: [],
    botState: null,
    referenceDateYmd: '2026-12-13',
  });
  assert.equal(analytics.rebalanceSummary.todayRebalances, 2);
  assert.equal(analytics.pnlHistory.length, 2);
  assert.equal(analytics.pnlHistory[1].totalPortfolio, 1551.8);
  assert.equal(analytics.pnlHistory[1].netPnl, 2.96);
});
