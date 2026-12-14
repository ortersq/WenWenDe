import express from 'express';
import fs from 'fs';
import path from 'path';
import crypto from 'crypto';
import dotenv from 'dotenv';
import { spawn } from 'child_process';
import { fileURLToPath } from 'url';
import {
  getRangeFetchSpec,
  parseBinance24hSnapshots,
  parseBinanceKlines,
  parseOkxCandles,
  parseOkxFundingAnnualPct,
  parseOkxSwapSnapshots,
} from './src/utils/marketData';
import {
  buildDiagnosticBundleText,
  redactPotentialSecrets,
  sanitizeEnvForDiagnostics,
  splitLogIntoSizedChunks,
} from './src/utils/diagnostics';
import { buildTerminalAnalytics } from './src/utils/analytics';
import { analyzeBackendLogs } from './src/utils/logDiagnostics';
import {
  computeHlCombinedEquity,
  computeLpHedgeMarginMetrics,
  type HlSpotStatePayload,
} from './src/utils/hyperliquid';
import {
  computePresetAllocForProfile,
  isValidBarbellCoin,
  isValidLpPoolPair,
  normalizeBarbellCoin,
  normalizeLpEfficiency,
  normalizeLpPoolPair,
} from './src/utils/strategyProfiles';
import type {
  ActionName,
  BarbellCoin,
  BarbellConfigPayload,
  BotStatePayload,
  LpEfficiencyMode,
  LpPoolPair,
  MarketTrendResponse,
} from './src/types/terminal';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

dotenv.config({ path: path.join(__dirname, '.env') });

const ETH_ADDRESS_RE = /^0x[a-fA-F0-9]{40}$/;
const HL_INFO_URL = 'https://api.hyperliquid.xyz/info';
const AUTH_STORE_PATH = path.resolve(__dirname, '.dashboard_auth.json');
const SESSION_TTL_MS = 12 * 60 * 60 * 1000; // 12 小时有效期
const SESSION_SIGNING_KEY = process.env.SESSION_SECRET || crypto.randomBytes(32).toString('hex');

const ALLOWED_ACTIONS = new Set(['deploy', 'emergency', 'restart', 'full_deploy_restart'] as const);
type AllowedAction = ActionName;

interface ActionTaskState {
  id: string;
  action: AllowedAction;
  status: 'running' | 'succeeded' | 'failed';
  startedAt: string;
  finishedAt: string | null;
  exitCode: number | null;
  outputLines: string[];
}

interface StoredFallbackAuth {
  salt: string;
  hash: string;
}

const loginFailures = new Map<string, { count: number; blockedUntil: number }>();
let currentTask: ActionTaskState | null = null;
const marketTrendCache = new Map<string, { data: MarketTrendResponse; savedAt: number }>();
const MARKET_CACHE_TTL_MS = 15 * 60 * 1000;

async function fetchWithRetry(
  url: string,
  init: RequestInit,
  attempts = 2,
  retryDelayMs = 320,
): Promise<Response> {
  let lastResponse: Response | null = null;
  let lastError: unknown = null;
  for (let i = 0; i < attempts; i += 1) {
    try {
      const res = await fetch(url, init);
      if (res.ok || (res.status < 500 && res.status !== 429)) {
        return res;
      }
      lastResponse = res;
    } catch (err) {
      lastError = err;
      if (err instanceof Error && err.name === 'AbortError') {
        throw err;
      }
    }
    if (i < attempts - 1) {
      await new Promise((resolve) => setTimeout(resolve, retryDelayMs));
    }
  }
  if (lastResponse) return lastResponse;
  throw lastError instanceof Error ? lastError : new Error('Upstream request failed');
}

function readEnvSnapshot(): Record<string, string> {
  const envPath = path.resolve(__dirname, '.env');
  const merged: Record<string, string> = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (typeof v === 'string') merged[k] = v;
  }
  if (fs.existsSync(envPath)) {
    try {
      const parsed = dotenv.parse(fs.readFileSync(envPath, 'utf-8'));
      Object.assign(merged, parsed);
    } catch {
      // Ignore malformed .env read errors; fallback to process.env
    }
  }
  return merged;
}

function readBarbellConfigFromEnv(env: Record<string, string>): BarbellConfigPayload {
  const parseClamped = (raw: string | undefined, min: number, max: number, fallback: number, roundInt = false): number => {
    const n = Number(raw);
    if (!Number.isFinite(n)) return fallback;
    const clamped = Math.max(min, Math.min(max, n));
    return roundInt ? Math.round(clamped) : clamped;
  };
  return {
    enabled: (env.BARBELL_ENABLED || 'false').trim().toLowerCase() === 'true',
    allocPct: parseClamped(env.BARBELL_ALLOC_PCT, 5, 35, 20),
    coin: normalizeBarbellCoin(env.BARBELL_COIN),
    leverage: parseClamped(env.BARBELL_LEVERAGE, 2, 8, 5),
    lookback: parseClamped(env.BARBELL_LOOKBACK, 5, 100, 20, true),
    stopAtr: parseClamped(env.BARBELL_STOP_ATR, 0.5, 6, 1.8),
    trailAtr: parseClamped(env.BARBELL_TRAIL_ATR, 0.5, 8, 2.2),
    maxLossPct: parseClamped(env.BARBELL_MAX_LOSS_PCT, 10, 90, 35),
  };
}

function writeEnvUpdates(updates: Record<string, string>): void {
  const envPath = path.resolve(__dirname, '.env');
  const examplePath = path.resolve(__dirname, '.env.example');
  let rawContent = '';
  if (fs.existsSync(envPath)) {
    rawContent = fs.readFileSync(envPath, 'utf-8');
  } else if (fs.existsSync(examplePath)) {
    rawContent = fs.readFileSync(examplePath, 'utf-8');
  }

  const remaining = { ...updates };
  const lines = rawContent ? rawContent.split(/\r?\n/) : [];
  const nextLines = lines.map((line) => {
    const match = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=/.exec(line);
    if (!match) return line;
    const key = match[1];
    if (!(key in remaining)) return line;
    const val = remaining[key];
    delete remaining[key];
    return `${key}=${val}`;
  });

  for (const [key, val] of Object.entries(remaining)) {
    if (nextLines.length > 0 && nextLines[nextLines.length - 1].trim() !== '') {
      nextLines.push('');
    }
    nextLines.push(`${key}=${val}`);
  }

  const finalBody = `${nextLines.join('\n').replace(/\n*$/, '')}\n`;
  const tmpPath = path.resolve(__dirname, `.env.tmp.${process.pid}.${Date.now()}`);
  fs.writeFileSync(tmpPath, finalBody, { encoding: 'utf-8', mode: 0o600 });
  fs.renameSync(tmpPath, envPath);

  for (const [key, val] of Object.entries(updates)) {
    process.env[key] = val;
  }
}

function isPlaceholder(val: string | undefined): boolean {
  if (!val) return true;
  const trimmed = val.trim();
  return trimmed === '' || trimmed.includes('您的') || trimmed.includes('请填入') || trimmed.includes('example');
}

function getConfiguredEnvPassword(): string {
  const env = readEnvSnapshot();
  const pw = (env.DASHBOARD_PASSWORD || '').trim();
  return isPlaceholder(pw) ? '' : pw;
}

function readFallbackAuth(): StoredFallbackAuth | null {
  if (!fs.existsSync(AUTH_STORE_PATH)) return null;
  try {
    const raw = JSON.parse(fs.readFileSync(AUTH_STORE_PATH, 'utf-8')) as Partial<StoredFallbackAuth>;
    if (typeof raw.salt === 'string' && typeof raw.hash === 'string' && raw.salt && raw.hash) {
      return { salt: raw.salt, hash: raw.hash };
    }
    return null;
  } catch {
    return null;
  }
}

function verifyPasswordConstantTime(candidate: string, expected: string): boolean {
  const a = crypto.createHash('sha256').update(candidate).digest();
  const b = crypto.createHash('sha256').update(expected).digest();
  return crypto.timingSafeEqual(a, b);
}

function verifyScryptHash(candidate: string, stored: StoredFallbackAuth): boolean {
  try {
    const derived = crypto.scryptSync(candidate, stored.salt, 64);
    const expected = Buffer.from(stored.hash, 'hex');
    if (derived.length !== expected.length) return false;
    return crypto.timingSafeEqual(derived, expected);
  } catch {
    return false;
  }
}

function issueSessionToken(): { token: string; expiresAt: string } {
  const expMs = Date.now() + SESSION_TTL_MS;
  const payload = Buffer.from(
    JSON.stringify({ exp: expMs, nonce: crypto.randomBytes(12).toString('hex') }),
    'utf-8',
  ).toString('base64url');
  const sig = crypto.createHmac('sha256', SESSION_SIGNING_KEY).update(payload).digest('base64url');
  return {
    token: `${payload}.${sig}`,
    expiresAt: new Date(expMs).toISOString(),
  };
}

function verifySessionToken(token: string): boolean {
  const parts = token.split('.');
  if (parts.length !== 2) return false;
  const [payload, sig] = parts;
  if (!payload || !sig) return false;

  const expectedSig = crypto.createHmac('sha256', SESSION_SIGNING_KEY).update(payload).digest('base64url');
  const sigBuf = Buffer.from(sig);
  const expectedBuf = Buffer.from(expectedSig);
  if (sigBuf.length !== expectedBuf.length || !crypto.timingSafeEqual(sigBuf, expectedBuf)) {
    return false;
  }

  try {
    const parsed = JSON.parse(Buffer.from(payload, 'base64url').toString('utf-8')) as { exp?: number };
    return typeof parsed.exp === 'number' && parsed.exp > Date.now();
  } catch {
    return false;
  }
}

function requireAuth(req: express.Request, res: express.Response, next: express.NextFunction): void {
  const authHeader = req.headers.authorization || '';
  const match = /^Bearer\s+(.+)$/i.exec(authHeader.trim());
  const token = match ? match[1].trim() : '';
  if (!token || !verifySessionToken(token)) {
    res.status(401).json({ error: '未登录或登录已过期，请先输入访问密码' });
    return;
  }
  next();
}

function resolvePythonExecutable(): string {
  const unixVenv = path.resolve(__dirname, 'venv', 'bin', 'python');
  if (fs.existsSync(unixVenv)) return unixVenv;
  const winVenv = path.resolve(__dirname, 'venv', 'Scripts', 'python.exe');
  if (fs.existsSync(winVenv)) return winVenv;
  return 'python3';
}

function readTailLines(filePath: string, maxLines = 120): string[] {
  if (!fs.existsSync(filePath)) return [];
  try {
    const stat = fs.statSync(filePath);
    const maxBytes = 96 * 1024;
    let content = '';
    if (stat.size <= maxBytes) {
      content = fs.readFileSync(filePath, 'utf-8');
    } else {
      const fd = fs.openSync(filePath, 'r');
      const buf = Buffer.alloc(maxBytes);
      fs.readSync(fd, buf, 0, maxBytes, stat.size - maxBytes);
      fs.closeSync(fd);
      content = buf.toString('utf-8');
      const firstNewline = content.indexOf('\n');
      if (firstNewline >= 0) content = content.slice(firstNewline + 1);
    }
    return content
      .split(/\r?\n/)
      .filter((line) => line.trim().length > 0)
      .slice(-maxLines)
      .map(redactPotentialSecrets);
  } catch {
    return [];
  }
}

function readLogLinesForDiagnostics(filePath: string, maxReadBytes = 12 * 1024 * 1024): {
  lines: string[];
  totalBytes: number;
} {
  if (!fs.existsSync(filePath)) return { lines: [], totalBytes: 0 };
  try {
    const stat = fs.statSync(filePath);
    let content = '';
    if (stat.size <= maxReadBytes) {
      content = fs.readFileSync(filePath, 'utf-8');
    } else {
      const fd = fs.openSync(filePath, 'r');
      const buf = Buffer.alloc(maxReadBytes);
      fs.readSync(fd, buf, 0, maxReadBytes, stat.size - maxReadBytes);
      fs.closeSync(fd);
      content = buf.toString('utf-8');
      const firstNewline = content.indexOf('\n');
      if (firstNewline >= 0) content = content.slice(firstNewline + 1);
    }
    const lines = content.split(/\r?\n/).filter((line) => line.trim().length > 0);
    return { lines, totalBytes: stat.size };
  } catch {
    return { lines: [], totalBytes: 0 };
  }
}

function readBotState(): { botState: Record<string, unknown> | null; botStateUpdatedAt: string | null } {
  const statePath = path.resolve(__dirname, 'bot_state.json');
  if (!fs.existsSync(statePath)) return { botState: null, botStateUpdatedAt: null };
  try {
    const botState = JSON.parse(fs.readFileSync(statePath, 'utf-8')) as Record<string, unknown>;
    const botStateUpdatedAt = fs.statSync(statePath).mtime.toISOString();
    return { botState, botStateUpdatedAt };
  } catch {
    return { botState: null, botStateUpdatedAt: null };
  }
}

async function createServer() {
  const app = express();
  app.use(express.json({ limit: '64kb' }));

  // Public auth status check (exposes zero secrets or trading data)
  app.get('/api/auth/state', (_req, res) => {
    const envPw = getConfiguredEnvPassword();
    const hasEnvPassword = envPw.length > 0;
    const hasFallback = Boolean(readFallbackAuth());
    res.json({
      envPasswordConfigured: hasEnvPassword,
      needsSetup: !hasEnvPassword && !hasFallback,
    });
  });

  // First-run fallback password claim (locked immediately once claimed or when DASHBOARD_PASSWORD is set in .env)
  app.post('/api/auth/setup', (req, res) => {
    if (getConfiguredEnvPassword().length > 0) {
      res.status(403).json({ error: '服务器 .env 已配置 DASHBOARD_PASSWORD，请直接登录' });
      return;
    }
    if (readFallbackAuth()) {
      res.status(403).json({ error: '初始化密码已设置，请直接输入密码登录' });
      return;
    }

    const password = typeof req.body?.password === 'string' ? req.body.password.trim() : '';
    if (password.length < 6 || password.length > 128) {
      res.status(400).json({ error: '请设置 6 至 128 位的强访问密码' });
      return;
    }

    const salt = crypto.randomBytes(16).toString('hex');
    const hash = crypto.scryptSync(password, salt, 64).toString('hex');
    fs.writeFileSync(AUTH_STORE_PATH, JSON.stringify({ salt, hash }), { encoding: 'utf-8', mode: 0o600 });

    const session = issueSessionToken();
    res.json(session);
  });

  // Password login with constant-time comparison and per-IP failure throttling
  app.post('/api/auth/login', (req, res) => {
    const clientIp = req.ip || 'unknown';
    const now = Date.now();
    const record = loginFailures.get(clientIp);
    if (record && record.blockedUntil > now) {
      const waitSec = Math.ceil((record.blockedUntil - now) / 1000);
      res.status(429).json({ error: `密码连续错误次数过多，请 ${waitSec} 秒后再试` });
      return;
    }

    const password = typeof req.body?.password === 'string' ? req.body.password.trim() : '';
    if (!password) {
      res.status(400).json({ error: '请输入访问密码' });
      return;
    }

    const envPw = getConfiguredEnvPassword();
    let valid = false;
    if (envPw.length > 0) {
      valid = verifyPasswordConstantTime(password, envPw);
    } else {
      const fallback = readFallbackAuth();
      if (!fallback) {
        res.status(400).json({ error: '尚未设置访问密码，请先完成首次密码设置' });
        return;
      }
      valid = verifyScryptHash(password, fallback);
    }

    if (!valid) {
      const nextCount = (record?.count || 0) + 1;
      loginFailures.set(clientIp, {
        count: nextCount,
        blockedUntil: nextCount >= 8 ? now + 5 * 60 * 1000 : 0,
      });
      res.status(401).json({ error: '密码错误，拒绝访问' });
      return;
    }

    loginFailures.delete(clientIp);
    const session = issueSessionToken();
    res.json(session);
  });

  // Strictly authenticated & read-only status endpoint (NEVER exposes private keys, tokens, or raw RPC URLs)
  app.get('/api/status', requireAuth, (_req, res) => {
    const env = readEnvSnapshot();
    const envPath = path.resolve(__dirname, '.env');
    const logPath = path.resolve(__dirname, 'bot.log');

    const rpcUrl = (env.ARBITRUM_RPC_URL || '').trim();
    const hasArbPrivateKey = !isPlaceholder(env.ARBITRUM_PRIVATE_KEY);
    const explicitHlAddr = (env.HL_MAIN_ADDRESS || '').trim();
    const explicitAgentKey = !isPlaceholder(env.HL_AGENT_PRIVATE_KEY);

    const { botState, botStateUpdatedAt } = readBotState();
    const stateWalletAddr = typeof botState?.wallet_address === 'string' ? botState.wallet_address : '';

    const resolvedHlAddr = ETH_ADDRESS_RE.test(explicitHlAddr)
      ? explicitHlAddr
      : ETH_ADDRESS_RE.test(stateWalletAddr)
        ? stateWalletAddr
        : null;

    const unifiedKeyMode = hasArbPrivateKey && isPlaceholder(explicitHlAddr);
    const hasHlMainAddress = Boolean(resolvedHlAddr) || unifiedKeyMode;
    const hasHlSigner = explicitAgentKey || unifiedKeyMode || (hasArbPrivateKey && isPlaceholder(env.HL_AGENT_PRIVATE_KEY));

    const logs = readTailLines(logPath, 200);
    const { lines: allLogLines, totalBytes } = readLogLinesForDiagnostics(logPath);
    const historyPath = path.resolve(__dirname, 'bot_history.jsonl');
    const { lines: historyJsonlLines } = readLogLinesForDiagnostics(historyPath, 2 * 1024 * 1024);
    const eventsPath = path.resolve(__dirname, 'bot_events.jsonl');
    const { lines: eventJsonlLines } = readLogLinesForDiagnostics(eventsPath, 2 * 1024 * 1024);
    const maxChunkBytes = 38000;
    const chunks = splitLogIntoSizedChunks(allLogLines, maxChunkBytes, true);
    const isDryRun = (env.DRY_RUN || 'true').toLowerCase() === 'true';
    const analytics = buildTerminalAnalytics({
      rawLogLines: allLogLines,
      historyJsonlLines,
      botState: botState as BotStatePayload | null,
      includeDryRun: isDryRun,
    });
    const logDiagnostics = analyzeBackendLogs({
      rawLogLines: allLogLines,
      historyJsonlLines,
      eventJsonlLines,
      botState: botState as BotStatePayload | null,
      days: 7,
      includeDryRun: isDryRun,
    });

    res.json({
      serverTime: new Date().toISOString(),
      envExists: fs.existsSync(envPath),
      config: {
        dryRun: (env.DRY_RUN || 'true').toLowerCase() === 'true',
        pollIntervalSeconds: Number(env.POLL_INTERVAL_SECONDS) || 30,
        gridPollSeconds: Math.max(5, Number(env.GRID_POLL_SECONDS) || 10),
        hasDashboardPassword: getConfiguredEnvPassword().length > 0,
        rpcConfigured: Boolean(rpcUrl) && !rpcUrl.includes('eth-mainnet'),
        rpcIsEthMainnetError: rpcUrl.includes('eth-mainnet'),
        hasArbPrivateKey,
        unifiedKeyMode,
        hasHlMainAddress,
        hlMainAddress: resolvedHlAddr,
        hasHlAgentKey: hasHlSigner,
        hasExplicitAgentKey: explicitAgentKey,
        hasTgConfig: !isPlaceholder(env.TG_BOT_TOKEN) && !isPlaceholder(env.TG_CHAT_ID),
        ethUsdcNftId: (env.ETH_USDC_NFT_ID || '').trim(),
        usdcUsdtNftId: (env.USDC_USDT_NFT_ID || '').trim(),
        initialCapitalUsd: Number(env.INITIAL_CAPITAL_USD) || 0,
        lpPoolPair: normalizeLpPoolPair(env.LP_POOL_PAIR),
        lpCapitalEfficiency: normalizeLpEfficiency(env.LP_CAPITAL_EFFICIENCY),
        downOorConfirmSeconds: (() => {
          const n = Number(env.DOWN_OOR_CONFIRM_SECONDS);
          return Number.isFinite(n) && n >= 0 ? n : 7200;
        })(),
        allocPcts: (() => {
          const lpPoolPair = normalizeLpPoolPair(env.LP_POOL_PAIR);
          const lpEff = normalizeLpEfficiency(env.LP_CAPITAL_EFFICIENCY);
          const preset = computePresetAllocForProfile(lpPoolPair, lpEff);
          const autoObj = (botState?.automation as Record<string, unknown> | undefined)?.alloc_pcts as
            | Record<string, unknown>
            | undefined;
          if (
            autoObj &&
            typeof autoObj.stable === 'number' &&
            typeof autoObj.hedged_lp === 'number' &&
            typeof autoObj.hl_margin === 'number'
          ) {
            return { stable: autoObj.stable, hedgedLp: autoObj.hedged_lp, hlMargin: autoObj.hl_margin };
          }
          const parsePct = (raw: string | undefined, fallback: number): number => {
            if (raw === undefined || raw.trim() === '') return fallback;
            const n = Number(raw);
            return Number.isFinite(n) ? n : fallback;
          };
          const st = parsePct(env.ALLOC_STABLE_PCT, preset.stable);
          const lp = parsePct(env.ALLOC_HEDGED_LP_PCT, preset.hedgedLp);
          const hl = parsePct(env.ALLOC_HL_MARGIN_PCT, preset.hlMargin);
          if ((st === 10 && lp === 65 && hl === 25) || (st === 10 && lp === 60 && hl === 30)) {
            return preset;
          }
          return { stable: st, hedgedLp: lp, hlMargin: hl };
        })(),
        rebalanceThresholdCfg: (() => {
          const raw = (env.REBALANCE_THRESHOLD_USD || 'auto').trim();
          if (!raw || raw.toLowerCase() === 'auto') return 'auto';
          const parsed = Number(raw);
          if (parsed === 15 || parsed === 28) return 'auto';
          return raw;
        })(),
        rebalanceThresholdUsd: (() => {
          const raw = (env.REBALANCE_THRESHOLD_USD || 'auto').trim();
          if (!raw || raw.toLowerCase() === 'auto') return null;
          const parsed = Number(raw);
          if (!Number.isFinite(parsed) || parsed <= 0 || parsed === 15 || parsed === 28) return null;
          return parsed;
        })(),
        ethRangePct: (env.ETH_RANGE_PCT || 'auto').trim(),
        ethRangeProfile: (env.ETH_RANGE_PROFILE || 'turbo').trim(),
        stableRangePct: Number(env.STABLE_RANGE_PCT) || 0.0004,
        autoCompound: (env.AUTO_COMPOUND || 'true').toLowerCase() === 'true',
        autoCompoundMinUsd: (() => {
          const raw = (env.AUTO_COMPOUND_MIN_USD || '').trim();
          if (!raw) return 8.0;
          const n = Number(raw);
          if (!Number.isFinite(n) || n <= 0 || n === 3) return 8.0;
          return n;
        })(),
        autoSweepIdle: (env.AUTO_SWEEP_IDLE || 'true').toLowerCase() === 'true',
        autoCapitalAdapt: (env.AUTO_CAPITAL_ADAPT || 'true').toLowerCase() === 'true',
        autoRecenter: (env.AUTO_RECENTER || 'true').toLowerCase() === 'true',
        outOfRangeConfirmSeconds: Number(env.OUT_OF_RANGE_CONFIRM_SECONDS) || 600,
        autoBlackSwanExit: (env.AUTO_BLACK_SWAN_EXIT || 'true').toLowerCase() === 'true',
        autoMarginRescueRatio: Number(env.AUTO_MARGIN_RESCUE_RATIO) || 0.68,
        autoMarginEmergencyRatio: Number(env.AUTO_MARGIN_EMERGENCY_RATIO) || 0.78,
        maxDailyTrades: Number(env.MAX_DAILY_TRADES) || 36,
        autoGasTopup: (env.AUTO_GAS_TOPUP || 'true').toLowerCase() === 'true',
        gasMinUsd: Number(env.GAS_MIN_USD) || 5.0,
        gasTargetUsd: Number(env.GAS_TARGET_USD) || 8.0,
        hlMakerFirst: (env.HL_MAKER_FIRST || 'true').toLowerCase() === 'true',
        ethRangeFundingGuard: (env.ETH_RANGE_FUNDING_GUARD || 'true').toLowerCase() === 'true',
        hasFallbackRpc: Boolean((env.ARBITRUM_RPC_FALLBACK_URLS || '').trim()),
        hlCrossLeverageCfg: (env.HL_CROSS_LEVERAGE || 'auto').trim() || 'auto',
        idleUsdcReserveCfg: (() => {
          const raw = (env.IDLE_USDC_RESERVE_USD || 'auto').trim();
          if (!raw || raw.toLowerCase() === 'auto' || Number(raw) === 40) return 'auto';
          return raw;
        })(),
        idleUsdcReserveUsd: (() => {
          const botRes = (botState?.automation as Record<string, unknown> | undefined)?.adaptive_reserve_usd;
          if (typeof botRes === 'number' && Number.isFinite(botRes)) return botRes;
          const raw = (env.IDLE_USDC_RESERVE_USD || 'auto').trim();
          const parsed = Number(raw);
          return Number.isFinite(parsed) && parsed > 0 ? parsed : 40.0;
        })(),
        strategyMode: (env.STRATEGY_MODE || 'lp_hedge').trim().toLowerCase() === 'hl_grid' ? 'hl_grid' : 'lp_hedge',
        barbellConfig: readBarbellConfigFromEnv(env),
        gridConfig: (() => {
          const priCoin = (env.GRID_COIN || 'ETH').trim().toUpperCase() || 'ETH';
          const rawSec = (env.GRID_SECONDARY_COIN || 'PAXG').trim().toUpperCase();
          const secondaryCoin =
            ['ETH', 'BTC', 'HYPE', 'SOL', 'PAXG'].includes(rawSec) && rawSec !== priCoin ? rawSec : 'NONE';
          const rawAlloc = Number(env.GRID_PRIMARY_ALLOC_PCT);
          const primaryAllocPct =
            Number.isFinite(rawAlloc) && rawAlloc >= 50 && rawAlloc <= 85 ? Math.round(rawAlloc) : 65;
          const reserveCfg = (env.GRID_ARB_RESERVE_USD || 'lean').trim().toLowerCase() || 'lean';
          return {
            coin: priCoin,
            secondaryCoin,
            primaryAllocPct,
            reserveCfg,
            levels: Number(env.GRID_LEVELS) || 5,
            stepPctCfg: (env.GRID_STEP_PCT || 'auto').trim() || 'auto',
            maxLeverage: Number(env.GRID_MAX_LEVERAGE) || 1.5,
            maxDrawdownPct: Number(env.GRID_MAX_DRAWDOWN_PCT) || 3.5,
            innerDense: (env.GRID_INNER_DENSE || 'true').trim().toLowerCase() !== 'false',
            trailingLock: (env.GRID_TRAILING_LOCK || 'true').trim().toLowerCase() !== 'false',
            autoResume: (env.GRID_AUTO_RESUME || 'true').trim().toLowerCase() !== 'false',
          };
        })(),
      },
      botState,
      botStateUpdatedAt,
      logs,
      analytics,
      logDiagnostics,
      logMeta: {
        totalBytes,
        totalLines: allLogLines.length,
        chunkCount: chunks.length,
        maxChunkBytes,
      },
    });
  });

  // Authenticated backend log diagnostic analyzer endpoint (recent N days recenter freq, fee income, gas/slippage wear, daily net PnL)
  app.get('/api/diagnostics/logs', requireAuth, (req, res) => {
    const rawDays = typeof req.query.days === 'string' ? Number.parseInt(req.query.days, 10) : 7;
    const days = Number.isFinite(rawDays) ? Math.max(1, Math.min(30, rawDays)) : 7;
    const env = readEnvSnapshot();
    const isDryRun = (env.DRY_RUN || 'true').toLowerCase() === 'true';
    const { botState } = readBotState();
    const { lines: allLogLines } = readLogLinesForDiagnostics(path.resolve(__dirname, 'bot.log'));
    const { lines: historyJsonlLines } = readLogLinesForDiagnostics(
      path.resolve(__dirname, 'bot_history.jsonl'),
      2 * 1024 * 1024,
    );
    const { lines: eventJsonlLines } = readLogLinesForDiagnostics(
      path.resolve(__dirname, 'bot_events.jsonl'),
      2 * 1024 * 1024,
    );

    const report = analyzeBackendLogs({
      rawLogLines: allLogLines,
      historyJsonlLines,
      eventJsonlLines,
      botState: botState as BotStatePayload | null,
      days,
      includeDryRun: isDryRun,
    });
    res.json(report);
  });

  // Authenticated one-click AI diagnostic bundle (strictly <= 42 KB, redacted secrets)
  app.get('/api/diagnostics/bundle', requireAuth, async (_req, res) => {
    const env = readEnvSnapshot();
    const { botState, botStateUpdatedAt } = readBotState();
    const logPath = path.resolve(__dirname, 'bot.log');
    const { lines: allLogLines, totalBytes } = readLogLinesForDiagnostics(logPath);

    const explicitHlAddr = (env.HL_MAIN_ADDRESS || '').trim();
    const stateWalletAddr = typeof botState?.wallet_address === 'string' ? botState.wallet_address : '';
    const resolvedHlAddr = ETH_ADDRESS_RE.test(explicitHlAddr)
      ? explicitHlAddr
      : ETH_ADDRESS_RE.test(stateWalletAddr)
        ? stateWalletAddr
        : '';

    let liveHlSnapshot: Record<string, unknown> | null = null;
    if (ETH_ADDRESS_RE.test(resolvedHlAddr)) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 3500);
      try {
        const [hlRes, spotRes, absRes] = await Promise.all([
          fetch(HL_INFO_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ type: 'clearinghouseState', user: resolvedHlAddr }),
            signal: controller.signal,
          }),
          fetch(HL_INFO_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ type: 'spotClearinghouseState', user: resolvedHlAddr }),
            signal: controller.signal,
          }).catch(() => null),
          fetch(HL_INFO_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ type: 'userAbstraction', user: resolvedHlAddr }),
            signal: controller.signal,
          }).catch(() => null),
        ]);
        if (hlRes.ok) {
          const userData = (await hlRes.json()) as {
            marginSummary?: { accountValue?: string; totalMarginUsed?: string };
            withdrawable?: string;
            assetPositions?: Array<{ position?: Record<string, unknown> }>;
          };
          let spotData: HlSpotStatePayload | null = null;
          if (spotRes && spotRes.ok) {
            try {
              spotData = (await spotRes.json()) as HlSpotStatePayload;
            } catch {
              spotData = null;
            }
          }
          let abstraction: string | null = null;
          if (absRes && absRes.ok) {
            try {
              const absJson = await absRes.json();
              if (typeof absJson === 'string') abstraction = absJson;
            } catch {
              abstraction = null;
            }
          }
          const equity = computeHlCombinedEquity(userData, spotData, abstraction);
          const ethPosSnap = userData.assetPositions?.find((p) => p.position?.coin === 'ETH')?.position ?? null;
          const btcPosSnap = userData.assetPositions?.find((p) => p.position?.coin === 'BTC')?.position ?? null;
          liveHlSnapshot = {
            address: resolvedHlAddr,
            abstraction: equity.abstraction,
            isUnified: equity.isUnified,
            accountValue: equity.accountValue > 0 ? String(equity.accountValue) : (userData.marginSummary?.accountValue ?? null),
            perpAccountValue: String(equity.perpVal),
            spotUsdcTotal: String(equity.spotUsdc),
            totalMarginUsed: userData.marginSummary?.totalMarginUsed ?? null,
            withdrawable: String(equity.withdrawable),
            ethPosition: ethPosSnap,
            btcPosition: btcPosSnap,
            positions: {
              ETH: ethPosSnap,
              BTC: btcPosSnap,
            },
          };
        }
      } catch {
        // Live HL query is best-effort for diagnostics; bot_state.json already holds recent snapshot
      } finally {
        clearTimeout(timer);
      }
    }

    const now = new Date();
    const text = buildDiagnosticBundleText({
      generatedAt: now.toISOString(),
      sanitizedEnv: sanitizeEnvForDiagnostics(env),
      botState,
      botStateUpdatedAt,
      liveHlSnapshot,
      rawLogLines: allLogLines,
      totalLogBytes: totalBytes,
      maxTotalBytes: 42000,
    });

    const stamp = now.toISOString().replace(/[:T]/g, '-').slice(0, 19);
    const filename = `wenwende-diagnostics-${stamp}.txt`;
    res.setHeader('Content-Type', 'text/plain; charset=utf-8');
    res.setHeader('Content-Disposition', `attachment; filename="${filename}"`);
    res.setHeader('Cache-Control', 'no-store');
    res.send(text);
  });

  // Authenticated chunked raw bot.log export (newest-first, each part strictly <= 40 KB)
  app.get('/api/diagnostics/log-part', requireAuth, (req, res) => {
    const rawPart = typeof req.query.part === 'string' ? req.query.part : '1';
    const partNum = Number.parseInt(rawPart, 10);
    if (!Number.isFinite(partNum) || partNum < 1) {
      res.status(400).json({ error: '无效的分片编号，必须为 >= 1 的整数' });
      return;
    }

    const logPath = path.resolve(__dirname, 'bot.log');
    const { lines: allLogLines } = readLogLinesForDiagnostics(logPath);
    const chunks = splitLogIntoSizedChunks(allLogLines, 38000, true);
    if (chunks.length === 0) {
      res.status(404).json({ error: '当前服务器上尚无 bot.log 日志内容' });
      return;
    }

    const target = chunks[partNum - 1];
    if (!target) {
      res.status(404).json({ error: `分片 ${partNum} 不存在（当前共 ${chunks.length} 片）` });
      return;
    }

    const header = [
      `# WenWenDe bot.log 分片 ${target.part}/${target.totalParts} (倒序：最新在最前 | 本片 ${target.lineCount} 行 | ${(target.byteLength / 1024).toFixed(1)} KB)`,
      `# 导出时间: ${new Date().toISOString()}`,
      '',
    ].join('\n');

    const filename = `wenwende-bot-log-part-${target.part}-of-${target.totalParts}.txt`;
    res.setHeader('Content-Type', 'text/plain; charset=utf-8');
    res.setHeader('Content-Disposition', `attachment; filename="${filename}"`);
    res.setHeader('Cache-Control', 'no-store');
    res.send(`${header}${target.content}`);
  });

  // Authenticated & read-only Hyperliquid Info API proxy
  app.get('/api/live-hl', requireAuth, async (req, res) => {
    const env = readEnvSnapshot();
    const { botState } = readBotState();
    const stateWalletAddr = typeof botState?.wallet_address === 'string' ? botState.wallet_address : '';

    const queryAddr = typeof req.query.address === 'string' ? req.query.address.trim() : '';
    const envAddr = (env.HL_MAIN_ADDRESS || '').trim();
    const targetAddr = queryAddr || (ETH_ADDRESS_RE.test(envAddr) ? envAddr : stateWalletAddr);

    if (!ETH_ADDRESS_RE.test(targetAddr)) {
      res.json({
        configured: false,
        reason: queryAddr
          ? '请输入有效的 42 位 0x 钱包地址'
          : '尚未检测到公开地址（若使用单私钥模式，运行一次 allocate.py 或 bot.py 后将自动同步）',
      });
      return;
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);

    try {
      const [userRes, spotRes, absRes, metaRes] = await Promise.all([
        fetchWithRetry(HL_INFO_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'clearinghouseState', user: targetAddr }),
          signal: controller.signal,
        }),
        fetchWithRetry(HL_INFO_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'spotClearinghouseState', user: targetAddr }),
          signal: controller.signal,
        }).catch(() => null),
        fetchWithRetry(HL_INFO_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'userAbstraction', user: targetAddr }),
          signal: controller.signal,
        }).catch(() => null),
        fetchWithRetry(HL_INFO_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'metaAndAssetCtxs' }),
          signal: controller.signal,
        }),
      ]);

      if (!userRes.ok || !metaRes.ok) {
        res.status(502).json({
          configured: true,
          address: targetAddr,
          error: `Hyperliquid 官方接口临时拥堵 (${userRes.status}/${metaRes.status})，请稍候自动重试（不影响链上交易）`,
        });
        return;
      }

      const userData = (await userRes.json()) as {
        marginSummary?: { accountValue?: string; totalMarginUsed?: string };
        withdrawable?: string;
        assetPositions?: Array<{
          position?: {
            coin?: string;
            szi?: string;
            entryPx?: string;
            unrealizedPnl?: string;
            liquidationPx?: string | null;
            marginUsed?: string | number;
            leverage?: { type?: string; value?: number };
          };
        }>;
      };
      let spotData: HlSpotStatePayload | null = null;
      if (spotRes && spotRes.ok) {
        try {
          spotData = (await spotRes.json()) as HlSpotStatePayload;
        } catch {
          spotData = null;
        }
      }
      let abstraction: string | null = null;
      if (absRes && absRes.ok) {
        try {
          const absJson = await absRes.json();
          if (typeof absJson === 'string') abstraction = absJson;
        } catch {
          abstraction = null;
        }
      }
      const metaData = (await metaRes.json()) as [
        { universe: Array<{ name: string; szDecimals: number }> },
        Array<{ markPx: string; funding: string }>,
      ];

      const strategyMode = (env.STRATEGY_MODE || 'lp_hedge').trim().toLowerCase() === 'hl_grid' ? 'hl_grid' : 'lp_hedge';
      const activeCoin =
        strategyMode === 'hl_grid' ? ((env.GRID_COIN || 'ETH').trim().toUpperCase() || 'ETH') : 'ETH';
      const coinIdx = metaData[0]?.universe?.findIndex((a) => a.name === activeCoin) ?? -1;
      const fallbackEthIdx = metaData[0]?.universe?.findIndex((a) => a.name === 'ETH') ?? -1;
      const ethIdx = coinIdx >= 0 ? coinIdx : fallbackEthIdx;
      const btcIdx = metaData[0]?.universe?.findIndex((a) => a.name === 'BTC') ?? -1;
      const ethCtx = ethIdx >= 0 ? metaData[1]?.[ethIdx] : undefined;
      const btcCtx = btcIdx >= 0 ? metaData[1]?.[btcIdx] : undefined;

      const rawEthPos =
        userData.assetPositions?.find((p) => p.position?.coin === activeCoin)?.position ??
        userData.assetPositions?.find((p) => p.position?.coin === 'ETH')?.position;
      const rawBtcPos = userData.assetPositions?.find((p) => p.position?.coin === 'BTC')?.position;

      const mapHlPos = (
        pos?: {
          szi?: string;
          entryPx?: string;
          unrealizedPnl?: string;
          liquidationPx?: string | null;
        },
      ) =>
        pos
          ? {
              szi: Number(pos.szi || 0),
              entryPx: Number(pos.entryPx || 0),
              unrealizedPnl: Number(pos.unrealizedPnl || 0),
              liquidationPx: pos.liquidationPx ? Number(pos.liquidationPx) : null,
            }
          : null;

      const equity = computeHlCombinedEquity(userData, spotData, abstraction);
      const lpPoolPair = normalizeLpPoolPair(env.LP_POOL_PAIR);
      const secGridCoin =
        strategyMode === 'hl_grid'
          ? (() => {
              const s = (env.GRID_SECONDARY_COIN || 'PAXG').trim().toUpperCase();
              return ['ETH', 'BTC', 'HYPE', 'SOL', 'PAXG'].includes(s) && s !== activeCoin ? s : null;
            })()
          : null;
      const hedgeCoins =
        strategyMode === 'hl_grid'
          ? secGridCoin
            ? [activeCoin, secGridCoin]
            : [activeCoin]
          : lpPoolPair === 'WBTC_ETH'
            ? ['BTC', 'ETH']
            : lpPoolPair === 'WBTC_USDC'
              ? ['BTC']
              : ['ETH'];
      const lpMargin = computeLpHedgeMarginMetrics({
        equity,
        assetPositions: userData.assetPositions,
        hedgeCoins,
      });
      const markPx = Number(ethCtx?.markPx || 0);
      const btcMarkPx = Number(btcCtx?.markPx || 0);
      const hourlyFunding = Number(ethCtx?.funding || 0);
      const btcHourlyFunding = Number(btcCtx?.funding || 0);
      const ethPosition = mapHlPos(rawEthPos);
      const btcPosition = mapHlPos(rawBtcPos);
      const secGridIdx = secGridCoin ? (metaData[0]?.universe?.findIndex((a) => a.name === secGridCoin) ?? -1) : -1;
      const secGridCtx = secGridIdx >= 0 ? metaData[1]?.[secGridIdx] : undefined;
      const secGridMarkPx = secGridCtx ? Number(secGridCtx.markPx || 0) : null;
      const secGridPos = secGridCoin
        ? mapHlPos(userData.assetPositions?.find((p) => p.position?.coin === secGridCoin)?.position)
        : null;

      const barbellEnabled = (env.BARBELL_ENABLED || 'false').trim().toLowerCase() === 'true';
      const barbellCoin = normalizeBarbellCoin(env.BARBELL_COIN);
      const barbellIdx = metaData[0]?.universe?.findIndex((a) => a.name === barbellCoin) ?? -1;
      const barbellCtx = barbellIdx >= 0 ? metaData[1]?.[barbellIdx] : undefined;
      const barbellMarkPx = barbellCtx ? Number(barbellCtx.markPx || 0) : null;
      const rawBarbellPos = barbellEnabled
        ? userData.assetPositions?.find((p) => p.position?.coin === barbellCoin)?.position
        : undefined;
      const barbellPosition = barbellEnabled ? mapHlPos(rawBarbellPos) : null;

      res.json({
        configured: true,
        address: targetAddr,
        fetchedAt: new Date().toISOString(),
        accountValue: equity.accountValue,
        marginUsed: equity.marginUsed,
        marginRatioPct: lpMargin.lpMarginRatioPct,
        totalMarginRatioPct: lpMargin.totalMarginRatioPct,
        isolatedMarginUsd: lpMargin.isolatedMarginUsd,
        withdrawable: equity.withdrawable,
        ethMarkPx: markPx,
        btcMarkPx,
        annualFundingPct: hourlyFunding * 24 * 365 * 100,
        btcAnnualFundingPct: btcHourlyFunding * 24 * 365 * 100,
        ethPosition,
        btcPosition,
        secondaryCoin: secGridCoin,
        secondaryMarkPx: secGridMarkPx,
        barbellCoin: barbellEnabled ? barbellCoin : null,
        barbellMarkPx: barbellEnabled ? barbellMarkPx : null,
        barbellPosition,
        positions: {
          ETH: mapHlPos(userData.assetPositions?.find((p) => p.position?.coin === 'ETH')?.position),
          BTC: btcPosition,
          ...(secGridCoin ? { [secGridCoin]: secGridPos } : {}),
          ...(barbellEnabled && barbellPosition ? { [barbellCoin]: barbellPosition } : {}),
        },
      });
    } catch (err) {
      res.status(504).json({
        configured: true,
        address: targetAddr,
        error: err instanceof Error && err.name === 'AbortError' ? 'Hyperliquid 查询超时' : '无法连接到 Hyperliquid API',
      });
    } finally {
      clearTimeout(timer);
    }
  });

  // Authenticated BTC & ETH trend query endpoint (Hyperliquid primary -> Binance Vision -> OKX -> 15m stale cache)
  app.get('/api/market-trend', requireAuth, async (req, res) => {
    const rawCoin = typeof req.query.coin === 'string' ? req.query.coin.trim().toUpperCase() : 'ETH';
    const rawRange = typeof req.query.range === 'string' ? req.query.range.trim().toLowerCase() : '7d';

    if (rawCoin !== 'BTC' && rawCoin !== 'ETH') {
      res.status(400).json({ error: '仅支持查询 BTC 或 ETH 行情' });
      return;
    }

    if (rawRange !== '24h' && rawRange !== '7d' && rawRange !== '30d') {
      res.status(400).json({ error: '无效的时间周期，仅支持 24h / 7d / 30d' });
      return;
    }

    const coin = rawCoin as 'BTC' | 'ETH';
    const range = rawRange as '24h' | '7d' | '30d';
    const spec = getRangeFetchSpec(range);
    const cacheKey = `${coin}:${range}`;

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 11000);

    const fetchOkxFundingMap = async (): Promise<Partial<Record<'BTC' | 'ETH', number>>> => {
      try {
        const [btcRes, ethRes] = await Promise.all([
          fetch('https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP', { signal: controller.signal }),
          fetch('https://www.okx.com/api/v5/public/funding-rate?instId=ETH-USDT-SWAP', { signal: controller.signal }),
        ]);
        const result: Partial<Record<'BTC' | 'ETH', number>> = {};
        if (btcRes.ok) {
          const val = parseOkxFundingAnnualPct(await btcRes.json());
          if (val !== null) result.BTC = val;
        }
        if (ethRes.ok) {
          const val = parseOkxFundingAnnualPct(await ethRes.json());
          if (val !== null) result.ETH = val;
        }
        return result;
      } catch {
        return {};
      }
    };

    const respondAndCache = (payload: MarketTrendResponse) => {
      marketTrendCache.set(cacheKey, { data: payload, savedAt: Date.now() });
      res.json(payload);
    };

    try {
      // 1) Primary: Hyperliquid (with quick retry on 5xx)
      try {
        const nowMs = Date.now();
        const startMs = nowMs - spec.durationMs;
        const [candleRes, metaRes] = await Promise.all([
          fetchWithRetry(HL_INFO_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              type: 'candleSnapshot',
              req: { coin, interval: spec.hlInterval, startTime: startMs, endTime: nowMs },
            }),
            signal: controller.signal,
          }),
          fetchWithRetry(HL_INFO_URL, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ type: 'metaAndAssetCtxs' }),
            signal: controller.signal,
          }),
        ]);

        if (candleRes.ok && metaRes.ok) {
          const rawCandles = (await candleRes.json()) as Array<{
            t?: number;
            o?: string;
            h?: string;
            l?: string;
            c?: string;
            v?: string;
          }>;
          const metaData = (await metaRes.json()) as [
            { universe: Array<{ name: string }> },
            Array<{ markPx?: string; prevDayPx?: string; funding?: string; dayNtlVlm?: string }>,
          ];

          const buildSnapshot = (coinName: 'BTC' | 'ETH') => {
            const idx = metaData[0]?.universe?.findIndex((a) => a.name === coinName) ?? -1;
            const ctx = idx >= 0 ? metaData[1]?.[idx] : undefined;
            const markPx = Number(ctx?.markPx || 0);
            const prevDayPx = Number(ctx?.prevDayPx || 0);
            const dayChangePct = prevDayPx > 0 ? ((markPx - prevDayPx) / prevDayPx) * 100 : 0;
            const annualFundingPct = Number(ctx?.funding || 0) * 24 * 365 * 100;
            const dayVolumeUsd = Number(ctx?.dayNtlVlm || 0);
            return {
              coin: coinName,
              markPx,
              prevDayPx,
              dayChangePct,
              annualFundingPct,
              dayVolumeUsd,
            };
          };

          const candles = (Array.isArray(rawCandles) ? rawCandles : [])
            .map((c) => ({
              timestamp: Number(c.t || 0),
              open: Number(c.o || 0),
              high: Number(c.h || 0),
              low: Number(c.l || 0),
              close: Number(c.c || 0),
              volume: Number(c.v || 0),
            }))
            .filter((c) => c.timestamp > 0 && c.close > 0)
            .sort((a, b) => a.timestamp - b.timestamp);

          if (candles.length > 0) {
            respondAndCache({
              coin,
              range,
              interval: spec.hlInterval,
              fetchedAt: new Date().toISOString(),
              sourceLabel: 'Hyperliquid 官方行情',
              snapshots: {
                BTC: buildSnapshot('BTC'),
                ETH: buildSnapshot('ETH'),
              },
              candles,
            });
            return;
          }
        }
      } catch (err) {
        if (err instanceof Error && err.name === 'AbortError') throw err;
      }

      // 2) Fallback 1: Binance Vision global public mirror + OKX perpetual funding rate
      try {
        const symbol = `${coin}USDT`;
        const [klineRes, tickerRes, fundingMap] = await Promise.all([
          fetch(
            `https://data-api.binance.vision/api/v3/klines?symbol=${symbol}&interval=${spec.binanceInterval}&limit=${spec.limit}`,
            { signal: controller.signal },
          ),
          fetch(
            'https://data-api.binance.vision/api/v3/ticker/24hr?symbols=%5B%22BTCUSDT%22,%22ETHUSDT%22%5D',
            { signal: controller.signal },
          ),
          fetchOkxFundingMap(),
        ]);

        if (klineRes.ok && tickerRes.ok) {
          const candles = parseBinanceKlines(await klineRes.json());
          const snapshots = parseBinance24hSnapshots(await tickerRes.json(), fundingMap);
          if (candles.length > 0 && snapshots) {
            respondAndCache({
              coin,
              range,
              interval: spec.hlInterval,
              fetchedAt: new Date().toISOString(),
              sourceLabel: 'Binance 公共行情镜像（Hyperliquid 临时拥堵自动切换）',
              snapshots,
              candles,
            });
            return;
          }
        }
      } catch (err) {
        if (err instanceof Error && err.name === 'AbortError') throw err;
      }

      // 3) Fallback 2: OKX SWAP Klines + Tickers + Funding
      try {
        const instId = `${coin}-USDT-SWAP`;
        const [okxCandleRes, okxTickersRes, fundingMap] = await Promise.all([
          fetch(
            `https://www.okx.com/api/v5/market/candles?instId=${instId}&bar=${spec.okxBar}&limit=${spec.limit}`,
            { signal: controller.signal },
          ),
          fetch('https://www.okx.com/api/v5/market/tickers?instType=SWAP', { signal: controller.signal }),
          fetchOkxFundingMap(),
        ]);

        if (okxCandleRes.ok && okxTickersRes.ok) {
          const candles = parseOkxCandles(await okxCandleRes.json());
          const snapshots = parseOkxSwapSnapshots(await okxTickersRes.json(), fundingMap);
          if (candles.length > 0 && snapshots) {
            respondAndCache({
              coin,
              range,
              interval: spec.hlInterval,
              fetchedAt: new Date().toISOString(),
              sourceLabel: 'OKX 永续合约行情（Hyperliquid 临时拥堵自动切换）',
              snapshots,
              candles,
            });
            return;
          }
        }
      } catch (err) {
        if (err instanceof Error && err.name === 'AbortError') throw err;
      }

      // 4) Last resort: Recent 15-minute cached snapshot
      const cached = marketTrendCache.get(cacheKey);
      if (cached && Date.now() - cached.savedAt <= MARKET_CACHE_TTL_MS) {
        res.json({
          ...cached.data,
          sourceLabel: '最近 15 分钟缓存行情（上游接口临时波动）',
        });
        return;
      }

      res.status(502).json({ error: '行情主源与备用镜像均暂不可用，请稍后点击「立即查询」重试' });
    } catch (err) {
      const cached = marketTrendCache.get(cacheKey);
      if (cached && Date.now() - cached.savedAt <= MARKET_CACHE_TTL_MS) {
        res.json({
          ...cached.data,
          sourceLabel: '最近 15 分钟缓存行情（网络请求超时兜底）',
        });
        return;
      }
      res.status(504).json({
        error: err instanceof Error && err.name === 'AbortError' ? '行情走势查询超时，请重试' : '无法连接到行情数据源',
      });
    } finally {
      clearTimeout(timer);
    }
  });

  interface ValidatedProfileResult {
    ok: true;
    poolPair: LpPoolPair;
    efficiencyMode: LpEfficiencyMode;
    downOorConfirmSeconds: number;
    alloc: { stable: number; hedgedLp: number; hlMargin: number };
    barbell: BarbellConfigPayload;
    updates: Record<string, string>;
    envBefore: Record<string, string>;
  }

  function validateProfileRequestBody(
    body: Record<string, unknown> | undefined,
    options: { switchToLpHedge?: boolean } = {},
  ): ValidatedProfileResult | { ok: false; error: string } {
    const rawPool = typeof body?.poolPair === 'string' ? body.poolPair.trim().toUpperCase() : '';
    const rawEff = typeof body?.efficiencyMode === 'string' ? body.efficiencyMode.trim().toLowerCase() : '';

    if (!isValidLpPoolPair(rawPool)) {
      return { ok: false, error: '无效的交易对配置，仅支持 ETH_USDC / WBTC_USDC / WBTC_ETH' };
    }
    if (rawEff !== 'standard' && rawEff !== 'high') {
      return { ok: false, error: '无效的效率模式，仅支持 standard / high' };
    }

    const poolPair = rawPool;
    const efficiencyMode = rawEff as LpEfficiencyMode;
    const envBefore = readEnvSnapshot();
    const prevBarbell = readBarbellConfigFromEnv(envBefore);

    const rawDownOor = body?.downOorConfirmSeconds;
    const fallbackDownOor = (() => {
      const n = Number(envBefore.DOWN_OOR_CONFIRM_SECONDS);
      return Number.isFinite(n) && n >= 600 ? Math.round(n) : 7200;
    })();
    const downOorConfirmSeconds =
      typeof rawDownOor === 'number' && Number.isFinite(rawDownOor)
        ? Math.max(600, Math.min(86400, Math.round(rawDownOor)))
        : fallbackDownOor;

    const barbellEnabled =
      typeof body?.barbellEnabled === 'boolean' ? body.barbellEnabled : prevBarbell.enabled;

    let barbellAllocPct = prevBarbell.allocPct;
    if (body?.barbellAllocPct !== undefined) {
      if (typeof body.barbellAllocPct !== 'number' || !Number.isFinite(body.barbellAllocPct)) {
        return { ok: false, error: '无效的杠铃资金配比，必须为 5% ~ 35% 之间的数字' };
      }
      if (body.barbellAllocPct < 5 || body.barbellAllocPct > 35) {
        return { ok: false, error: '杠铃突破配比必须在 5% ~ 35% 之间' };
      }
      barbellAllocPct = Math.round(body.barbellAllocPct * 10) / 10;
    }

    let barbellCoin: BarbellCoin = prevBarbell.coin;
    if (body?.barbellCoin !== undefined) {
      const rawCoin = typeof body.barbellCoin === 'string' ? body.barbellCoin.trim().toUpperCase() : '';
      if (!isValidBarbellCoin(rawCoin)) {
        return { ok: false, error: '无效的杠铃突破标的，仅支持 SOL / BTC / ETH / PAXG / HYPE' };
      }
      barbellCoin = rawCoin;
    }

    let barbellLeverage = prevBarbell.leverage;
    if (body?.barbellLeverage !== undefined) {
      if (typeof body.barbellLeverage !== 'number' || !Number.isFinite(body.barbellLeverage)) {
        return { ok: false, error: '无效的杠铃杠杆倍数，必须为 2x ~ 8x 之间的数字' };
      }
      if (body.barbellLeverage < 2 || body.barbellLeverage > 8) {
        return { ok: false, error: '杠铃逐仓杠杆必须在 2x ~ 8x 之间' };
      }
      barbellLeverage = Math.round(body.barbellLeverage * 10) / 10;
    }

    const alloc = computePresetAllocForProfile(poolPair, efficiencyMode);
    const barbell: BarbellConfigPayload = {
      ...prevBarbell,
      enabled: barbellEnabled,
      allocPct: barbellAllocPct,
      coin: barbellCoin,
      leverage: barbellLeverage,
    };

    const updates: Record<string, string> = {
      LP_POOL_PAIR: poolPair,
      LP_CAPITAL_EFFICIENCY: efficiencyMode,
      ALLOC_STABLE_PCT: String(alloc.stable),
      ALLOC_HEDGED_LP_PCT: String(alloc.hedgedLp),
      ALLOC_HL_MARGIN_PCT: String(alloc.hlMargin),
      DOWN_OOR_CONFIRM_SECONDS: String(downOorConfirmSeconds),
      BARBELL_ENABLED: barbell.enabled ? 'true' : 'false',
      BARBELL_ALLOC_PCT: String(barbell.allocPct),
      BARBELL_COIN: barbell.coin,
      BARBELL_LEVERAGE: String(barbell.leverage),
    };
    if (options.switchToLpHedge) {
      updates.STRATEGY_MODE = 'lp_hedge';
    }

    return {
      ok: true,
      poolPair,
      efficiencyMode,
      downOorConfirmSeconds,
      alloc,
      barbell,
      updates,
      envBefore,
    };
  }

  function spawnOpsTask(
    action: AllowedAction,
    res: express.Response,
    extraResponse?: Record<string, unknown>,
  ): void {
    if (currentTask && currentTask.status === 'running') {
      res.status(409).json({ error: `当前正在执行「${currentTask.action}」任务，请等待其完成后再操作` });
      return;
    }

    const pythonBin = resolvePythonExecutable();
    const opsScript = path.resolve(__dirname, 'ops.py');
    if (!fs.existsSync(opsScript)) {
      res.status(500).json({ error: '服务器缺少 ops.py 控制脚本' });
      return;
    }

    const task: ActionTaskState = {
      id: crypto.randomBytes(8).toString('hex'),
      action,
      status: 'running',
      startedAt: new Date().toISOString(),
      finishedAt: null,
      exitCode: null,
      outputLines: [`▶ 正在启动 Python 执行器: ${action} ...`],
    };
    currentTask = task;

    const child = spawn(pythonBin, ['-u', opsScript, action], {
      cwd: __dirname,
      shell: false,
      env: process.env,
    });

    const appendLines = (chunk: Buffer) => {
      const lines = chunk
        .toString('utf-8')
        .split(/\r?\n/)
        .map((l) => l.trimEnd())
        .filter((l) => l.length > 0);
      if (lines.length === 0) return;
      task.outputLines = [...task.outputLines, ...lines].slice(-160);
    };

    child.stdout.on('data', appendLines);
    child.stderr.on('data', appendLines);

    const killTimer = setTimeout(() => {
      if (task.status === 'running') {
        task.outputLines = [...task.outputLines, '⏱️ 执行超时（超过 9 分钟），已终止进程。'].slice(-160);
        child.kill('SIGTERM');
      }
    }, 9 * 60 * 1000);

    child.on('error', (err) => {
      clearTimeout(killTimer);
      task.status = 'failed';
      task.finishedAt = new Date().toISOString();
      task.exitCode = -1;
      task.outputLines = [...task.outputLines, `❌ 无法启动执行进程: ${err.message}`].slice(-160);
    });

    child.on('close', (code) => {
      clearTimeout(killTimer);
      task.exitCode = code ?? -1;
      task.status = code === 0 ? 'succeeded' : 'failed';
      task.finishedAt = new Date().toISOString();
    });

    res.status(202).json({ task, ...(extraResponse || {}) });
  }

  // Authenticated LP + Barbell profit optimization profile switcher (.env atomic update)
  app.post('/api/config/lp-profile', requireAuth, (req, res) => {
    const validated = validateProfileRequestBody(req.body as Record<string, unknown> | undefined);
    if (!validated.ok) {
      res.status(400).json({ error: validated.error });
      return;
    }

    writeEnvUpdates(validated.updates);

    const { poolPair, efficiencyMode, downOorConfirmSeconds, alloc, barbell, envBefore } = validated;
    const { botState } = readBotState();
    const activeOnChainPair = (
      (botState?.uniswap as Record<string, unknown> | undefined)?.pair ||
      botState?.lp_pool_pair ||
      ''
    )
      .toString()
      .trim()
      .toUpperCase();
    const nftIdEnv = (envBefore.ETH_USDC_NFT_ID || '').trim();
    const hasActiveNft = Boolean((nftIdEnv && nftIdEnv !== '0') || (botState?.uniswap as Record<string, unknown> | undefined)?.nft_id);
    const requiresRestart = Boolean(hasActiveNft && activeOnChainPair !== poolPair);

    const pairLabel =
      poolPair === 'WBTC_ETH' ? 'WBTC/WETH 0.05%' : poolPair === 'WBTC_USDC' ? 'WBTC/USDC 0.05%' : 'WETH/USDC 0.05%';
    const effLabel = efficiencyMode === 'high' ? `压缩提效 (${alloc.stable}/${alloc.hedgedLp}/${alloc.hlMargin})` : `标准稳健 (${alloc.stable}/${alloc.hedgedLp}/${alloc.hlMargin})`;
    const barbellLabel = barbell.enabled
      ? `杠铃 ${barbell.allocPct}% ${barbell.coin} ${barbell.leverage}x`
      : '杠铃策略关闭';

    res.json({
      ok: true,
      requiresRestart,
      message: requiresRestart
        ? `已保存为「${pairLabel} · ${effLabel} · ${barbellLabel}」，检测到链上已有其他池子持仓，请点击「一键全面部署并重启」完成换池建仓。`
        : `已保存为「${pairLabel} · ${effLabel} · ${barbellLabel}」（bot.py 下轮巡检自动热加载，如需立刻清仓重开可点击「一键全面部署并重启」）。`,
      config: {
        lpPoolPair: poolPair,
        lpCapitalEfficiency: efficiencyMode,
        allocPcts: alloc,
        downOorConfirmSeconds,
        barbell,
      },
    });
  });

  // Authenticated action status & single-flight Python ops launcher (zero shell interpolation)
  app.get('/api/actions/status', requireAuth, (_req, res) => {
    res.json({ task: currentTask });
  });

  app.post('/api/actions/run', requireAuth, (req, res) => {
    const rawAction = typeof req.body?.action === 'string' ? req.body.action.trim() : '';
    if (!ALLOWED_ACTIONS.has(rawAction as AllowedAction)) {
      res.status(400).json({ error: '无效的操作指令，仅允许 deploy / emergency / restart / full_deploy_restart' });
      return;
    }
    spawnOpsTask(rawAction as AllowedAction, res);
  });

  app.post('/api/actions/full-deploy-restart', requireAuth, (req, res) => {
    if (currentTask && currentTask.status === 'running') {
      res.status(409).json({ error: `当前正在执行「${currentTask.action}」任务，请等待其完成后再操作` });
      return;
    }

    const opsScript = path.resolve(__dirname, 'ops.py');
    if (!fs.existsSync(opsScript)) {
      res.status(500).json({ error: '服务器缺少 ops.py 控制脚本' });
      return;
    }

    const validated = validateProfileRequestBody(req.body as Record<string, unknown> | undefined, {
      switchToLpHedge: true,
    });
    if (!validated.ok) {
      res.status(400).json({ error: validated.error });
      return;
    }

    writeEnvUpdates(validated.updates);

    spawnOpsTask('full_deploy_restart', res, {
      config: {
        lpPoolPair: validated.poolPair,
        lpCapitalEfficiency: validated.efficiencyMode,
        allocPcts: validated.alloc,
        downOorConfirmSeconds: validated.downOorConfirmSeconds,
        barbell: validated.barbell,
      },
    });
  });

  // Authenticated hot-update for Hyperliquid dynamic grid risk parameters (.env hot-reloaded by grid_bot.py)
  app.post('/api/config/grid-profile', requireAuth, (req, res) => {
    const envBefore = readEnvSnapshot();
    const gridCoin = (envBefore.GRID_COIN || 'ETH').trim().toUpperCase() || 'ETH';
    const rawSec = typeof req.body?.secondaryCoin === 'string' ? req.body.secondaryCoin.trim().toUpperCase() : (envBefore.GRID_SECONDARY_COIN || 'PAXG').trim().toUpperCase();
    const secondaryCoin =
      ['ETH', 'BTC', 'HYPE', 'SOL', 'PAXG'].includes(rawSec) && rawSec !== gridCoin ? rawSec : 'NONE';
    const rawAlloc = Number(req.body?.primaryAllocPct);
    const primaryAllocPct =
      Number.isFinite(rawAlloc) && rawAlloc >= 50 && rawAlloc <= 85 ? Math.round(rawAlloc) : 65;
    const rawReserve = typeof req.body?.reserveCfg === 'string' ? req.body.reserveCfg.trim().toLowerCase() : 'lean';
    const reserveCfg = rawReserve === 'auto' ? 'auto' : 'lean';

    const rawLevels = Number(req.body?.levels);
    const levels = Number.isFinite(rawLevels) && rawLevels >= 2 && rawLevels <= 6 ? Math.round(rawLevels) : 5;
    const rawMaxLev = Number(req.body?.maxLeverage);
    const maxLeverage = Number.isFinite(rawMaxLev) && rawMaxLev >= 0.5 && rawMaxLev <= 2.0 ? Math.round(rawMaxLev * 10) / 10 : 1.5;
    const rawDd = Number(req.body?.maxDrawdownPct);
    const maxDrawdownPct = Number.isFinite(rawDd) && rawDd >= 2.5 && rawDd <= 15.0 ? Math.round(rawDd * 10) / 10 : 3.5;
    const rawStep = typeof req.body?.stepPctCfg === 'string' ? req.body.stepPctCfg.trim().toLowerCase() : 'auto';
    let stepPctCfg = 'auto';
    if (rawStep && rawStep !== 'auto') {
      const n = Number(rawStep);
      if (Number.isFinite(n) && n >= 0.0055 && n <= 0.03) {
        stepPctCfg = String(Number(n.toFixed(4)));
      }
    }
    const innerDense = req.body?.innerDense !== false;
    const trailingLock = req.body?.trailingLock !== false;
    const autoResume = req.body?.autoResume !== false;

    writeEnvUpdates({
      GRID_SECONDARY_COIN: secondaryCoin,
      GRID_PRIMARY_ALLOC_PCT: String(primaryAllocPct),
      GRID_ARB_RESERVE_USD: reserveCfg,
      GRID_LEVELS: String(levels),
      GRID_STEP_PCT: stepPctCfg,
      GRID_MAX_LEVERAGE: String(maxLeverage),
      GRID_MAX_DRAWDOWN_PCT: String(maxDrawdownPct),
      GRID_INNER_DENSE: innerDense ? 'true' : 'false',
      GRID_TRAILING_LOCK: trailingLock ? 'true' : 'false',
      GRID_AUTO_RESUME: autoResume ? 'true' : 'false',
      GRID_POLL_SECONDS: envBefore.GRID_POLL_SECONDS && Number(envBefore.GRID_POLL_SECONDS) <= 10 ? envBefore.GRID_POLL_SECONDS : '10',
    });

    const pairDesc = secondaryCoin !== 'NONE' ? `${gridCoin}(${primaryAllocPct}%) + ${secondaryCoin}(${100 - primaryAllocPct}%)` : `${gridCoin} 单币`;
    res.json({
      ok: true,
      message: `已保存机构级网格配置：${pairDesc} · ${levels} 档${innerDense ? '(微格距)' : ''} · 杠杆 ${maxLeverage}x · 硬止损 -${maxDrawdownPct.toFixed(1)}%${trailingLock ? ' · 追踪锁盈' : ''}（grid_bot.py 10s内热生效）`,
      gridConfig: {
        coin: gridCoin,
        secondaryCoin,
        primaryAllocPct,
        reserveCfg,
        levels,
        stepPctCfg,
        maxLeverage,
        maxDrawdownPct,
        innerDense,
        trailingLock,
        autoResume,
      },
    });
  });

  // Authenticated switch to Hyperliquid Pure Maker Dynamic Grid (safely unwinds LP & shorts, sets STRATEGY_MODE=hl_grid, and deploys grid_bot.py)
  app.post('/api/actions/deploy-grid', requireAuth, (req, res) => {
    if (currentTask && currentTask.status === 'running') {
      res.status(409).json({ error: `当前正在执行「${currentTask.action}」任务，请等待其完成后再操作` });
      return;
    }

    const opsScript = path.resolve(__dirname, 'ops.py');
    if (!fs.existsSync(opsScript)) {
      res.status(500).json({ error: '服务器缺少 ops.py 控制脚本' });
      return;
    }

    const rawCoin = typeof req.body?.coin === 'string' ? req.body.coin.trim().toUpperCase() : 'ETH';
    const gridCoin = ['ETH', 'BTC', 'HYPE', 'SOL', 'PAXG'].includes(rawCoin) ? rawCoin : 'ETH';
    const rawSec = typeof req.body?.secondaryCoin === 'string' ? req.body.secondaryCoin.trim().toUpperCase() : 'PAXG';
    const secondaryCoin =
      ['ETH', 'BTC', 'HYPE', 'SOL', 'PAXG'].includes(rawSec) && rawSec !== gridCoin ? rawSec : 'NONE';
    const rawAlloc = Number(req.body?.primaryAllocPct);
    const primaryAllocPct =
      Number.isFinite(rawAlloc) && rawAlloc >= 50 && rawAlloc <= 85 ? Math.round(rawAlloc) : 65;
    const rawReserve = typeof req.body?.reserveCfg === 'string' ? req.body.reserveCfg.trim().toLowerCase() : 'lean';
    const reserveCfg = rawReserve === 'auto' ? 'auto' : 'lean';

    const rawLevels = Number(req.body?.levels);
    const levels = Number.isFinite(rawLevels) && rawLevels >= 2 && rawLevels <= 6 ? Math.round(rawLevels) : 5;
    const rawMaxLev = Number(req.body?.maxLeverage);
    const maxLeverage = Number.isFinite(rawMaxLev) && rawMaxLev >= 0.5 && rawMaxLev <= 2.0 ? Math.round(rawMaxLev * 10) / 10 : 1.5;
    const rawDd = Number(req.body?.maxDrawdownPct);
    const maxDrawdownPct = Number.isFinite(rawDd) && rawDd >= 2.5 && rawDd <= 15.0 ? Math.round(rawDd * 10) / 10 : 3.5;
    const rawStep = typeof req.body?.stepPctCfg === 'string' ? req.body.stepPctCfg.trim().toLowerCase() : 'auto';
    let stepPctCfg = 'auto';
    if (rawStep && rawStep !== 'auto') {
      const n = Number(rawStep);
      if (Number.isFinite(n) && n >= 0.0055 && n <= 0.03) {
        stepPctCfg = String(Number(n.toFixed(4)));
      }
    }
    const innerDense = req.body?.innerDense !== false;
    const trailingLock = req.body?.trailingLock !== false;
    const autoResume = req.body?.autoResume !== false;

    writeEnvUpdates({
      STRATEGY_MODE: 'hl_grid',
      GRID_COIN: gridCoin,
      GRID_SECONDARY_COIN: secondaryCoin,
      GRID_PRIMARY_ALLOC_PCT: String(primaryAllocPct),
      GRID_ARB_RESERVE_USD: reserveCfg,
      GRID_LEVELS: String(levels),
      GRID_STEP_PCT: stepPctCfg,
      GRID_MAX_LEVERAGE: String(maxLeverage),
      GRID_MAX_DRAWDOWN_PCT: String(maxDrawdownPct),
      GRID_INNER_DENSE: innerDense ? 'true' : 'false',
      GRID_TRAILING_LOCK: trailingLock ? 'true' : 'false',
      GRID_AUTO_RESUME: autoResume ? 'true' : 'false',
      GRID_POLL_SECONDS: '10',
    });

    const pairDesc = secondaryCoin !== 'NONE' ? `${gridCoin}+${secondaryCoin}` : gridCoin;
    spawnOpsTask('deploy', res, {
      message: `已切换为「机构级纯 Maker 动态网格 (${pairDesc})」，正在平掉旧单、按 ${reserveCfg === 'lean' ? '94% 高效资金利用率' : '68% 稳健资金比例'} 划转至 Hyperliquid 并启动双保险 WS 守护进程...`,
      gridConfig: {
        coin: gridCoin,
        secondaryCoin,
        primaryAllocPct,
        reserveCfg,
        levels,
        stepPctCfg,
        maxLeverage,
        maxDrawdownPct,
        innerDense,
        trailingLock,
        autoResume,
      },
    });
  });

  const isProd = process.env.NODE_ENV === 'production';
  const distPath = path.resolve(__dirname, 'dist');
  const PORT = Number(process.env.PORT) || (isProd ? 3005 : 3000);

  if (isProd) {
    app.use(express.static(distPath));
    app.get('*', (_req, res) => {
      res.sendFile(path.join(distPath, 'index.html'));
    });
  } else {
    const { createServer: createViteServer } = await import('vite');
    const vite = await createViteServer({
      server: { middlewareMode: true },
      appType: 'spa',
    });
    app.use(vite.middlewares);
  }

  const httpServer = app.listen(PORT, '0.0.0.0', () => {
    console.log(`Crypto Hedged LP Terminal running on port ${PORT} (${isProd ? 'production' : 'development'})`);
  });
  // 防止默认 5 秒 keep-alive 与浏览器长连接池竞争导致偶发 Failed to fetch / ERR_CONNECTION_RESET
  httpServer.keepAliveTimeout = 65000;
  httpServer.headersTimeout = 66000;
}

createServer().catch((err) => {
  console.error('Failed to start server:', err);
  process.exit(1);
});
