import test from 'node:test';
import assert from 'node:assert/strict';
import { simulateHedgedPortfolio } from './uniswapMath';

test('100 USDC test setup meets Hyperliquid $10.5 min short order with 40/40/20 split', () => {
  const res = simulateHedgedPortfolio({
    totalCapital: 100,
    stableRatioPct: 40,
    hedgedLpRatioPct: 40,
    baseEthPrice: 2500,
    ethPriceChangePct: 0,
    poolRangePct: 10,
    daysSimulated: 30,
    stableApyPct: 6,
    hedgedLpFeeAprPct: 35,
    fundingAnnualPct: 8,
  });

  assert.equal(res.stableCapital, 40);
  assert.equal(res.hedgedLpCapital, 40);
  assert.equal(res.hlMarginBuffer, 20);
  assert.ok(res.initialShortUsd > 18 && res.initialShortUsd < 22);
  assert.equal(res.hlMinOrderMet, true);
  assert.equal(res.isOutOfRange, false);
  assert.ok(Math.abs(res.impermanentLossUsd) < 1e-6);
});

test('Delta hedge cancels directional crash (-25%) leaving only bounded V3 IL before fees', () => {
  const res = simulateHedgedPortfolio({
    totalCapital: 1000,
    stableRatioPct: 40,
    hedgedLpRatioPct: 40,
    baseEthPrice: 2500,
    ethPriceChangePct: -25,
    poolRangePct: 10,
    daysSimulated: 0,
    stableApyPct: 0,
    hedgedLpFeeAprPct: 0,
    fundingAnnualPct: 0,
  });

  assert.equal(res.isOutOfRange, true);
  assert.equal(res.outOfRangeDirection, 'below');
  assert.equal(res.currentUsdcInLp, 0);
  assert.ok(res.currentEthInLp > res.initialEthInLp);
  // Short PnL offsets crash; net loss equals exact V3 impermanent loss (far smaller than -25% naked loss)
  assert.ok(res.shortPnlUsd > 45);
  assert.ok(Math.abs(res.netProfitUsd - res.impermanentLossUsd) < 1e-6);
  assert.ok(res.netReturnPct > -5 && res.netReturnPct < 0, `Expected bounded IL between -5% and 0%, got ${res.netReturnPct}%`);
});

test('Upside out-of-range (+15%) converts LP to 100% USDC while short absorbs upside', () => {
  const res = simulateHedgedPortfolio({
    totalCapital: 1000,
    stableRatioPct: 40,
    hedgedLpRatioPct: 40,
    baseEthPrice: 2500,
    ethPriceChangePct: 15,
    poolRangePct: 10,
    daysSimulated: 0,
    stableApyPct: 0,
    hedgedLpFeeAprPct: 0,
    fundingAnnualPct: 0,
  });

  assert.equal(res.isOutOfRange, true);
  assert.equal(res.outOfRangeDirection, 'above');
  assert.equal(res.currentEthInLp, 0);
  assert.ok(res.currentUsdcInLp > 400);
  assert.ok(Math.abs(res.netProfitUsd - res.impermanentLossUsd) < 1e-6);
});
