import test from 'node:test';
import assert from 'node:assert/strict';
import {
  computeStrategyHealthMetrics,
  simulateWidthEconomics,
} from './strategySimulator';

test('simulateWidthEconomics reflects narrower LP fee boost vs higher recenter cadence and negative funding drag', () => {
  const tightPos = simulateWidthEconomics({
    capitalUsd: 1500,
    lpAllocationPct: 68,
    widthPct: 5,
    annualFundingPct: 10,
    baselineDailyFeeBpsAt11Pct: 24,
    makerEnabled: true,
  });
  const widePos = simulateWidthEconomics({
    capitalUsd: 1500,
    lpAllocationPct: 68,
    widthPct: 12,
    annualFundingPct: 10,
    baselineDailyFeeBpsAt11Pct: 24,
    makerEnabled: true,
  });

  assert.ok(tightPos.estDailyFeeUsd > widePos.estDailyFeeUsd);
  assert.ok(tightPos.estDailyWearUsd > widePos.estDailyWearUsd);
  assert.ok(tightPos.breakEvenHoursPerRecenter < 48);

  const negFunding = simulateWidthEconomics({
    capitalUsd: 1500,
    lpAllocationPct: 68,
    widthPct: 6,
    annualFundingPct: -25,
    baselineDailyFeeBpsAt11Pct: 24,
    makerEnabled: true,
  });
  assert.ok(negFunding.estDailyFundingUsd < 0);
  assert.ok(negFunding.estNetDailyUsd < tightPos.estNetDailyUsd);
});

test('computeStrategyHealthMetrics handles sparse and populated status safely', () => {
  const empty = computeStrategyHealthMetrics({
    status: null,
    liveHl: null,
    logDiagnostics: null,
  });
  assert.equal(empty.activeCapitalUsd, 0);
  assert.equal(empty.lpFeeAprPct, null);
  assert.equal(empty.makerSharePct, null);

  const populated = computeStrategyHealthMetrics({
    status: {
      serverTime: '2026-12-08T00:00:00Z',
      envExists: true,
      config: {
        dryRun: false,
        pollIntervalSeconds: 30,
        rpcConfigured: true,
        rpcIsEthMainnetError: false,
        hasArbPrivateKey: true,
        unifiedKeyMode: true,
        hasHlMainAddress: true,
        hlMainAddress: '0x0000000000000000000000000000000000000001',
        hasHlAgentKey: true,
        hasExplicitAgentKey: false,
        hasTgConfig: true,
        ethUsdcNftId: '1',
        usdcUsdtNftId: '',
        initialCapitalUsd: 1500,
        allocPcts: { stable: 0, hedgedLp: 68, hlMargin: 32 },
        rebalanceThresholdUsd: null,
        hlMakerFirst: true,
      },
      botState: {
        trades_24h: 4,
        automation: {
          eth_range_trend_bias: 'BULLISH',
          eth_range_lower_pct: 4.9,
          eth_range_upper_pct: 7.1,
          maker_orders_24h: 3,
          maker_saved_usd_24h: 0.42,
        },
        pnl: {
          initial_capital_usd: 1500,
          total_portfolio_usd: 1512,
          net_pnl_usd: 12,
          net_pnl_pct: 0.8,
          total_unclaimed_fees_usd: 4.5,
          eth_lp_fees_usd: 4.5,
          stable_pool_fees_usd: 0,
          hl_unrealized_pnl_usd: 0,
          arb_gas_eth: 0.005,
          arb_idle_usdc: 40,
        },
        hyperliquid: {
          account_val: 480,
          margin_ratio_pct: 42,
          eth_szi: -0.4,
          mark_px: 1500,
          annual_funding_pct: -20,
          avg_funding_24h_pct: -18.5,
          funding_24h_usd: -0.32,
        },
      },
      botStateUpdatedAt: null,
      logs: [],
    },
    liveHl: null,
    logDiagnostics: null,
  });

  assert.equal(populated.fundingCarryStatus, 'guard');
  assert.equal(populated.trendBias, 'BULLISH');
  assert.equal(populated.makerSharePct, 75);
  assert.equal(populated.funding24hUsd, -0.32);
});
