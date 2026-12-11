import test from 'node:test';
import assert from 'node:assert/strict';
import { computeHlCombinedEquity, computeLpHedgeMarginMetrics } from './hyperliquid';

test('unifiedAccount avoids double-counting perp accountValue inside spot USDC total', () => {
  const userState = {
    marginSummary: { accountValue: '176.423016', totalMarginUsed: '178.89415' },
    withdrawable: '0.0',
  };
  const spotState = {
    balances: [{ coin: 'USDC', total: '375.93972', hold: '178.924733' }],
    tokenToAvailableAfterMaintenance: [[0, '365.24167']],
  };

  const res = computeHlCombinedEquity(userState, spotState, 'unifiedAccount');
  assert.equal(res.isUnified, true);
  assert.ok(Math.abs(res.accountValue - 375.93972) < 1e-4);
  assert.ok(Math.abs(res.marginRatioPct - (178.89415 / 375.93972) * 100) < 1e-3);
  assert.ok(Math.abs(res.withdrawable - (375.93972 - 178.924733)) < 1e-4);
});

test('unifiedAccount idle balance without open perp position uses spot total directly', () => {
  const res = computeHlCombinedEquity(
    { marginSummary: { accountValue: '0.0', totalMarginUsed: '0.0' }, withdrawable: '0.0' },
    { balances: [{ coin: 'USDC', total: '488.08', hold: '0.0' }], tokenToAvailableAfterMaintenance: [[0, '488.08']] },
    'unifiedAccount',
  );
  assert.equal(res.isUnified, true);
  assert.equal(res.accountValue, 488.08);
  assert.equal(res.marginRatioPct, 0);
  assert.equal(res.withdrawable, 488.08);
});

test('falls back to tokenToAvailableAfterMaintenance inference when abstraction response is omitted', () => {
  const res = computeHlCombinedEquity(
    { marginSummary: { accountValue: '176.423016', totalMarginUsed: '178.89415' }, withdrawable: '0.0' },
    {
      balances: [{ coin: 'USDC', total: '375.93972', hold: '178.924733' }],
      tokenToAvailableAfterMaintenance: [[0, '365.24167']],
    },
    null,
  );
  assert.equal(res.isUnified, true);
  assert.ok(Math.abs(res.accountValue - 375.93972) < 1e-4);
});

test('segregated account adds perp and spot balances and computes margin ratio against perp equity', () => {
  const res = computeHlCombinedEquity(
    { marginSummary: { accountValue: '300.0', totalMarginUsed: '150.0' }, withdrawable: '120.0' },
    { balances: [{ coin: 'USDC', total: '100.0', hold: '0.0' }] },
    'disabled',
  );
  assert.equal(res.isUnified, false);
  assert.equal(res.accountValue, 400);
  assert.equal(res.marginRatioPct, 50);
  assert.equal(res.withdrawable, 220);
});

test('computeLpHedgeMarginMetrics excludes isolated Barbell margin from cash-cow LP margin ratio', () => {
  const equity = computeHlCombinedEquity(
    { marginSummary: { accountValue: '430.721415', totalMarginUsed: '429.464403' }, withdrawable: '282.292643' },
    {
      balances: [{ coin: 'USDC', total: '711.757046', hold: '429.464403' }],
      tokenToAvailableAfterMaintenance: [[0, '690.0']],
    },
    'unifiedAccount',
  );
  const metrics = computeLpHedgeMarginMetrics({
    equity,
    assetPositions: [
      { position: { coin: 'ETH', leverage: { type: 'cross' }, marginUsed: '87.2732' } },
      { position: { coin: 'BTC', leverage: { type: 'cross' }, marginUsed: '76.884824' } },
      { position: { coin: 'SOL', leverage: { type: 'isolated' }, marginUsed: '265.306379' } },
    ],
    hedgeCoins: ['BTC', 'ETH'],
  });
  assert.ok(Math.abs(metrics.isolatedMarginUsd - 265.306379) < 1e-4);
  assert.ok(Math.abs(metrics.lpMarginRatioPct - 36.7696) < 0.05);
  assert.ok(Math.abs(metrics.totalMarginRatioPct - 60.3386) < 0.05);
});

