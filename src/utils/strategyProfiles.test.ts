import test from 'node:test';
import assert from 'node:assert/strict';
import {
  computeCombinedStrategyAllocation,
  computePresetAllocForProfile,
  isValidBarbellCoin,
  isValidLpPoolPair,
  normalizeBarbellCoin,
  normalizeLpEfficiency,
  normalizeLpPoolPair,
} from './strategyProfiles';

test('normalizers and validators handle LP pools, efficiency modes, and barbell coins', () => {
  assert.equal(normalizeLpPoolPair('wbtc_eth'), 'WBTC_ETH');
  assert.equal(normalizeLpPoolPair('WBTC/USDC'), 'WBTC_USDC');
  assert.equal(normalizeLpPoolPair('unknown'), 'ETH_USDC');
  assert.equal(normalizeLpEfficiency('HIGH'), 'high');
  assert.equal(normalizeLpEfficiency('std'), 'standard');
  assert.equal(normalizeBarbellCoin('gold'), 'PAXG');
  assert.equal(normalizeBarbellCoin('hype'), 'HYPE');
  assert.equal(normalizeBarbellCoin('bad'), 'SOL');
  assert.equal(isValidLpPoolPair('WBTC_ETH'), true);
  assert.equal(isValidLpPoolPair('DOGE_USDC'), false);
  assert.equal(isValidBarbellCoin('PAXG'), true);
  assert.equal(isValidBarbellCoin('DOGE'), false);
});

test('computePresetAllocForProfile picks expected 0/78/22, 0/72/28, and 0/68/32 cash-cow splits', () => {
  assert.deepEqual(computePresetAllocForProfile('ETH_USDC', 'high'), {
    stable: 0,
    hedgedLp: 78,
    hlMargin: 22,
  });
  assert.deepEqual(computePresetAllocForProfile('WBTC_USDC', 'high'), {
    stable: 0,
    hedgedLp: 78,
    hlMargin: 22,
  });
  assert.deepEqual(computePresetAllocForProfile('WBTC_ETH', 'high'), {
    stable: 0,
    hedgedLp: 72,
    hlMargin: 28,
  });
  assert.deepEqual(computePresetAllocForProfile('ETH_USDC', 'standard'), {
    stable: 0,
    hedgedLp: 68,
    hlMargin: 32,
  });
});

test('computeCombinedStrategyAllocation splits 80% cash cow + 20% high-yield barbell cleanly', () => {
  const onlyCashCow = computeCombinedStrategyAllocation({
    poolPair: 'ETH_USDC',
    efficiencyMode: 'high',
    barbellEnabled: false,
    barbellAllocPct: 20,
  });
  assert.equal(onlyCashCow.cashCowPct, 100);
  assert.equal(onlyCashCow.barbellPct, 0);
  assert.equal(onlyCashCow.effectiveTotalAlloc.hedgedLp, 78);
  assert.equal(onlyCashCow.effectiveTotalAlloc.totalHlMargin, 22);

  const barbell8020 = computeCombinedStrategyAllocation({
    poolPair: 'WBTC_USDC',
    efficiencyMode: 'high',
    barbellEnabled: true,
    barbellAllocPct: 20,
  });
  assert.equal(barbell8020.cashCowPct, 80);
  assert.equal(barbell8020.barbellPct, 20);
  assert.equal(barbell8020.effectiveTotalAlloc.hedgedLp, 62.4);
  assert.equal(barbell8020.effectiveTotalAlloc.cashCowHlMargin, 17.6);
  assert.equal(barbell8020.effectiveTotalAlloc.barbellMargin, 20);
  assert.equal(barbell8020.effectiveTotalAlloc.totalHlMargin, 37.6);
});
