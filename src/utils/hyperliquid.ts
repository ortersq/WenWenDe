export interface HlUserStatePayload {
  marginSummary?: {
    accountValue?: string | number;
    totalMarginUsed?: string | number;
  };
  withdrawable?: string | number;
}

export interface HlSpotStatePayload {
  balances?: Array<{
    coin?: string;
    total?: string | number;
    hold?: string | number;
  }>;
  tokenToAvailableAfterMaintenance?: unknown;
}

export interface HlCombinedEquityResult {
  isUnified: boolean;
  abstraction: string;
  perpVal: number;
  spotUsdc: number;
  spotHold: number;
  accountValue: number;
  marginUsed: number;
  marginRatioPct: number;
  withdrawable: number;
}

function toNonNegativeNumber(val: string | number | undefined | null): number {
  const num = Number(val ?? 0);
  if (!Number.isFinite(num) || num <= 0) return 0;
  return num;
}

function round6(val: number): number {
  return Math.round(val * 1e6) / 1e6;
}

export function computeHlCombinedEquity(
  userState: HlUserStatePayload | null | undefined,
  spotState?: HlSpotStatePayload | null,
  abstraction?: string | null,
): HlCombinedEquityResult {
  const us = userState ?? {};
  const ss = spotState ?? {};
  const marginSummary = us.marginSummary ?? {};

  const perpVal = toNonNegativeNumber(marginSummary.accountValue);
  const marginUsed = toNonNegativeNumber(marginSummary.totalMarginUsed);
  const perpWithdrawable = toNonNegativeNumber(us.withdrawable);

  let spotUsdc = 0;
  let spotHold = 0;
  for (const b of ss.balances ?? []) {
    if (b?.coin === 'USDC') {
      spotUsdc += toNonNegativeNumber(b.total);
      spotHold += toNonNegativeNumber(b.hold);
    }
  }

  const absMode = (abstraction ?? '').trim();
  let isUnified = false;
  if (absMode === 'unifiedAccount' || absMode === 'portfolioMargin') {
    isUnified = true;
  } else if (absMode === 'disabled' || absMode === 'default' || absMode === 'dexAbstraction') {
    isUnified = false;
  } else {
    const hasUnifiedField = Object.prototype.hasOwnProperty.call(ss, 'tokenToAvailableAfterMaintenance');
    const inferredUnifiedHold =
      perpWithdrawable <= 0 &&
      perpVal > 0 &&
      spotHold > 0 &&
      spotUsdc >= perpVal;
    isUnified = hasUnifiedField || inferredUnifiedHold;
  }

  let accountValue = 0;
  let marginRatioPct = 0;
  let withdrawable = 0;

  if (isUnified) {
    // Under Hyperliquid Unified Account, spotClearinghouseState USDC total already includes Perp margin + unrealized PnL.
    accountValue = Math.max(spotUsdc, perpVal);
    marginRatioPct = accountValue > 0 ? (marginUsed / accountValue) * 100 : 0;
    const lockedMargin = Math.max(spotHold, marginUsed);
    withdrawable = Math.max(perpWithdrawable, Math.max(0, spotUsdc - lockedMargin));
  } else {
    accountValue = perpVal + spotUsdc;
    const marginBase = perpVal > 0 ? perpVal : accountValue;
    marginRatioPct = marginBase > 0 ? (marginUsed / marginBase) * 100 : 0;
    withdrawable = perpWithdrawable + Math.max(0, spotUsdc - spotHold);
  }

  return {
    isUnified,
    abstraction: absMode || (isUnified ? 'unifiedAccount' : 'default'),
    perpVal: round6(perpVal),
    spotUsdc: round6(spotUsdc),
    spotHold: round6(spotHold),
    accountValue: round6(accountValue),
    marginUsed: round6(marginUsed),
    marginRatioPct,
    withdrawable: round6(withdrawable),
  };
}
