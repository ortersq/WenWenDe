import type { AssetMarketSnapshot, MarketCandle, MarketCoin, MarketRange } from '../types/terminal';

export function parseBinanceKlines(raw: unknown): MarketCandle[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((row) => {
      if (!Array.isArray(row) || row.length < 6) return null;
      const timestamp = Number(row[0] || 0);
      const open = Number(row[1] || 0);
      const high = Number(row[2] || 0);
      const low = Number(row[3] || 0);
      const close = Number(row[4] || 0);
      const volume = Number(row[5] || 0);
      if (timestamp <= 0 || close <= 0) return null;
      return { timestamp, open, high, low, close, volume };
    })
    .filter((c): c is MarketCandle => c !== null)
    .sort((a, b) => a.timestamp - b.timestamp);
}

export function parseBinance24hSnapshots(
  rawTickers: unknown,
  fundingByCoin: Partial<Record<MarketCoin, number>> = {},
): Record<MarketCoin, AssetMarketSnapshot> | null {
  if (!Array.isArray(rawTickers)) return null;
  const map: Partial<Record<MarketCoin, AssetMarketSnapshot>> = {};

  for (const item of rawTickers) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const sym = String(rec.symbol || '').toUpperCase();
    const coin: MarketCoin | null = sym === 'BTCUSDT' ? 'BTC' : sym === 'ETHUSDT' ? 'ETH' : null;
    if (!coin) continue;
    const markPx = Number(rec.lastPrice || 0);
    const prevDayPx = Number(rec.prevClosePrice || rec.openPrice || 0);
    const dayChangePct = Number.isFinite(Number(rec.priceChangePercent))
      ? Number(rec.priceChangePercent)
      : prevDayPx > 0
        ? ((markPx - prevDayPx) / prevDayPx) * 100
        : 0;
    const dayVolumeUsd = Number(rec.quoteVolume || 0);
    map[coin] = {
      coin,
      markPx,
      prevDayPx,
      dayChangePct,
      annualFundingPct: fundingByCoin[coin] ?? 0,
      dayVolumeUsd,
    };
  }

  if (!map.BTC || !map.ETH) return null;
  return { BTC: map.BTC, ETH: map.ETH };
}

export function parseOkxCandles(raw: unknown): MarketCandle[] {
  if (!raw || typeof raw !== 'object') return [];
  const data = (raw as { data?: unknown }).data;
  if (!Array.isArray(data)) return [];
  return data
    .map((row) => {
      if (!Array.isArray(row) || row.length < 6) return null;
      const timestamp = Number(row[0] || 0);
      const open = Number(row[1] || 0);
      const high = Number(row[2] || 0);
      const low = Number(row[3] || 0);
      const close = Number(row[4] || 0);
      const volume = Number(row[5] || 0);
      if (timestamp <= 0 || close <= 0) return null;
      return { timestamp, open, high, low, close, volume };
    })
    .filter((c): c is MarketCandle => c !== null)
    .sort((a, b) => a.timestamp - b.timestamp);
}

export function parseOkxSwapSnapshots(
  rawTickers: unknown,
  fundingByCoin: Partial<Record<MarketCoin, number>> = {},
): Record<MarketCoin, AssetMarketSnapshot> | null {
  if (!rawTickers || typeof rawTickers !== 'object') return null;
  const list = (rawTickers as { data?: unknown }).data;
  if (!Array.isArray(list)) return null;

  const map: Partial<Record<MarketCoin, AssetMarketSnapshot>> = {};
  for (const item of list) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const instId = String(rec.instId || '').toUpperCase();
    const coin: MarketCoin | null =
      instId === 'BTC-USDT-SWAP' ? 'BTC' : instId === 'ETH-USDT-SWAP' ? 'ETH' : null;
    if (!coin) continue;
    const markPx = Number(rec.last || 0);
    const prevDayPx = Number(rec.open24h || 0);
    const dayChangePct = prevDayPx > 0 ? ((markPx - prevDayPx) / prevDayPx) * 100 : 0;
    const volCcy = Number(rec.volCcy24h || 0);
    const dayVolumeUsd = volCcy > 0 && markPx > 0 ? volCcy * markPx : 0;
    map[coin] = {
      coin,
      markPx,
      prevDayPx,
      dayChangePct,
      annualFundingPct: fundingByCoin[coin] ?? 0,
      dayVolumeUsd,
    };
  }

  if (!map.BTC || !map.ETH) return null;
  return { BTC: map.BTC, ETH: map.ETH };
}

export function parseOkxFundingAnnualPct(raw: unknown): number | null {
  if (!raw || typeof raw !== 'object') return null;
  const list = (raw as { data?: unknown }).data;
  if (!Array.isArray(list) || list.length === 0) return null;
  const first = list[0] as Record<string, unknown> | undefined;
  if (!first) return null;
  const rate = Number(first.fundingRate);
  if (!Number.isFinite(rate)) return null;
  // OKX funding settles every 8 hours (3 times/day)
  return rate * 3 * 365 * 100;
}

export function getRangeFetchSpec(range: MarketRange): {
  hlInterval: '1h' | '4h' | '1d';
  binanceInterval: '1h' | '4h' | '1d';
  okxBar: '1H' | '4H' | '1Dutc';
  limit: number;
  durationMs: number;
} {
  if (range === '24h') {
    return {
      hlInterval: '1h',
      binanceInterval: '1h',
      okxBar: '1H',
      limit: 25,
      durationMs: 24 * 60 * 60 * 1000,
    };
  }
  if (range === '7d') {
    return {
      hlInterval: '4h',
      binanceInterval: '4h',
      okxBar: '4H',
      limit: 43,
      durationMs: 7 * 24 * 60 * 60 * 1000,
    };
  }
  return {
    hlInterval: '1d',
    binanceInterval: '1d',
    okxBar: '1Dutc',
    limit: 31,
    durationMs: 30 * 24 * 60 * 60 * 1000,
  };
}
