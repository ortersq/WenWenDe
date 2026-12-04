export interface SimulationInput {
  totalCapital: number;
  stableRatioPct: number; // e.g., 40 for 40% USDC/USDT LP
  hedgedLpRatioPct: number; // e.g., 40 for 40% ETH/USDC LP (remaining is HL margin buffer)
  baseEthPrice: number;
  ethPriceChangePct: number;
  poolRangePct: number;
  daysSimulated: number;
  stableApyPct: number;
  hedgedLpFeeAprPct: number;
  fundingAnnualPct: number;
}

export interface SimulationResult {
  stableCapital: number;
  hedgedLpCapital: number;
  hlMarginBuffer: number;
  initialEthInLp: number;
  initialUsdcInLp: number;
  initialShortUsd: number;
  currentEthPrice: number;
  lowerPrice: number;
  upperPrice: number;
  isOutOfRange: boolean;
  outOfRangeDirection: 'none' | 'above' | 'below';
  currentEthInLp: number;
  currentUsdcInLp: number;
  lpValueUsd: number;
  hodlValueUsd: number;
  impermanentLossUsd: number;
  shortPnlUsd: number;
  estimatedStableYieldUsd: number;
  estimatedLpFeesUsd: number;
  estimatedFundingUsd: number;
  totalPortfolioVal: number;
  netProfitUsd: number;
  netReturnPct: number;
  hlMinOrderMet: boolean;
  hlAccountLeverage: number;
}

export function simulateHedgedPortfolio(input: SimulationInput): SimulationResult {
  const {
    totalCapital,
    stableRatioPct,
    hedgedLpRatioPct,
    baseEthPrice,
    ethPriceChangePct,
    poolRangePct,
    daysSimulated,
    stableApyPct,
    hedgedLpFeeAprPct,
    fundingAnnualPct,
  } = input;

  const stableCapital = totalCapital * (stableRatioPct / 100);
  const hedgedLpCapital = totalCapital * (hedgedLpRatioPct / 100);
  const hlMarginBuffer = Math.max(0, totalCapital - stableCapital - hedgedLpCapital);

  const lowerPrice = baseEthPrice * (1 - poolRangePct / 100);
  const upperPrice = baseEthPrice * (1 + poolRangePct / 100);
  const currentEthPrice = Math.max(1, baseEthPrice * (1 + ethPriceChangePct / 100));

  const sqrtP0 = Math.sqrt(baseEthPrice);
  const sqrtPa = Math.sqrt(lowerPrice);
  const sqrtPb = Math.sqrt(upperPrice);

  // Uniswap V3 unit liquidity L composition at P0
  const unitEth0 = 1 / sqrtP0 - 1 / sqrtPb;
  const unitUsdc0 = sqrtP0 - sqrtPa;
  const unitVal0 = unitEth0 * baseEthPrice + unitUsdc0;

  const liquidity = unitVal0 > 0 ? hedgedLpCapital / unitVal0 : 0;
  const initialEthInLp = liquidity * unitEth0;
  const initialUsdcInLp = liquidity * unitUsdc0;
  const initialShortUsd = initialEthInLp * baseEthPrice;

  let currentEthInLp = 0;
  let currentUsdcInLp = 0;
  let outOfRangeDirection: 'none' | 'above' | 'below' = 'none';

  if (currentEthPrice <= lowerPrice) {
    outOfRangeDirection = 'below';
    currentEthInLp = liquidity * (1 / sqrtPa - 1 / sqrtPb);
    currentUsdcInLp = 0;
  } else if (currentEthPrice >= upperPrice) {
    outOfRangeDirection = 'above';
    currentEthInLp = 0;
    currentUsdcInLp = liquidity * (sqrtPb - sqrtPa);
  } else {
    const sqrtP1 = Math.sqrt(currentEthPrice);
    currentEthInLp = liquidity * (1 / sqrtP1 - 1 / sqrtPb);
    currentUsdcInLp = liquidity * (sqrtP1 - sqrtPa);
  }

  const isOutOfRange = outOfRangeDirection !== 'none';
  const lpValueUsd = currentEthInLp * currentEthPrice + currentUsdcInLp;
  const hodlValueUsd = initialEthInLp * currentEthPrice + initialUsdcInLp;
  const impermanentLossUsd = lpValueUsd - hodlValueUsd; // <= 0
  const shortPnlUsd = initialEthInLp * (baseEthPrice - currentEthPrice);

  // Accrual yields over simulated days (LP fees pause if out of range approximation: 50% active if out of range at end)
  const yearFraction = daysSimulated / 365;
  const activeFeeFactor = isOutOfRange ? 0.5 : 1.0;
  const estimatedStableYieldUsd = stableCapital * (stableApyPct / 100) * yearFraction;
  const estimatedLpFeesUsd = hedgedLpCapital * (hedgedLpFeeAprPct / 100) * yearFraction * activeFeeFactor;
  const estimatedFundingUsd = initialShortUsd * (fundingAnnualPct / 100) * yearFraction;

  const totalPortfolioVal =
    stableCapital +
    estimatedStableYieldUsd +
    lpValueUsd +
    hlMarginBuffer +
    shortPnlUsd +
    estimatedLpFeesUsd +
    estimatedFundingUsd;

  const netProfitUsd = totalPortfolioVal - totalCapital;
  const netReturnPct = totalCapital > 0 ? (netProfitUsd / totalCapital) * 100 : 0;

  const hlMinOrderMet = initialShortUsd >= 10.5;
  const hlAccountLeverage = hlMarginBuffer > 0 ? initialShortUsd / hlMarginBuffer : 0;

  return {
    stableCapital,
    hedgedLpCapital,
    hlMarginBuffer,
    initialEthInLp,
    initialUsdcInLp,
    initialShortUsd,
    currentEthPrice,
    lowerPrice,
    upperPrice,
    isOutOfRange,
    outOfRangeDirection,
    currentEthInLp,
    currentUsdcInLp,
    lpValueUsd,
    hodlValueUsd,
    impermanentLossUsd,
    shortPnlUsd,
    estimatedStableYieldUsd,
    estimatedLpFeesUsd,
    estimatedFundingUsd,
    totalPortfolioVal,
    netProfitUsd,
    netReturnPct,
    hlMinOrderMet,
    hlAccountLeverage,
  };
}
