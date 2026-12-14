import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  collectLiveHlAssetRows,
  computeGridCapitalPreview,
  formatDdThrottleTag,
  formatGridRegimeTag,
  resolveActionMeta,
  resolveGridPairDisplayLabel,
} from './gridDisplay';

describe('gridDisplay helpers', () => {
  it('computes lean vs auto capital preview with clamped Arbitrum reserve', () => {
    const lean = computeGridCapitalPreview({
      totalPortfolioUsd: 1600,
      reserveCfg: 'lean',
      primaryAllocPct: 65,
      secondaryCoin: 'PAXG',
    });
    assert.equal(lean.estReserveUsd, 88);
    assert.equal(lean.estHlUsd, 1512);
    assert.equal(lean.hasSecondary, true);
    assert.ok(Math.abs(lean.primaryUsd - 1512 * 0.65) < 1e-6);
    assert.ok(Math.abs(lean.secondaryUsd - 1512 * 0.35) < 1e-6);
    assert.ok(lean.hlUtilizationPct > 94);

    const leanHighCap = computeGridCapitalPreview({
      totalPortfolioUsd: 5000,
      reserveCfg: 'lean',
      primaryAllocPct: 75,
      secondaryCoin: 'NONE',
    });
    assert.equal(leanHighCap.estReserveUsd, 110);
    assert.equal(leanHighCap.hasSecondary, false);
    assert.equal(leanHighCap.primaryUsd, 4890);
    assert.equal(leanHighCap.secondaryUsd, 0);

    const autoMode = computeGridCapitalPreview({
      totalPortfolioUsd: 1000,
      reserveCfg: 'auto',
      primaryAllocPct: 65,
      secondaryCoin: 'PAXG',
    });
    assert.equal(autoMode.estReserveUsd, 320);
    assert.equal(autoMode.estHlUsd, 680);
  });

  it('formats regime styles and ER ratios cleanly', () => {
    assert.equal(formatGridRegimeTag('CHOP', 0.214), '震荡加密 (ER 0.21)');
    assert.equal(formatGridRegimeTag('TREND', 0.72), '趋势宽防 (ER 0.72)');
    assert.equal(formatGridRegimeTag('BALANCED', 0.45), '均衡 (ER 0.45)');
    assert.equal(formatGridRegimeTag('CHOP'), '震荡加密');
    assert.equal(formatGridRegimeTag(undefined, undefined), '');
  });

  it('formats drawdown throttle zones consistently', () => {
    assert.equal(formatDdThrottleTag('FULL', 1.0, true), '正常 1.00x · 2h自恢复');
    assert.equal(formatDdThrottleTag('SOFT_THROTTLE', 0.7, true), '软降档 0.70x');
    assert.equal(formatDdThrottleTag('DEFENSIVE', 0.45, true), '防御减仓 0.45x');
    assert.equal(formatDdThrottleTag('HARD_STOP', 0, false), '触发硬止损熔断');
  });

  it('resolves grid pair labels and avoids LP-only copy in hl_grid action cards', () => {
    assert.equal(
      resolveGridPairDisplayLabel('ETH', {
        coin: 'ETH',
        dual_active: true,
        secondary_coin: 'PAXG',
        anchor_px: 2300,
        band_lower: 2200,
        band_upper: 2400,
        base_step_pct: 0.65,
        buy_step_pct: 0.6,
        sell_step_pct: 0.7,
        trend_bias: 'NEUTRAL',
        annual_vol_pct: 55,
        atr_4h_pct: 1.4,
        max_leverage: 1.5,
        max_drawdown_pct: 3.5,
        peak_equity_usd: 1550,
        drawdown_pct: 0.4,
        open_buy_orders: 5,
        open_sell_orders: 5,
        fills_24h: 12,
        realized_pnl_24h_usd: 18,
        maker_fees_24h_usd: 0.12,
      }),
      'ETH+PAXG',
    );

    const gridEmergency = resolveActionMeta('emergency', {
      isGridMode: true,
      gridPairLabel: 'ETH+PAXG',
      reserveCfg: 'lean',
      estimatedReserveUsd: 88,
    });
    assert.ok(gridEmergency.subtitle.includes('ETH+PAXG'));
    assert.ok(!gridEmergency.subtitle.includes('Uniswap'));

    const gridRestart = resolveActionMeta('restart', {
      isGridMode: true,
      gridPairLabel: 'ETH+PAXG',
      reserveCfg: 'lean',
      estimatedReserveUsd: 88,
    });
    assert.ok(gridRestart.subtitle.includes('峰值'));
    assert.ok(!gridRestart.subtitle.includes('NFT'));

    const lpEmergency = resolveActionMeta('emergency', {
      isGridMode: false,
      gridPairLabel: 'ETH',
      reserveCfg: 'auto',
      estimatedReserveUsd: 100,
    });
    assert.ok(lpEmergency.subtitle.includes('Uniswap V3 LP'));
  });

  it('collects ETH, BTC, and PAXG positions from LiveHlResponse in grid mode', () => {
    const rows = collectLiveHlAssetRows(
      {
        configured: true,
        address: '0x1234',
        secondaryCoin: 'PAXG',
        positions: {
          ETH: { szi: 0.25, entryPx: 2310, unrealizedPnl: 4.5, liquidationPx: null },
          PAXG: { szi: -0.1, entryPx: 2680, unrealizedPnl: 1.2, liquidationPx: null },
          BTC: null,
        },
      },
      {
        isGridMode: true,
        primaryGridCoin: 'ETH',
        secondaryGridCoin: 'PAXG',
      },
    );

    assert.deepEqual(
      rows.map((r) => r.coin),
      ['ETH', 'PAXG', 'BTC'],
    );
    assert.equal(rows[1].leg?.entryPx, 2680);
  });
});
