import type { MarketCandle, MarketCoin, MarketRange } from '../types/terminal';

export type TrendRegime = '上升趋势' | '下跌趋势' | '区间震荡';

export interface MarketTrendAnalysis {
  hasData: boolean;
  latestPrice: number;
  startPrice: number;
  changePct: number;
  periodHigh: number;
  periodLow: number;
  amplitudePct: number;
  annualizedVolPct: number;
  maxDrawdownPct: number;
  emaFast: number[];
  emaSlow: number[];
  emaFastLatest: number;
  emaSlowLatest: number;
  regime: TrendRegime;
  recommendedRangePct: 0.045 | 0.07 | 0.11;
  recommendedLowerPx: number;
  recommendedUpperPx: number;
  strategyHeadline: string;
  strategyNotes: string[];
}

export function computeEmaSeries(values: number[], period: number): number[] {
  if (values.length === 0) return [];
  const k = 2 / (period + 1);
  const result: number[] = [values[0]];
  for (let i = 1; i < values.length; i += 1) {
    result.push(values[i] * k + result[i - 1] * (1 - k));
  }
  return result;
}

function intervalHours(range: MarketRange): number {
  if (range === '24h') return 1;
  if (range === '7d') return 4;
  return 24;
}

export function analyzeMarketTrend(
  candles: MarketCandle[],
  coin: MarketCoin,
  range: MarketRange,
  annualFundingPct: number,
  liveMarkPx?: number,
): MarketTrendAnalysis {
  if (candles.length === 0) {
    const px = liveMarkPx && liveMarkPx > 0 ? liveMarkPx : 0;
    return {
      hasData: false,
      latestPrice: px,
      startPrice: px,
      changePct: 0,
      periodHigh: px,
      periodLow: px,
      amplitudePct: 0,
      annualizedVolPct: 0,
      maxDrawdownPct: 0,
      emaFast: [],
      emaSlow: [],
      emaFastLatest: px,
      emaSlowLatest: px,
      regime: '区间震荡',
      recommendedRangePct: 0.07,
      recommendedLowerPx: px * 0.93,
      recommendedUpperPx: px * 1.07,
      strategyHeadline: '暂无 K 线数据，请点击刷新获取行情',
      strategyNotes: ['未能读取到有效行情数据，建议先核实网络后再评估区间与仓位。'],
    };
  }

  const closes = candles.map((c) => c.close);
  const startPrice = candles[0].open > 0 ? candles[0].open : closes[0];
  const latestPrice = liveMarkPx && liveMarkPx > 0 ? liveMarkPx : closes[closes.length - 1];
  const changePct = startPrice > 0 ? ((latestPrice - startPrice) / startPrice) * 100 : 0;

  let periodHigh = candles[0].high;
  let periodLow = candles[0].low;
  for (const c of candles) {
    if (c.high > periodHigh) periodHigh = c.high;
    if (c.low < periodLow) periodLow = c.low;
  }
  const amplitudePct = periodLow > 0 ? ((periodHigh - periodLow) / periodLow) * 100 : 0;

  let peak = closes[0];
  let maxDrawdownPct = 0;
  const logReturns: number[] = [];
  for (let i = 0; i < closes.length; i += 1) {
    if (closes[i] > peak) peak = closes[i];
    if (peak > 0) {
      const dd = ((peak - closes[i]) / peak) * 100;
      if (dd > maxDrawdownPct) maxDrawdownPct = dd;
    }
    if (i > 0 && closes[i - 1] > 0 && closes[i] > 0) {
      logReturns.push(Math.log(closes[i] / closes[i - 1]));
    }
  }

  let annualizedVolPct = 0;
  if (logReturns.length >= 2) {
    const mean = logReturns.reduce((acc, r) => acc + r, 0) / logReturns.length;
    const variance = logReturns.reduce((acc, r) => acc + (r - mean) ** 2, 0) / (logReturns.length - 1);
    const periodsPerYear = (365 * 24) / intervalHours(range);
    annualizedVolPct = Math.sqrt(variance) * Math.sqrt(periodsPerYear) * 100;
  }

  const emaFast = computeEmaSeries(closes, 7);
  const emaSlow = computeEmaSeries(closes, 21);
  const emaFastLatest = emaFast[emaFast.length - 1] ?? latestPrice;
  const emaSlowLatest = emaSlow[emaSlow.length - 1] ?? latestPrice;
  const emaSpreadPct = emaSlowLatest > 0 ? ((emaFastLatest - emaSlowLatest) / emaSlowLatest) * 100 : 0;

  const trendThreshold = range === '24h' ? 1.5 : range === '7d' ? 3.0 : 5.0;
  const emaGapThreshold = range === '24h' ? 0.5 : 1.0;

  let regime: TrendRegime = '区间震荡';
  if (changePct >= trendThreshold && emaSpreadPct >= emaGapThreshold) {
    regime = '上升趋势';
  } else if (changePct <= -trendThreshold && emaSpreadPct <= -emaGapThreshold) {
    regime = '下跌趋势';
  }

  // 根据振幅和波动率推荐极速复利 LP 区间宽度 (±4.5% / ±7% / ±11%)
  const highAmpThreshold = range === '24h' ? 7 : range === '7d' ? 16 : 25;
  const lowAmpThreshold = range === '24h' ? 3.5 : range === '7d' ? 9 : 14;

  let recommendedRangePct: 0.045 | 0.07 | 0.11 = 0.07;
  if (amplitudePct >= highAmpThreshold || annualizedVolPct >= 75) {
    recommendedRangePct = 0.11;
  } else if (regime === '区间震荡' && amplitudePct <= lowAmpThreshold && annualizedVolPct < 55) {
    recommendedRangePct = 0.045;
  }

  const recommendedLowerPx = latestPrice * (1 - recommendedRangePct);
  const recommendedUpperPx = latestPrice * (1 + recommendedRangePct);
  const widthLabel = `±${Number((recommendedRangePct * 100).toFixed(1))}%`;

  const notes: string[] = [];
  let strategyHeadline = '';

  if (regime === '区间震荡') {
    strategyHeadline = `当前 ${coin} 处于区间震荡，最适合 Delta 中性 LP 持续赚取手续费`;
    notes.push(
      `近 ${range === '24h' ? '24 小时' : range === '7d' ? '7 天' : '30 天'}振幅 ${amplitudePct.toFixed(1)}%，价格围绕均线往复拉锯，无单边强破位风险，建议采用 ${widthLabel} 区间。`,
    );
  } else if (regime === '上升趋势') {
    strategyHeadline = `当前 ${coin} 偏强单边上行，建议适当放宽区间或留意 HL 空单保证金`;
    notes.push(
      `${coin} 近期涨幅 ${changePct >= 0 ? '+' : ''}${changePct.toFixed(1)}% 且快线高于慢线，LP 会逐步换成 USDC、HL 空单占用会上升，建议使用 ${widthLabel} 降低频繁触顶出圈与加仓损耗。`,
    );
  } else {
    strategyHeadline = `当前 ${coin} 处于下行通道，稳健策略应多留稳定币底池并防急跌插针`;
    notes.push(
      `${coin} 近期回撤 ${changePct.toFixed(1)}%（期间最大回撤 ${maxDrawdownPct.toFixed(1)}%），下行期 LP 会变成更多现货，有 HL 1:1 空单对冲整体可稳住本金；建议采用 ${widthLabel} 区间，并避免此时主动加高风险杠杆。`,
    );
  }

  if (annualFundingPct >= 5) {
    notes.push(
      `Hyperliquid 当前 ${coin} 空头资金费率年化 ${annualFundingPct.toFixed(2)}%（正收益），做空对冲每小时可额外收息，利于稳定收益。`,
    );
  } else if (annualFundingPct < 0) {
    notes.push(
      `Hyperliquid 当前 ${coin} 空头资金费率为负（${annualFundingPct.toFixed(2)}%），空单需要倒贴资金费；稳健运行期可适当提高 USDC/USDT0 稳定池占比。`,
    );
  } else {
    notes.push(
      `Hyperliquid 当前 ${coin} 空头资金费率年化 ${annualFundingPct.toFixed(2)}%，处于中性温和区间，主要收益来源仍为 Uniswap 手续费。`,
    );
  }

  if (coin === 'BTC') {
    notes.push(
      `BTC 波动率通常比 ETH 低一档、深度最稳，适合作为“大盘风向标”与低回撤备选对冲标的（若与 ETH 同向突破，可提前给 ETH 池做好区间预案）。`,
    );
  } else {
    notes.push(
      `当前策略已启用极速高利用率模式：建议配合 ${widthLabel} 参考上下限 [${recommendedLowerPx.toFixed(0)}, ${recommendedUpperPx.toFixed(0)}] 与 10% 稳健池(±0.04%) + 60% ETH LP + 30% HL 保证金（3x 全仓上限）运行，兼顾高收益与下行抗压。`,
    );
  }

  return {
    hasData: true,
    latestPrice,
    startPrice,
    changePct,
    periodHigh,
    periodLow,
    amplitudePct,
    annualizedVolPct,
    maxDrawdownPct,
    emaFast,
    emaSlow,
    emaFastLatest,
    emaSlowLatest,
    regime,
    recommendedRangePct,
    recommendedLowerPx,
    recommendedUpperPx,
    strategyHeadline,
    strategyNotes: notes,
  };
}
