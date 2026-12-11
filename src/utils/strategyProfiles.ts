import type { BarbellCoin, LpEfficiencyMode, LpPoolPair } from '../types/terminal';

export interface StrategyProfileSelection {
  poolPair: LpPoolPair;
  efficiencyMode: LpEfficiencyMode;
  downOorConfirmSeconds: number;
  barbellEnabled: boolean;
  barbellAllocPct: number;
  barbellCoin: BarbellCoin;
  barbellLeverage: number;
}

export interface ComputedStrategyAllocation {
  cashCowPct: number;
  barbellPct: number;
  cashCowInnerAlloc: {
    stable: number;
    hedgedLp: number;
    hlMargin: number;
  };
  effectiveTotalAlloc: {
    stable: number;
    hedgedLp: number;
    cashCowHlMargin: number;
    barbellMargin: number;
    totalHlMargin: number;
  };
  summaryText: string;
}

const VALID_POOLS: readonly LpPoolPair[] = ['ETH_USDC', 'WBTC_USDC', 'WBTC_ETH'];
const VALID_BARBELL_COINS: readonly BarbellCoin[] = ['SOL', 'BTC', 'ETH', 'PAXG', 'HYPE'];

export function normalizeLpPoolPair(raw: string | undefined): LpPoolPair {
  const clean = (raw || '').trim().toUpperCase().replace(/\//g, '_');
  if (clean === 'WBTC_USDC') return 'WBTC_USDC';
  if (clean === 'WBTC_ETH' || clean === 'WBTC_WETH') return 'WBTC_ETH';
  return 'ETH_USDC';
}

export function normalizeLpEfficiency(raw: string | undefined): LpEfficiencyMode {
  return (raw || '').trim().toLowerCase() === 'high' ? 'high' : 'standard';
}

export function normalizeBarbellCoin(raw: string | undefined): BarbellCoin {
  const clean = (raw || '').trim().toUpperCase();
  if ((VALID_BARBELL_COINS as readonly string[]).includes(clean)) {
    return clean as BarbellCoin;
  }
  if (clean === 'XAU' || clean === 'GOLD') return 'PAXG';
  if (clean === 'WBTC') return 'BTC';
  if (clean === 'WETH') return 'ETH';
  return 'SOL';
}

export function isValidLpPoolPair(raw: string | undefined): raw is LpPoolPair {
  return (VALID_POOLS as readonly string[]).includes((raw || '').trim().toUpperCase());
}

export function isValidBarbellCoin(raw: string | undefined): raw is BarbellCoin {
  return (VALID_BARBELL_COINS as readonly string[]).includes((raw || '').trim().toUpperCase());
}

export function computePresetAllocForProfile(
  poolPair: LpPoolPair,
  efficiencyMode: LpEfficiencyMode,
): { stable: number; hedgedLp: number; hlMargin: number } {
  if (efficiencyMode === 'high') {
    return poolPair === 'WBTC_ETH'
      ? { stable: 0, hedgedLp: 72, hlMargin: 28 }
      : { stable: 0, hedgedLp: 78, hlMargin: 22 };
  }
  return { stable: 0, hedgedLp: 68, hlMargin: 32 };
}

export function computeCombinedStrategyAllocation(
  selection: Pick<StrategyProfileSelection, 'poolPair' | 'efficiencyMode' | 'barbellEnabled' | 'barbellAllocPct'>,
): ComputedStrategyAllocation {
  const cashCowInnerAlloc = computePresetAllocForProfile(selection.poolPair, selection.efficiencyMode);

  if (!selection.barbellEnabled || selection.barbellAllocPct <= 0) {
    return {
      cashCowPct: 100,
      barbellPct: 0,
      cashCowInnerAlloc,
      effectiveTotalAlloc: {
        stable: cashCowInnerAlloc.stable,
        hedgedLp: cashCowInnerAlloc.hedgedLp,
        cashCowHlMargin: cashCowInnerAlloc.hlMargin,
        barbellMargin: 0,
        totalHlMargin: cashCowInnerAlloc.hlMargin,
      },
      summaryText: `${cashCowInnerAlloc.stable}/${cashCowInnerAlloc.hedgedLp}/${cashCowInnerAlloc.hlMargin} (100% 现金牛 LP 对冲)`,
    };
  }

  const barbellPct = Math.round(Math.max(5, Math.min(35, selection.barbellAllocPct)) * 10) / 10;
  const cashCowPct = Math.round((100 - barbellPct) * 10) / 10;
  const ratio = cashCowPct / 100;

  const effStable = Math.round(cashCowInnerAlloc.stable * ratio * 10) / 10;
  const effLp = Math.round(cashCowInnerAlloc.hedgedLp * ratio * 10) / 10;
  const effCowHl = Math.round(cashCowInnerAlloc.hlMargin * ratio * 10) / 10;
  const totalHl = Math.round((effCowHl + barbellPct) * 10) / 10;

  return {
    cashCowPct,
    barbellPct,
    cashCowInnerAlloc,
    effectiveTotalAlloc: {
      stable: effStable,
      hedgedLp: effLp,
      cashCowHlMargin: effCowHl,
      barbellMargin: barbellPct,
      totalHlMargin: totalHl,
    },
    summaryText: `现金牛 ${cashCowPct}% (LP ${effLp}% + 对冲 ${effCowHl}%) + 杠铃突破 ${barbellPct}%`,
  };
}
