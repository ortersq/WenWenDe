import test from 'node:test';
import assert from 'node:assert/strict';
import {
  buildDiagnosticBundleText,
  maskRpcUrl,
  redactPotentialSecrets,
  reverseLogsForDisplay,
  sanitizeEnvForDiagnostics,
  splitLogIntoSizedChunks,
  summarizeBotLogLines,
  utf8ByteLength,
} from './diagnostics';

test('reverseLogsForDisplay puts newest logs first without mutating input', () => {
  const input = ['line-1 (oldest)', 'line-2', 'line-3 (newest)'];
  const reversed = reverseLogsForDisplay(input);
  assert.deepEqual(reversed, ['line-3 (newest)', 'line-2', 'line-1 (oldest)']);
  assert.deepEqual(input, ['line-1 (oldest)', 'line-2', 'line-3 (newest)']);
});

test('sanitizeEnvForDiagnostics masks RPC keys and redacts private keys/tokens/passwords', () => {
  const sanitized = sanitizeEnvForDiagnostics({
    PORT: '3005',
    DRY_RUN: 'false',
    ALLOC_STABLE_PCT: '10',
    ALLOC_HEDGED_LP_PCT: '65',
    ALLOC_HL_MARGIN_PCT: '25',
    LP_POOL_PAIR: 'WBTC_ETH',
    LP_CAPITAL_EFFICIENCY: 'high',
    DOWN_OOR_CONFIRM_SECONDS: '7200',
    BARBELL_ENABLED: 'true',
    BARBELL_ALLOC_PCT: '20',
    BARBELL_COIN: 'SOL',
    BARBELL_LEVERAGE: '5',
    ARBITRUM_RPC_URL: 'https://arb-mainnet.g.alchemy.com/v2/super-secret-api-key',
    ARBITRUM_PRIVATE_KEY: '0x' + 'a'.repeat(64),
    HL_AGENT_PRIVATE_KEY: '',
    TG_BOT_TOKEN: '123456789:ABCdefGHIjklMNOpqrSTUvwxYZ12345',
    DASHBOARD_PASSWORD: 'MySecretPassword!',
    HL_MAIN_ADDRESS: '0x5e916C9B12694dA2098cD4F1dd7A97318Dd07cF3',
  });

  assert.equal(sanitized.ALLOC_HEDGED_LP_PCT, '65');
  assert.equal(sanitized.LP_POOL_PAIR, 'WBTC_ETH');
  assert.equal(sanitized.LP_CAPITAL_EFFICIENCY, 'high');
  assert.equal(sanitized.DOWN_OOR_CONFIRM_SECONDS, '7200');
  assert.equal(sanitized.BARBELL_ENABLED, 'true');
  assert.equal(sanitized.BARBELL_COIN, 'SOL');
  assert.equal(sanitized.BARBELL_LEVERAGE, '5');
  assert.equal(sanitized.ARBITRUM_RPC_URL, 'https://arb-mainnet.g.alchemy.com/***');
  assert.equal(sanitized.HAS_ARBITRUM_PRIVATE_KEY, 'true (redacted)');
  assert.equal(sanitized.HAS_HL_AGENT_PRIVATE_KEY, 'false');
  assert.equal(sanitized.HAS_TG_BOT_TOKEN, 'true (redacted)');
  assert.equal(sanitized.HAS_DASHBOARD_PASSWORD, 'true (redacted)');
  assert.equal(sanitized.HL_MAIN_ADDRESS, '0x5e916C9B12694dA2098cD4F1dd7A97318Dd07cF3');
  assert.equal(JSON.stringify(sanitized).includes('super-secret-api-key'), false);
  assert.equal(JSON.stringify(sanitized).includes('MySecretPassword'), false);
  assert.equal(JSON.stringify(sanitized).includes('a'.repeat(32)), false);
});

test('maskRpcUrl keeps public arb1 host readable while masking key paths', () => {
  assert.equal(maskRpcUrl('https://arb1.arbitrum.io/rpc'), 'https://arb1.arbitrum.io/rpc');
  assert.equal(maskRpcUrl('https://arb-mainnet.g.alchemy.com/v2/xyz123'), 'https://arb-mainnet.g.alchemy.com/***');
});

test('redactPotentialSecrets scrubs accidental 64-hex private keys and tg tokens', () => {
  const dirty = `key=0x${'f'.repeat(64)} token=987654321:ABCDEFGHIJKLMNOPQRSTUVWXYZ12345`;
  const clean = redactPotentialSecrets(dirty);
  assert.equal(clean.includes('f'.repeat(16)), false);
  assert.equal(clean.includes('ABCDEFGHIJKLMNOPQRSTUVWXYZ'), false);
});

test('splitLogIntoSizedChunks keeps every chunk within max byte limit and newest first', () => {
  const lines = Array.from({ length: 180 }, (_, idx) =>
    `2026-12-07 12:${String(idx % 60).padStart(2, '0')}:00,123 [INFO] [巡检] line-${idx + 1} padding=${'x'.repeat(80)}`,
  );
  const chunks = splitLogIntoSizedChunks(lines, 5000, true);
  assert.ok(chunks.length >= 3);
  assert.equal(chunks[0].part, 1);
  assert.equal(chunks[0].totalParts, chunks.length);
  assert.ok(chunks[0].content.startsWith('2026-12-07'));
  assert.ok(chunks[0].content.includes('line-180'));
  for (const chunk of chunks) {
    assert.ok(chunk.byteLength <= 5000, `chunk ${chunk.part} exceeded limit: ${chunk.byteLength}`);
    assert.equal(utf8ByteLength(chunk.content), chunk.byteLength);
  }
});

test('summarizeBotLogLines extracts errors, orders, margin alerts and min/max portfolio trajectory', () => {
  const sample = [
    '2026-12-06 00:00:00,100 [INFO] [巡检] 总资产=$281.28 (净盈亏 -0.14 / -0.05%) | LP=0.05 ETH | HL空单=-0.05 ETH (净值=$55.00, 保证金=66.1%)',
    '2026-12-06 00:01:00,100 [WARNING] ⚠️ 保证金占用率预警 66.1%',
    '2026-12-06 00:02:00,100 [WARNING] ⚠️ 保证金占用率预警 67.2%',
    '2026-12-06 01:24:28,100 [INFO] ⚡ 发送真实订单: 买入平空 (Reduce) 0.0121 ETH (~$16.32), 限价=$1355.6',
    '2026-12-06 04:00:00,100 [INFO] [巡检] 总资产=$282.64 (净盈亏 +1.22 / +0.43%) | LP=0.04 ETH | HL空单=-0.04 ETH (净值=$56.00, 保证金=52.0%)',
    '2026-12-07 14:24:18,100 [INFO] 🌾 [自动利滚利复投] 正在领取 LP #5795648 手续费 (~$3.22)',
    '2026-12-07 15:00:00,100 [ERROR] 临时超时测试',
  ];
  const res = summarizeBotLogLines(sample);
  assert.equal(res.marginAlertCount, 2);
  assert.equal(res.errors.length, 1);
  assert.equal(res.keyEvents.length, 2);
  assert.ok(res.portfolioTrajectory.min?.includes('$281.28'));
  assert.ok(res.portfolioTrajectory.max?.includes('$282.64'));
});

test('buildDiagnosticBundleText stays strictly under maxTotalBytes and includes all sections', () => {
  const hugeLines = Array.from({ length: 1200 }, (_, idx) =>
    `2026-12-07 12:00:00,000 [INFO] [巡检] 总资产=$282.${String(idx % 99).padStart(2, '0')} (净盈亏 +0.67 / +0.24%) | LP=0.002 ETH + 112 USDC | HL空单=-0.0084 ETH (净值=$50.29, 保证金=12.4%) row=${idx + 1}`,
  );
  const bundle = buildDiagnosticBundleText({
    generatedAt: '2026-12-07T08:00:00Z',
    sanitizedEnv: { DRY_RUN: 'false', ALLOC_HEDGED_LP_PCT: '65' },
    botState: { pnl: { total_portfolio_usd: 282.09 } },
    botStateUpdatedAt: '2026-12-07T07:59:55Z',
    rawLogLines: hugeLines,
    totalLogBytes: hugeLines.join('\n').length,
    maxTotalBytes: 42000,
  });

  assert.ok(utf8ByteLength(bundle) <= 42000);
  assert.ok(bundle.includes('### [1/4] 脱敏运行配置'));
  assert.ok(bundle.includes('### [2/4] 实时状态快照'));
  assert.ok(bundle.includes('### [3/4] 全量 bot.log 关键事件自动提炼'));
  assert.ok(bundle.includes('### [4/4] 最新原始 bot.log 流水'));
  assert.ok(bundle.includes('row=1200'));
});

test('sanitizeEnvForDiagnostics preserves grid strategy keys and summarizes hl_grid logs', () => {
  const sanitized = sanitizeEnvForDiagnostics({
    STRATEGY_MODE: 'hl_grid',
    GRID_COIN: 'ETH',
    GRID_SECONDARY_COIN: 'PAXG',
    GRID_PRIMARY_ALLOC_PCT: '65',
    GRID_LEVELS: '5',
    GRID_MAX_DRAWDOWN_PCT: '3.5',
    GRID_ARB_RESERVE_USD: 'lean',
    GRID_INNER_DENSE: 'true',
    GRID_TRAILING_LOCK: 'true',
    GRID_AUTO_RESUME: 'true',
  });
  assert.equal(sanitized.STRATEGY_MODE, 'hl_grid');
  assert.equal(sanitized.GRID_SECONDARY_COIN, 'PAXG');
  assert.equal(sanitized.GRID_ARB_RESERVE_USD, 'lean');
  assert.equal(sanitized.GRID_MAX_DRAWDOWN_PCT, '3.5');

  const summary = summarizeBotLogLines([
    '2026-12-13 10:00:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1550.98 (净盈亏 +2.14 / +0.14%) | ETH=$1485.00',
    '2026-12-13 10:01:00,000 [INFO] 🔔 [网格成交 · ETH] SELL 0.1200 @ $1492.50 | 已实现=+1.2500 | 持仓=+0.0000',
    '2026-12-13 10:05:00,000 [INFO] [网格巡检 · ETH+PAXG] 总资产=$1552.23 (净盈亏 +3.39 / +0.22%) | ETH=$1491.00',
  ]);
  assert.equal(summary.portfolioTrajectory.sampleCount, 2);
  assert.ok(summary.portfolioTrajectory.min?.includes('$1550.98'));
  assert.ok(summary.portfolioTrajectory.max?.includes('$1552.23'));
  assert.equal(summary.keyEvents.length, 1);
  assert.ok(summary.keyEvents[0].includes('[网格成交'));
});
