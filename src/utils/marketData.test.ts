import test from 'node:test';
import assert from 'node:assert/strict';
import {
  parseBinanceKlines,
  parseBinance24hSnapshots,
  parseOkxCandles,
  parseOkxSwapSnapshots,
  parseOkxFundingAnnualPct,
  getRangeFetchSpec,
} from './marketData.ts';

test('parseBinanceKlines sorts ascending and filters invalid rows', () => {
  const raw = [
    [1700014400000, '1410', '1420', '1400', '1415', '1200'],
    [1700000000000, '1400', '1412', '1395', '1410', '980'],
    ['bad'],
  ];
  const candles = parseBinanceKlines(raw);
  assert.equal(candles.length, 2);
  assert.equal(candles[0].timestamp, 1700000000000);
  assert.equal(candles[1].close, 1415);
});

test('parseBinance24hSnapshots builds BTC and ETH snapshots with funding', () => {
  const raw = [
    {
      symbol: 'BTCUSDT',
      lastPrice: '45000',
      prevClosePrice: '50000',
      priceChangePercent: '-10.0',
      quoteVolume: '5000000000',
    },
    {
      symbol: 'ETHUSDT',
      lastPrice: '1410',
      prevClosePrice: '1500',
      priceChangePercent: '-6.0',
      quoteVolume: '2000000000',
    },
  ];
  const snaps = parseBinance24hSnapshots(raw, { BTC: 8.5, ETH: 10.2 });
  assert.ok(snaps);
  assert.equal(snaps.BTC.markPx, 45000);
  assert.equal(snaps.BTC.dayChangePct, -10);
  assert.equal(snaps.ETH.annualFundingPct, 10.2);
});

test('parseOkxCandles, parseOkxSwapSnapshots, and parseOkxFundingAnnualPct work end to end', () => {
  const candleJson = {
    code: '0',
    data: [
      ['1700014400000', '1410', '1420', '1398', '1412', '5000'],
      ['1700000000000', '1400', '1415', '1390', '1410', '4000'],
    ],
  };
  const candles = parseOkxCandles(candleJson);
  assert.equal(candles.length, 2);
  assert.equal(candles[0].timestamp, 1700000000000);

  const tickersJson = {
    code: '0',
    data: [
      { instId: 'BTC-USDT-SWAP', last: '45100', open24h: '46000', volCcy24h: '12000' },
      { instId: 'ETH-USDT-SWAP', last: '1411', open24h: '1500', volCcy24h: '100000' },
    ],
  };
  const snaps = parseOkxSwapSnapshots(tickersJson, { BTC: 3.285, ETH: -2.92 });
  assert.ok(snaps);
  assert.equal(snaps.ETH.markPx, 1411);
  assert.ok(snaps.ETH.dayChangePct < 0);

  const annual = parseOkxFundingAnnualPct({ data: [{ fundingRate: '0.0001' }] });
  assert.ok(annual !== null);
  assert.ok(Math.abs(annual - 10.95) < 0.01);
});

test('getRangeFetchSpec returns expected intervals and limits', () => {
  assert.equal(getRangeFetchSpec('24h').okxBar, '1H');
  assert.equal(getRangeFetchSpec('7d').limit, 43);
  assert.equal(getRangeFetchSpec('30d').binanceInterval, '1d');
});
