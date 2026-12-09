import type {
  LiveHlResponse,
  LogDiagnosticsReport,
  ServerStatusResponse,
} from '../types/terminal';

export const SIMULATOR_WIDTH_OPTIONS = [5, 6, 7, 9, 12] as const;
export type SimulatorWidthPct = (typeof SIMULATOR_WIDTH_OPTIONS)[number];

export interface WidthSimulationInput {
  capitalUsd: number;
  lpAllocationPct: number;
  widthPct: SimulatorWidthPct;
  annualFundingPct: number;
  baselineDailyFeeBpsAt11Pct?: number;
  makerEnabled?: boolean;
}

export interface WidthSimulationResult {
  widthPct: SimulatorWidthPct;
  concentrationMultiplier: number;
  estDailyFeeUsd: number;
  estDailyFundingUsd: number;
  estDailyWearUsd: number;
  estNetDailyUsd: number;
  estNetAprPct: number;
  estMonthlyNetUsd: number;
  breakEvenHoursPerRecenter: number;
  estDailyRecenters: number;
  healthStatus: 'optimal' | 'marginal' | 'bleeding';
}

export interface StrategyHealthMetrics {
  activeCapitalUsd: number;
  lpDailyFeeUsd: number | null;
  lpFeeAprPct: number | null;
  currentFundingAprPct: number | null;
  avg24hFundingAprPct: number | null;
  funding24hUsd: number | null;
  fundingCarryStatus: 'earning' | 'neutral' | 'paying' | 'guard';
  dailyWearUsd: number | null;
  wearDragAprPct: number | null;
  feeToWearRatio: number | null;
  makerSharePct: number | null;
  makerOrderCount: number;
  totalHedgeOrders: number;
  makerSavedUsd: number;
  trendBias: string;
  rangeLowerPct: number | null;
  rangeUpperPct: number | null;
  oorHysteresisHold: boolean;
  preRecenterHold: boolean;
  antiWhipsawHold: boolean;
  netStrategyAprPct: number | null;
}

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

export function simulateWidthEconomics(input: WidthSimulationInput): WidthSimulationResult {
  const capitalUsd = Math.max(100, input.capitalUsd);
  const lpPct = Math.max(20, Math.min(85, input.lpAllocationPct));
  const widthPct = input.widthPct;
  const baselineBps = Math.max(8, Math.min(90, input.baselineDailyFeeBpsAt11Pct ?? 24));
  const makerEnabled = input.makerEnabled ?? true;

  const lpValUsd = capitalUsd * (lpPct / 100);
  const hlShortNotionalUsd = lpValUsd * 0.5;
  const concentrationMultiplier = round2(11 / widthPct);

  // Uniswap V3 流动性集中度近似反比于带宽，扣减窄区间偶发贴边时间折价 (指数 0.90)
  const effectiveFeeMult = Math.pow(11 / widthPct, 0.9);
  const estDailyFeeUsd = lpValUsd * (baselineBps / 10000) * effectiveFeeMult;

  // Hyperliquid 空单资金费率现金流（+收入 / -贴水支出）
  const estDailyFundingUsd = hlShortNotionalUsd * (input.annualFundingPct / 100 / 365);

  // 自动重开频率与防锯齿对冲磨损模型（±5% 比 ±11% 重开更勤，但有 0.3% 边缘迟滞过滤毛刺）
  const estDailyRecenters = round2(0.14 * Math.pow(11 / widthPct, 1.55));
  const swapNotionalPerRecenter = lpValUsd * 0.34;
  const hlAlignPerRecenter = lpValUsd * 0.1;
  const hlTakerRate = 0.00045;
  const hlEffectiveRate = makerEnabled ? 0.00021 : hlTakerRate;
  const wearPerRecenter = swapNotionalPerRecenter * 0.00055 + hlAlignPerRecenter * hlEffectiveRate + 0.28;

  const estDailyHedgeOrders = 0.55 * Math.pow(11 / widthPct, 1.2);
  const avgHedgeNotional = lpValUsd * 0.095;
  const hedgeWearPerDay = estDailyHedgeOrders * avgHedgeNotional * hlEffectiveRate;

  const estDailyWearUsd = estDailyRecenters * wearPerRecenter + hedgeWearPerDay;
  const estNetDailyUsd = estDailyFeeUsd + estDailyFundingUsd - estDailyWearUsd;
  const estNetAprPct = ((estNetDailyUsd * 365) / capitalUsd) * 100;

  const breakEvenHoursPerRecenter =
    estDailyFeeUsd > 0.05 ? Math.min(999, (wearPerRecenter / estDailyFeeUsd) * 24) : 999;

  const healthStatus: WidthSimulationResult['healthStatus'] =
    estNetAprPct >= 10 && estNetDailyUsd > 0
      ? 'optimal'
      : estNetDailyUsd > 0
        ? 'marginal'
        : 'bleeding';

  return {
    widthPct,
    concentrationMultiplier,
    estDailyFeeUsd: round2(estDailyFeeUsd),
    estDailyFundingUsd: round2(estDailyFundingUsd),
    estDailyWearUsd: round2(estDailyWearUsd),
    estNetDailyUsd: round2(estNetDailyUsd),
    estNetAprPct: round2(estNetAprPct),
    estMonthlyNetUsd: round2(estNetDailyUsd * 30),
    breakEvenHoursPerRecenter: round2(breakEvenHoursPerRecenter),
    estDailyRecenters,
    healthStatus,
  };
}

export function computeStrategyHealthMetrics(input: {
  status: ServerStatusResponse | null;
  liveHl: LiveHlResponse | null;
  logDiagnostics: LogDiagnosticsReport | null;
}): StrategyHealthMetrics {
  const { status, liveHl, logDiagnostics } = input;
  const bot = status?.botState;
  const cfg = status?.config;
  const pnl = bot?.pnl;
  const auto = bot?.automation;
  const hl = bot?.hyperliquid;

  const activeCapitalUsd =
    pnl?.total_portfolio_usd && pnl.total_portfolio_usd > 0
      ? pnl.total_portfolio_usd
      : cfg?.initialCapitalUsd || 0;

  const summary = logDiagnostics?.summary;
  const activeDays = logDiagnostics
    ? Math.max(1, logDiagnostics.dailySeries.filter((d) => d.hasData).length)
    : 1;

  const lpDailyFeeUsd =
    summary && summary.totalFeeIncomeUsd > 0
      ? round4(summary.totalFeeIncomeUsd / activeDays)
      : null;

  const lpFeeAprPct =
    lpDailyFeeUsd !== null && activeCapitalUsd > 0
      ? round2(((lpDailyFeeUsd * 365) / activeCapitalUsd) * 100)
      : null;

  const currentFundingAprPct =
    typeof liveHl?.annualFundingPct === 'number'
      ? round2(liveHl.annualFundingPct)
      : typeof hl?.annual_funding_pct === 'number'
        ? round2(hl.annual_funding_pct)
        : null;

  const avg24hFundingAprPct =
    typeof hl?.avg_funding_24h_pct === 'number' ? round2(hl.avg_funding_24h_pct) : null;

  const funding24hUsd = typeof hl?.funding_24h_usd === 'number' ? round4(hl.funding_24h_usd) : null;

  const refFundingApr = currentFundingAprPct ?? 0;
  const fundingCarryStatus: StrategyHealthMetrics['fundingCarryStatus'] =
    refFundingApr <= -18
      ? 'guard'
      : refFundingApr < -3
        ? 'paying'
        : refFundingApr > 3
          ? 'earning'
          : 'neutral';

  const totalPeriodWear = summary
    ? summary.totalRecenterWearUsd + summary.estimatedHedgeCostUsd
    : null;
  const dailyWearUsd =
    totalPeriodWear !== null ? round4(totalPeriodWear / activeDays) : null;
  const wearDragAprPct =
    dailyWearUsd !== null && activeCapitalUsd > 0
      ? round2(((dailyWearUsd * 365) / activeCapitalUsd) * 100)
      : null;

  const makerOrderCount =
    summary && summary.totalHedgeTrades > 0
      ? summary.makerOrderCount
      : typeof auto?.maker_orders_24h === 'number'
        ? auto.maker_orders_24h
        : 0;
  const totalHedgeOrders =
    summary && summary.totalHedgeTrades > 0
      ? summary.totalHedgeTrades
      : Math.max(makerOrderCount, bot?.trades_24h ?? 0);
  const makerSharePct =
    summary?.makerSharePct !== undefined && summary.makerSharePct !== null
      ? summary.makerSharePct
      : totalHedgeOrders > 0 && typeof auto?.maker_orders_24h === 'number'
        ? round2((auto.maker_orders_24h / totalHedgeOrders) * 100)
        : null;
  const makerSavedUsd = round4(
    Math.max(summary?.totalSavedVsTakerUsd ?? 0, auto?.maker_saved_usd_24h ?? 0),
  );

  // Compute live range pct if automation metadata absent
  const uni = bot?.uniswap;
  const derivedRangePct =
    uni && uni.eth_price > 0 && uni.price_lower > 0 && uni.price_upper > 0
      ? {
          lower: round2(((uni.eth_price - uni.price_lower) / uni.eth_price) * 100),
          upper: round2(((uni.price_upper - uni.eth_price) / uni.eth_price) * 100),
        }
      : null;

  const rangeLowerPct =
    typeof auto?.eth_range_lower_pct === 'number'
      ? auto.eth_range_lower_pct
      : derivedRangePct?.lower ?? null;
  const rangeUpperPct =
    typeof auto?.eth_range_upper_pct === 'number'
      ? auto.eth_range_upper_pct
      : derivedRangePct?.upper ?? null;

  const fundingAprOnTotalCapital =
    currentFundingAprPct !== null && activeCapitalUsd > 0 && uni
      ? round2(currentFundingAprPct * ((uni.lp_value_usd * 0.5) / activeCapitalUsd))
      : currentFundingAprPct !== null
        ? round2(currentFundingAprPct * 0.34)
        : null;

  const netStrategyAprPct =
    lpFeeAprPct !== null
      ? round2(lpFeeAprPct + (fundingAprOnTotalCapital ?? 0) - (wearDragAprPct ?? 0))
      : null;

  return {
    activeCapitalUsd: round2(activeCapitalUsd),
    lpDailyFeeUsd,
    lpFeeAprPct,
    currentFundingAprPct,
    avg24hFundingAprPct,
    funding24hUsd,
    fundingCarryStatus,
    dailyWearUsd,
    wearDragAprPct,
    feeToWearRatio: summary?.feeToWearRatio ?? null,
    makerSharePct,
    makerOrderCount,
    totalHedgeOrders,
    makerSavedUsd,
    trendBias: auto?.eth_range_trend_bias || 'NEUTRAL',
    rangeLowerPct,
    rangeUpperPct,
    oorHysteresisHold: Boolean(auto?.oor_hysteresis_hold),
    preRecenterHold: Boolean(auto?.pre_recenter_hold),
    antiWhipsawHold: Boolean(auto?.anti_whipsaw_hold),
    netStrategyAprPct,
  };
}
