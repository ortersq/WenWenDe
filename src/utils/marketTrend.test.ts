import test from 'node:test';
import assert from 'node:assert/strict';
import { analyzeMarketTrend, computeEmaSeries } from './marketTrend';
import type { MarketCandle } from '../types/terminal';

function makeCandles(closes: number[], spreadRatio = 0.005): MarketCandle[] {
  const baseTs = 1_700_000_000_000;
  return closes.map((close, idx) => {
    const prev = idx === 0 ? close : closes[idx - 1];
    return {
      timestamp: baseTs + idx * 4 * 3600 * 1000,
      open: prev,
      high: close * (1 + spreadRatio),
      low: close * (1 - spreadRatio),
      close,
      volume: 1000 + idx * 10,
    };
  });
}

test('computeEmaSeries follows monotonic progression smoothly', () => {
  const ema = computeEmaSeries([100, 110, 120, 130], 3);
  assert.equal(ema.length, 4);
  assert.equal(ema[0], 100);
  assert.ok(ema[3] > ema[2] && ema[2] > ema[1]);
});

test('analyzeMarketTrend detects uptrend and widens range on big rally', () => {
  const prices = Array.from({ length: 30 }, (_, i) => 1300 + i * 12);
  const analysis = analyzeMarketTrend(makeCandles(prices, 0.01), 'ETH', '7d', 10.95);
  assert.equal(analysis.hasData, true);
  assert.equal(analysis.regime, '上升趋势');
  assert.equal(analysis.recommendedRangePct, 0.11);
  assert.ok(analysis.changePct > 20);
  assert.ok(analysis.emaFastLatest > analysis.emaSlowLatest);
});

test('analyzeMarketTrend detects downtrend and tracks max drawdown', () => {
  const prices = Array.from({ length: 30 }, (_, i) => 46000 - i * 300);
  const analysis = analyzeMarketTrend(makeCandles(prices, 0.008), 'BTC', '7d', 10.95);
  assert.equal(analysis.regime, '下跌趋势');
  assert.ok(analysis.changePct < -15);
  assert.ok(analysis.maxDrawdownPct > 15);
  assert.equal(analysis.recommendedRangePct, 0.11);
});

test('analyzeMarketTrend detects calm range-bound market and recommends tighter ±4.5% fee band', () => {
  const prices = Array.from({ length: 30 }, (_, i) => 1400 + Math.sin(i / 2) * 20);
  const analysis = analyzeMarketTrend(makeCandles(prices, 0.003), 'ETH', '7d', 10.95);
  assert.equal(analysis.regime, '区间震荡');
  assert.equal(analysis.recommendedRangePct, 0.045);
  assert.ok(analysis.amplitudePct < 9);
  assert.ok(analysis.strategyNotes.some((n) => n.includes('正收益')));
});

test('analyzeMarketTrend warns on negative funding rate and handles empty input gracefully', () => {
  const empty = analyzeMarketTrend([], 'BTC', '24h', 0, 44000);
  assert.equal(empty.hasData, false);
  assert.equal(empty.latestPrice, 44000);

  const prices = Array.from({ length: 24 }, (_, i) => 1400 + Math.sin(i) * 35);
  const negFunding = analyzeMarketTrend(makeCandles(prices, 0.01), 'ETH', '24h', -8.5);
  assert.ok(negFunding.strategyNotes.some((n) => n.includes('倒贴')));
});
