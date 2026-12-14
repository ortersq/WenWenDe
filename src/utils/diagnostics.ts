const UTF8_ENCODER = new TextEncoder();

export function utf8ByteLength(text: string): number {
  return UTF8_ENCODER.encode(text).length;
}

export function truncateUtf8ToBytes(text: string, maxBytes: number): string {
  if (maxBytes <= 0) return '';
  if (utf8ByteLength(text) <= maxBytes) return text;
  // Binary search by character index so we never slice in the middle of a surrogate pair unnecessarily
  let low = 0;
  let high = text.length;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    const slice = text.slice(0, mid);
    if (utf8ByteLength(slice) <= maxBytes) {
      low = mid;
    } else {
      high = mid - 1;
    }
  }
  return text.slice(0, low);
}

const SAFE_ENV_KEYS = [
  'PORT',
  'NODE_ENV',
  'DRY_RUN',
  'POLL_INTERVAL_SECONDS',
  'ETH_USDC_NFT_ID',
  'USDC_USDT_NFT_ID',
  'INITIAL_CAPITAL_USD',
  'ALLOC_STABLE_PCT',
  'ALLOC_HEDGED_LP_PCT',
  'ALLOC_HL_MARGIN_PCT',
  'HL_CROSS_LEVERAGE',
  'REBALANCE_THRESHOLD_USD',
  'MAX_SLIPPAGE',
  'MAX_PRICE_DIVERGENCE',
  'COOLDOWN_SECONDS',
  'MAX_DAILY_TRADES',
  'MARGIN_USAGE_ALERT',
  'ETH_RANGE_PCT',
  'ETH_RANGE_PROFILE',
  'STABLE_RANGE_PCT',
  'AUTO_RECENTER',
  'OUT_OF_RANGE_CONFIRM_SECONDS',
  'STABLE_OOR_CONFIRM_SECONDS',
  'RECENTER_COOLDOWN_SECONDS',
  'MAX_DAILY_RECENTERS',
  'AUTO_COMPOUND',
  'AUTO_COMPOUND_MIN_USD',
  'COMPOUND_COOLDOWN_SECONDS',
  'AUTO_SWEEP_IDLE',
  'AUTO_CAPITAL_ADAPT',
  'AUTO_BLACK_SWAN_EXIT',
  'AUTO_MARGIN_RESCUE_RATIO',
  'AUTO_MARGIN_EMERGENCY_RATIO',
  'AUTO_GAS_TOPUP',
  'GAS_MIN_USD',
  'GAS_TARGET_USD',
  'IDLE_USDC_RESERVE_USD',
  'LP_POOL_PAIR',
  'LP_CAPITAL_EFFICIENCY',
  'DOWN_OOR_CONFIRM_SECONDS',
  'BARBELL_ENABLED',
  'BARBELL_ALLOC_PCT',
  'BARBELL_COIN',
  'BARBELL_LEVERAGE',
  'BARBELL_LOOKBACK',
  'BARBELL_STOP_ATR',
  'BARBELL_TRAIL_ATR',
  'BARBELL_MAX_LOSS_PCT',
  'STRATEGY_MODE',
  'GRID_COIN',
  'GRID_SECONDARY_COIN',
  'GRID_PRIMARY_ALLOC_PCT',
  'GRID_LEVELS',
  'GRID_STEP_PCT',
  'GRID_MAX_LEVERAGE',
  'GRID_MAX_DRAWDOWN_PCT',
  'GRID_BREAKOUT_CONFIRM_SECONDS',
  'GRID_POLL_SECONDS',
  'GRID_ARB_RESERVE_USD',
  'GRID_INNER_DENSE',
  'GRID_TRAILING_LOCK',
  'GRID_AUTO_RESUME',
] as const;

const SECRET_PRESENCE_KEYS = [
  'ARBITRUM_PRIVATE_KEY',
  'HL_AGENT_PRIVATE_KEY',
  'TG_BOT_TOKEN',
  'TG_CHAT_ID',
  'DASHBOARD_PASSWORD',
] as const;

function isPlaceholderVal(val: string | undefined): boolean {
  if (!val) return true;
  const trimmed = val.trim();
  return (
    trimmed === '' ||
    trimmed.includes('您的') ||
    trimmed.includes('请填入') ||
    trimmed.toLowerCase().includes('example') ||
    /^x+$/i.test(trimmed)
  );
}

export function maskRpcUrl(rawUrl: string | undefined): string {
  const trimmed = (rawUrl || '').trim();
  if (!trimmed) return '[NOT_SET]';
  try {
    const parsed = new URL(trimmed);
    const hasKeyPath = parsed.pathname && parsed.pathname !== '/' && parsed.pathname !== '/rpc';
    return `${parsed.protocol}//${parsed.host}${hasKeyPath ? '/***' : parsed.pathname}`;
  } catch {
    return '[CUSTOM_RPC_CONFIGURED]';
  }
}

export function sanitizeEnvForDiagnostics(env: Record<string, string | undefined>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const key of SAFE_ENV_KEYS) {
    const val = env[key];
    if (typeof val === 'string' && val.trim() !== '') {
      out[key] = val.trim();
    }
  }

  const hlAddr = (env.HL_MAIN_ADDRESS || '').trim();
  out.HL_MAIN_ADDRESS = /^0x[a-fA-F0-9]{40}$/.test(hlAddr) ? hlAddr : '[AUTO_FROM_PRIVATE_KEY_OR_EMPTY]';
  out.ARBITRUM_RPC_URL = maskRpcUrl(env.ARBITRUM_RPC_URL);

  for (const secretKey of SECRET_PRESENCE_KEYS) {
    out[`HAS_${secretKey}`] = isPlaceholderVal(env[secretKey]) ? 'false' : 'true (redacted)';
  }

  return out;
}

export function redactPotentialSecrets(line: string): string {
  // Mask 64-hex private keys (with optional 0x) and bot token patterns just in case logs ever contain them
  return line
    .replace(/\b0x[a-fA-F0-9]{64}\b/g, '0x[REDACTED_HEX64]')
    .replace(/\b\d{8,12}:[A-Za-z0-9_-]{25,}\b/g, '[REDACTED_TG_TOKEN]');
}

export function reverseLogsForDisplay(logs: readonly string[]): string[] {
  return [...logs].reverse();
}

export interface LogSummaryResult {
  totalLines: number;
  firstTimestamp: string | null;
  lastTimestamp: string | null;
  marginAlertCount: number;
  warningCounts: Array<{ sample: string; count: number }>;
  errors: string[];
  keyEvents: string[];
  portfolioTrajectory: {
    sampleCount: number;
    first: string | null;
    min: string | null;
    max: string | null;
    latest: string | null;
    milestones: string[];
  };
}

const TIMESTAMP_RE = /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})/;
const PATROL_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[巡检\] 总资产=\$([\d.]+) \(净盈亏 ([+-][\d.]+) \/ ([+-][\d.]+%)\).*\| HL空单=([-\d.]+) ETH \(净值=\$([\d.]+), 保证金=([\d.]+)%\)/;
const GRID_PATROL_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[网格巡检[^\]]*\] 总资产=\$([\d.]+) \(净盈亏 ([+-]?[\d.]+) \/ ([+-]?[\d.]+%)\)/;

export function summarizeBotLogLines(rawLines: readonly string[]): LogSummaryResult {
  const lines = rawLines.map((l) => redactPotentialSecrets(l.trimEnd())).filter((l) => l.trim().length > 0);
  let firstTimestamp: string | null = null;
  let lastTimestamp: string | null = null;
  let marginAlertCount = 0;

  const warningMap = new Map<string, number>();
  const errors: string[] = [];
  const keyEvents: string[] = [];

  interface PatrolSnap {
    ts: string;
    total: number;
    line: string;
  }
  const patrolSnaps: PatrolSnap[] = [];

  for (const line of lines) {
    const tsMatch = TIMESTAMP_RE.exec(line);
    if (tsMatch) {
      if (!firstTimestamp) firstTimestamp = tsMatch[1];
      lastTimestamp = tsMatch[1];
    }

    if (
      line.includes('保证金') &&
      (line.includes('[WARNING]') || line.includes('预警') || line.includes('⚠️'))
    ) {
      marginAlertCount += 1;
      continue;
    }

    if (
      line.includes('[ERROR]') ||
      line.includes('Traceback') ||
      line.includes('❌') ||
      line.includes('🚨')
    ) {
      errors.push(line);
    } else if (line.includes('[WARNING]') || line.includes('⚠️')) {
      const normalized = line.replace(TIMESTAMP_RE, '').replace(/,\d+/, '').trim().slice(0, 96);
      warningMap.set(normalized, (warningMap.get(normalized) || 0) + 1);
    }

    if (
      line.includes('发送真实订单') ||
      line.includes('订单响应') ||
      line.includes('对冲结果') ||
      line.includes('Mint') ||
      line.includes('铸造') ||
      line.includes('复投') ||
      line.includes('自动补充') ||
      line.includes('追保') ||
      line.includes('黑天鹅') ||
      line.includes('recenter') ||
      line.includes('重开') ||
      line.includes('出圈') ||
      line.includes('INITIAL_CAPITAL') ||
      line.includes('执行模式') ||
      line.includes('DRY_RUN=') ||
      line.includes('Swap 完成') ||
      line.includes('[网格成交') ||
      line.includes('动态追踪锁盈') ||
      line.includes('异动预止损') ||
      line.includes('破网风控') ||
      line.includes('重锚网格') ||
      line.includes('组合触发峰值回撤硬止损') ||
      line.includes('网格闲置自动归集') ||
      line.includes('网格已满足冷静期')
    ) {
      keyEvents.push(line);
    }

    const pMatch = PATROL_RE.exec(line) || GRID_PATROL_RE.exec(line);
    if (pMatch) {
      const total = Number(pMatch[2]);
      if (Number.isFinite(total)) {
        patrolSnaps.push({ ts: pMatch[1], total, line });
      }
    }
  }

  const warningCounts = [...warningMap.entries()]
    .map(([sample, count]) => ({ sample, count }))
    .sort((a, b) => b.count - a.count)
    .slice(0, 15);

  let minSnap: PatrolSnap | null = null;
  let maxSnap: PatrolSnap | null = null;
  const milestones: string[] = [];
  let lastBucket = '';

  for (const snap of patrolSnaps) {
    if (!minSnap || snap.total < minSnap.total) minSnap = snap;
    if (!maxSnap || snap.total > maxSnap.total) maxSnap = snap;
    const hourBucket = snap.ts.slice(0, 13);
    const hourNum = Number(hourBucket.slice(11, 13));
    if (hourNum % 4 === 0 && hourBucket !== lastBucket) {
      lastBucket = hourBucket;
      milestones.push(snap.line);
    }
  }

  return {
    totalLines: lines.length,
    firstTimestamp,
    lastTimestamp,
    marginAlertCount,
    warningCounts,
    errors: errors.slice(-25),
    keyEvents: keyEvents.slice(-60),
    portfolioTrajectory: {
      sampleCount: patrolSnaps.length,
      first: patrolSnaps[0]?.line ?? null,
      min: minSnap?.line ?? null,
      max: maxSnap?.line ?? null,
      latest: patrolSnaps[patrolSnaps.length - 1]?.line ?? null,
      milestones: milestones.slice(-16),
    },
  };
}

export interface LogChunk {
  part: number;
  totalParts: number;
  byteLength: number;
  lineCount: number;
  content: string;
}

export function splitLogIntoSizedChunks(
  rawLines: readonly string[],
  maxChunkBytes = 38000,
  reverseNewestFirst = true,
): LogChunk[] {
  const safeMax = Math.max(2048, maxChunkBytes);
  const cleaned = rawLines
    .map((l) => redactPotentialSecrets(l.trimEnd()))
    .filter((l) => l.trim().length > 0);

  if (cleaned.length === 0) {
    return [];
  }

  const ordered = reverseNewestFirst ? [...cleaned].reverse() : cleaned;
  const rawChunks: Array<{ content: string; lineCount: number; byteLength: number }> = [];

  let currentLines: string[] = [];
  let currentBytes = 0;

  for (const rawLine of ordered) {
    const line =
      utf8ByteLength(rawLine) > safeMax - 64
        ? `${truncateUtf8ToBytes(rawLine, safeMax - 80)}...[TRUNCATED_LINE]`
        : rawLine;
    const lineBytes = utf8ByteLength(line) + (currentLines.length > 0 ? 1 : 0);

    if (currentLines.length > 0 && currentBytes + lineBytes > safeMax) {
      const content = currentLines.join('\n');
      rawChunks.push({
        content,
        lineCount: currentLines.length,
        byteLength: utf8ByteLength(content),
      });
      currentLines = [line];
      currentBytes = utf8ByteLength(line);
    } else {
      currentLines.push(line);
      currentBytes += lineBytes;
    }
  }

  if (currentLines.length > 0) {
    const content = currentLines.join('\n');
    rawChunks.push({
      content,
      lineCount: currentLines.length,
      byteLength: utf8ByteLength(content),
    });
  }

  const totalParts = rawChunks.length;
  return rawChunks.map((chunk, idx) => ({
    part: idx + 1,
    totalParts,
    byteLength: chunk.byteLength,
    lineCount: chunk.lineCount,
    content: chunk.content,
  }));
}

export interface DiagnosticBundleInput {
  generatedAt: string;
  sanitizedEnv: Record<string, string>;
  botState: Record<string, unknown> | null;
  botStateUpdatedAt: string | null;
  liveHlSnapshot?: Record<string, unknown> | null;
  rawLogLines: readonly string[];
  totalLogBytes: number;
  maxTotalBytes?: number;
}

export function buildDiagnosticBundleText(input: DiagnosticBundleInput): string {
  const maxBytes = Math.max(8192, input.maxTotalBytes ?? 42000);
  const summary = summarizeBotLogLines(input.rawLogLines);
  const chunks = splitLogIntoSizedChunks(input.rawLogLines, 38000, true);

  const headerLines = [
    '============================================================',
    'WenWenDe AI 诊断数据包 (已自动脱敏 · 大小严格受控可直接发给 AI 分析)',
    `生成时间: ${input.generatedAt}`,
    `原始 bot.log 总大小: ${(input.totalLogBytes / 1024).toFixed(1)} KB | 总行数: ${summary.totalLines} | 历史分片数(每片<=38KB): ${Math.max(1, chunks.length)}`,
    `日志时间跨度: ${summary.firstTimestamp || 'N/A'} ~ ${summary.lastTimestamp || 'N/A'}`,
    '============================================================',
    '',
    '### [1/4] 脱敏运行配置 (.env)',
    JSON.stringify(input.sanitizedEnv, null, 2),
    '',
    '### [2/4] 实时状态快照 (bot_state.json)',
    `文件更新时间: ${input.botStateUpdatedAt || '未生成'}`,
    input.botState ? JSON.stringify(input.botState, null, 2) : 'null',
  ];

  if (input.liveHlSnapshot) {
    headerLines.push('', '### [2B] Hyperliquid 实时接口核验', JSON.stringify(input.liveHlSnapshot, null, 2));
  }

  const summaryBlock = [
    '',
    '### [3/4] 全量 bot.log 关键事件自动提炼 (扫描全部历史行)',
    `- 保证金预警次数 (MARGIN_USAGE_ALERT): ${summary.marginAlertCount}`,
    `- 其余警告汇总: ${summary.warningCounts.length > 0 ? summary.warningCounts.map((w) => `[${w.count}x] ${w.sample}`).join(' | ') : '无'}`,
    `- 净值关键节点 (样本=${summary.portfolioTrajectory.sampleCount}):`,
    `  * 首条: ${summary.portfolioTrajectory.first || 'N/A'}`,
    `  * 最低: ${summary.portfolioTrajectory.min || 'N/A'}`,
    `  * 最高: ${summary.portfolioTrajectory.max || 'N/A'}`,
    `  * 最新: ${summary.portfolioTrajectory.latest || 'N/A'}`,
    ...(summary.errors.length > 0
      ? ['- 最近报错/异常 (最多25条):', ...summary.errors.map((e) => `  ${e}`)]
      : ['- 报错/异常: 无']),
    ...(summary.keyEvents.length > 0
      ? ['- 关键实盘操作事件 (最多60条，按时间正序):', ...summary.keyEvents.map((e) => `  ${e}`)]
      : ['- 关键实盘操作事件: 暂无']),
  ].join('\n');

  const logSectionHeader = '\n\n### [4/4] 最新原始 bot.log 流水 (倒序：最新在最前)\n';

  let prefix = `${headerLines.join('\n')}\n${summaryBlock}`;
  // Ensure prefix itself leaves room for latest raw log lines; trim keyEvents/milestones if needed
  if (utf8ByteLength(prefix) > maxBytes - 4096) {
    const compactSummary = [
      '',
      '### [3/4] 全量 bot.log 摘要 (精简模式以给最新日志留空间)',
      `- 保证金预警次数: ${summary.marginAlertCount} | 错误条数: ${summary.errors.length} | 关键事件: ${summary.keyEvents.length}`,
      `  * 首条: ${summary.portfolioTrajectory.first || 'N/A'}`,
      `  * 最低: ${summary.portfolioTrajectory.min || 'N/A'}`,
      `  * 最高: ${summary.portfolioTrajectory.max || 'N/A'}`,
      `  * 最新: ${summary.portfolioTrajectory.latest || 'N/A'}`,
      ...summary.errors.slice(-10).map((e) => `  ERR: ${e}`),
      ...summary.keyEvents.slice(-25).map((e) => `  EVT: ${e}`),
    ].join('\n');
    prefix = `${headerLines.join('\n')}\n${compactSummary}`;
  }

  if (utf8ByteLength(prefix) >= maxBytes - 512) {
    return truncateUtf8ToBytes(prefix, maxBytes);
  }

  const remainingForLogs = maxBytes - utf8ByteLength(prefix) - utf8ByteLength(logSectionHeader) - 96;
  const reversedLines = [...input.rawLogLines]
    .map((l) => redactPotentialSecrets(l.trimEnd()))
    .filter((l) => l.trim().length > 0)
    .reverse();

  const selectedLogLines: string[] = [];
  let usedBytes = 0;

  for (const line of reversedLines) {
    const cost = utf8ByteLength(line) + 1;
    if (usedBytes + cost > remainingForLogs) {
      break;
    }
    selectedLogLines.push(line);
    usedBytes += cost;
  }

  const footer =
    selectedLogLines.length < reversedLines.length
      ? `\n... [已自动截取最新 ${selectedLogLines.length}/${reversedLines.length} 行，保证单文件 <= ${(maxBytes / 1024).toFixed(1)} KB；如需更早原始流水可在前台按分片下载]`
      : '';

  const result = `${prefix}${logSectionHeader}${selectedLogLines.join('\n')}${footer}`;
  return utf8ByteLength(result) <= maxBytes ? result : truncateUtf8ToBytes(result, maxBytes);
}
