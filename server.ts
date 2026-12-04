import express from 'express';
import fs from 'fs';
import path from 'path';
import dotenv from 'dotenv';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

dotenv.config({ path: path.join(__dirname, '.env') });

const ETH_ADDRESS_RE = /^0x[a-fA-F0-9]{40}$/;
const HL_INFO_URL = 'https://api.hyperliquid.xyz/info';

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

function isPlaceholder(val: string | undefined): boolean {
  if (!val) return true;
  const trimmed = val.trim();
  return trimmed === '' || trimmed.includes('您的') || trimmed.includes('请填入') || trimmed.includes('example');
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
      .slice(-maxLines);
  } catch {
    return [];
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
  app.use(express.json());

  // Strictly read-only status endpoint: NEVER exposes private keys, bot tokens, or RPC API keys
  app.get('/api/status', (_req, res) => {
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

    const logs = readTailLines(logPath, 120);

    res.json({
      serverTime: new Date().toISOString(),
      envExists: fs.existsSync(envPath),
      config: {
        dryRun: (env.DRY_RUN || 'true').toLowerCase() === 'true',
        pollIntervalSeconds: Number(env.POLL_INTERVAL_SECONDS) || 30,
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
        allocPcts: {
          stable: Number(env.ALLOC_STABLE_PCT) || 40,
          hedgedLp: Number(env.ALLOC_HEDGED_LP_PCT) || 40,
          hlMargin: Number(env.ALLOC_HL_MARGIN_PCT) || 20,
        },
        rebalanceThresholdUsd: Number(env.REBALANCE_THRESHOLD_USD) || 15,
      },
      botState,
      botStateUpdatedAt,
      logs,
    });
  });

  // Read-only Hyperliquid Info API proxy (strictly validated 0x address + hardcoded HL endpoint)
  app.get('/api/live-hl', async (req, res) => {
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
      const [userRes, metaRes] = await Promise.all([
        fetch(HL_INFO_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: 'clearinghouseState', user: targetAddr }),
          signal: controller.signal,
        }),
        fetch(HL_INFO_URL, {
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
          error: `Hyperliquid API 响应异常 (${userRes.status}/${metaRes.status})`,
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
          };
        }>;
      };
      const metaData = (await metaRes.json()) as [
        { universe: Array<{ name: string; szDecimals: number }> },
        Array<{ markPx: string; funding: string }>,
      ];

      const ethIdx = metaData[0]?.universe?.findIndex((a) => a.name === 'ETH') ?? -1;
      const ethCtx = ethIdx >= 0 ? metaData[1]?.[ethIdx] : undefined;
      const ethPos = userData.assetPositions?.find((p) => p.position?.coin === 'ETH')?.position;

      const accountValue = Number(userData.marginSummary?.accountValue || 0);
      const marginUsed = Number(userData.marginSummary?.totalMarginUsed || 0);
      const withdrawable = Number(userData.withdrawable || 0);
      const markPx = Number(ethCtx?.markPx || 0);
      const hourlyFunding = Number(ethCtx?.funding || 0);

      res.json({
        configured: true,
        address: targetAddr,
        fetchedAt: new Date().toISOString(),
        accountValue,
        marginUsed,
        marginRatioPct: accountValue > 0 ? (marginUsed / accountValue) * 100 : 0,
        withdrawable,
        ethMarkPx: markPx,
        annualFundingPct: hourlyFunding * 24 * 365 * 100,
        ethPosition: ethPos
          ? {
              szi: Number(ethPos.szi || 0),
              entryPx: Number(ethPos.entryPx || 0),
              unrealizedPnl: Number(ethPos.unrealizedPnl || 0),
              liquidationPx: ethPos.liquidationPx ? Number(ethPos.liquidationPx) : null,
            }
          : null,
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

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`Crypto Hedged LP Terminal running on port ${PORT} (${isProd ? 'production' : 'development'})`);
  });
}

createServer().catch((err) => {
  console.error('Failed to start server:', err);
  process.exit(1);
});
