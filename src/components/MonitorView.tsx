import React, { useState, useMemo, useEffect } from 'react';
import {
  RefreshCw,
  AlertTriangle,
  CheckCircle2,
  XCircle,
  Search,
  Terminal,
  Play,
  ShieldAlert,
  RotateCcw,
  Lock,
  Download,
  FileArchive,
  SlidersHorizontal,
  Zap,
} from 'lucide-react';
import { reverseLogsForDisplay } from '../utils/diagnostics';
import { computeCombinedStrategyAllocation } from '../utils/strategyProfiles';
import type {
  ActionName,
  ActionTaskState,
  BarbellCoin,
  DeployGridPayload,
  DeployGridResponse,
  FullDeployRestartResponse,
  LiveHlResponse,
  LogDiagnosticsReport,
  LpEfficiencyMode,
  LpPoolPair,
  LpProfileUpdatePayload,
  LpProfileUpdateResponse,
  MarketCoin,
  MarketRange,
  MarketTrendResponse,
  ServerStatusResponse,
} from '../types/terminal';
import { MarketTrendSection } from './MarketTrendSection';
import { PnlAttributionChart } from './PnlAttributionChart';

interface MonitorViewProps {
  status: ServerStatusResponse | null;
  liveHl: LiveHlResponse | null;
  loading: boolean;
  error: string | null;
  customHlAddress: string;
  onCustomHlAddressChange: (addr: string) => void;
  onLookupHl: (addr: string) => void;
  onRefresh: () => void;
  onLogout: () => void;
  actionTask: ActionTaskState | null;
  actionSubmitting: boolean;
  actionError: string | null;
  onClearActionError: () => void;
  onTriggerAction: (action: ActionName) => Promise<void>;
  onUpdateLpProfile?: (payload: LpProfileUpdatePayload) => Promise<LpProfileUpdateResponse>;
  onFullDeployAndRestart?: (payload: LpProfileUpdatePayload) => Promise<FullDeployRestartResponse>;
  onDeployGrid?: (payload: DeployGridPayload) => Promise<DeployGridResponse>;
  trendCoin: MarketCoin;
  trendRange: MarketRange;
  marketTrend: MarketTrendResponse | null;
  trendLoading: boolean;
  trendError: string | null;
  onTrendCoinChange: (coin: MarketCoin) => void;
  onTrendRangeChange: (range: MarketRange) => void;
  onRefreshTrend: () => void;
  onDownloadDiagnostics: () => Promise<{ filename: string; sizeBytes: number }>;
  onDownloadLogPart: (part: number) => Promise<{ filename: string; sizeBytes: number }>;
  logDiagnostics?: LogDiagnosticsReport | null;
  diagDays?: 3 | 7 | 14;
  diagLoading?: boolean;
  diagError?: string | null;
  onSelectDiagDays?: (days: 3 | 7 | 14) => void;
}

const LP_POOL_META: Record<
  LpPoolPair,
  {
    pair: LpPoolPair;
    label: string;
    shortLabel: string;
    isDual: boolean;
    baseCoin: 'ETH' | 'BTC';
    desc: string;
  }
> = {
  ETH_USDC: {
    pair: 'ETH_USDC',
    label: 'WETH/USDC 0.05%',
    shortLabel: 'ETH/USDC',
    isDual: false,
    baseCoin: 'ETH',
    desc: '经典蓝筹高流动性主池，单边 ETH 1:1 空单对冲',
  },
  WBTC_USDC: {
    pair: 'WBTC_USDC',
    label: 'WBTC/USDC 0.05%',
    shortLabel: 'WBTC/USDC',
    isDual: false,
    baseCoin: 'BTC',
    desc: '步骤一高费率蓝筹单币池，单边 BTC 1:1 空单 + 下破 2h 零 IL 锁死',
  },
  WBTC_ETH: {
    pair: 'WBTC_ETH',
    label: 'WBTC/WETH 0.05%',
    shortLabel: 'WBTC/WETH',
    isDual: true,
    baseCoin: 'BTC',
    desc: '步骤二同向关联双蓝筹集中区间 (±4%~±5%) + BTC/ETH 双空单 1:1 对冲',
  },
};

function resolvePoolMeta(pair?: string) {
  const clean = (pair || 'ETH_USDC').trim().toUpperCase();
  if (clean === 'WBTC_USDC') return LP_POOL_META.WBTC_USDC;
  if (clean === 'WBTC_ETH' || clean === 'WBTC_WETH') return LP_POOL_META.WBTC_ETH;
  return LP_POOL_META.ETH_USDC;
}

const ACTION_META: Record<
  ActionName,
  {
    title: string;
    subtitle: string;
    confirmText: string;
    buttonLabel: string;
  }
> = {
  deploy: {
    title: '一键执行 · 建仓 / 追加投入',
    subtitle: '只需转入 USDC 即可全自动完成：自动维护 $5~$10 ETH Gas、按总资金自适应预留追保 USDC（$25~$250），其余资金按目标比例缺口优先建仓/补投、自适应对冲并启动 24h 守护。',
    confirmText: '确认执行一键建仓 / 追加资金（自动维护 ETH Gas + 自适应追保 USDC）并启动 24 小时守护机器人？',
    buttonLabel: '一键执行',
  },
  emergency: {
    title: '黑天鹅 / 极端行情一键避险',
    subtitle: '立即暂停守护机器人，以市场可成交滑点全平 Hyperliquid 全部空单、撤出 Uniswap V3 LP 并将全部代币换回安全 USDC，彻底清零敞口。',
    confirmText: '高危确认：将立即全平所有合约空单并撤出 LP 全部换回 USDC（同时暂停 24 小时机器人）！确定执行吗？',
    buttonLabel: '一键避险平仓',
  },
  restart: {
    title: '一键重新开始 · 清仓并重开',
    subtitle: '先安全撤出全部旧池并平掉旧空单，清空旧 NFT 与旧基线后，按当前钱包 + HL 总资金及最新市价（含已保存的主池配置）重新建仓开单并重启守护。',
    confirmText: '确认清空全部现有仓位并按当前总资产、最新市价与当前选择的交易对重新建仓开单吗？',
    buttonLabel: '一键重新开始',
  },
  full_deploy_restart: {
    title: '一键全面部署并重启 (LP_POOL_PAIR + 高收益杠铃)',
    subtitle: '写入最新 LP 主池、资金压缩比例、下破防线与杠铃突破参数，自动清仓旧头寸与旧基线，按新组合全量分配并启动 24 小时守护。',
    confirmText: '确认立即写入当前选择的 LP_POOL_PAIR 与杠铃策略参数、清空旧仓位与基线并完成全自动建仓与守护重启？',
    buttonLabel: '一键全面部署并重启',
  },
};

const BARBELL_COIN_OPTIONS: Array<{ coin: BarbellCoin; label: string; desc: string }> = [
  { coin: 'SOL', label: 'SOL', desc: '高弹性主流币 · 突破爆发力强' },
  { coin: 'BTC', label: 'BTC', desc: '趋势稳健 · 流动性最佳' },
  { coin: 'ETH', label: 'ETH', desc: '主流周期跟随' },
  { coin: 'PAXG', label: 'PAXG 黄金', desc: '避险大趋势 · 少极端插针' },
  { coin: 'HYPE', label: 'HYPE', desc: '生态高波趋势' },
];

const GRID_COIN_OPTIONS: Array<{ coin: string; label: string; desc: string }> = [
  { coin: 'ETH', label: 'ETH 稳健做市', desc: '主流首选 · 波动平滑 · 深度极佳 · 最适合稳步日结' },
  { coin: 'HYPE', label: 'HYPE 生态高波', desc: 'Hyperliquid 原生币 · 振幅大换手高 · 日成交频繁' },
  { coin: 'BTC', label: 'BTC 蓝筹之王', desc: '最低极端插针 · 强平距离最远 · 稳健低回撤' },
  { coin: 'SOL', label: 'SOL 高弹性', desc: '公链龙头 · 宽幅震荡 · 波动率充足' },
];

export function MonitorView({
  status,
  liveHl,
  loading,
  error,
  customHlAddress,
  onCustomHlAddressChange,
  onLookupHl,
  onRefresh,
  onLogout,
  actionTask,
  actionSubmitting,
  actionError,
  onClearActionError,
  onTriggerAction,
  onUpdateLpProfile,
  onFullDeployAndRestart,
  onDeployGrid,
  trendCoin,
  trendRange,
  marketTrend,
  trendLoading,
  trendError,
  onTrendCoinChange,
  onTrendRangeChange,
  onRefreshTrend,
  onDownloadDiagnostics,
  onDownloadLogPart,
}: MonitorViewProps) {
  const [addressError, setAddressError] = useState<string | null>(null);
  const [logFilter, setLogFilter] = useState<'all' | 'alerts'>('all');
  const [pendingConfirm, setPendingConfirm] = useState<ActionName | null>(null);
  const [downloadingDiag, setDownloadingDiag] = useState<boolean>(false);
  const [downloadingPart, setDownloadingPart] = useState<number | null>(null);
  const [showChunkPicker, setShowChunkPicker] = useState<boolean>(false);
  const [downloadNotice, setDownloadNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);

  const cfg = status?.config;
  const botState = status?.botState;
  const pnl = botState?.pnl;
  const uni = botState?.uniswap;
  const stablePool = botState?.stable_pool;
  const grid = botState?.grid;
  const isGridMode = botState?.strategy_mode === 'hl_grid' || cfg?.strategyMode === 'hl_grid';
  const gridCoin = grid?.coin || cfg?.gridConfig?.coin || 'ETH';
  const hlSummary = liveHl?.configured && !liveHl.error ? liveHl : null;

  const activePoolPair = (uni?.pair ?? botState?.lp_pool_pair ?? cfg?.lpPoolPair ?? 'ETH_USDC') as LpPoolPair;
  const activePoolMeta = resolvePoolMeta(activePoolPair);
  const configuredPoolPair = (cfg?.lpPoolPair ?? 'ETH_USDC') as LpPoolPair;
  const configuredPoolMeta = resolvePoolMeta(configuredPoolPair);
  const configuredEfficiency: LpEfficiencyMode = cfg?.lpCapitalEfficiency === 'high' ? 'high' : 'standard';
  const configuredDownOor = cfg?.downOorConfirmSeconds ?? 7200;
  const configuredBarbell = cfg?.barbellConfig ?? {
    enabled: false,
    allocPct: 20,
    coin: 'SOL' as BarbellCoin,
    leverage: 5,
    lookback: 20,
    stopAtr: 1.8,
    trailAtr: 2.2,
    maxLossPct: 35,
  };

  const [selectedPoolPair, setSelectedPoolPair] = useState<LpPoolPair>(configuredPoolPair);
  const [selectedEfficiency, setSelectedEfficiency] = useState<LpEfficiencyMode>(configuredEfficiency);
  const [selectedDownOorSec, setSelectedDownOorSec] = useState<number>(configuredDownOor);
  const [barbellEnabled, setBarbellEnabled] = useState<boolean>(configuredBarbell.enabled);
  const [barbellAllocPct, setBarbellAllocPct] = useState<number>(configuredBarbell.allocPct);
  const [barbellCoin, setBarbellCoin] = useState<BarbellCoin>(configuredBarbell.coin);
  const [barbellLeverage, setBarbellLeverage] = useState<number>(configuredBarbell.leverage);
  const [pendingFullDeploy, setPendingFullDeploy] = useState<boolean>(false);
  const [savingProfile, setSavingProfile] = useState<boolean>(false);
  const [profileNotice, setProfileNotice] = useState<{
    kind: 'ok' | 'warn' | 'err';
    text: string;
    requiresRestart?: boolean;
  } | null>(null);

  const [activeStrategyMode, setActiveStrategyMode] = useState<'lp_hedge' | 'hl_grid'>(
    isGridMode ? 'hl_grid' : 'lp_hedge',
  );
  const [selectedGridCoin, setSelectedGridCoin] = useState<string>(
    grid?.coin || cfg?.gridConfig?.coin || 'ETH',
  );
  const [selectedGridLevels, setSelectedGridLevels] = useState<number>(
    cfg?.gridConfig?.levels || 4,
  );
  const [selectedGridMaxLev, setSelectedGridMaxLev] = useState<number>(
    cfg?.gridConfig?.maxLeverage || 1.5,
  );
  const [selectedGridMaxDd, setSelectedGridMaxDd] = useState<number>(
    cfg?.gridConfig?.maxDrawdownPct || 6.0,
  );
  const [pendingDeployGrid, setPendingDeployGrid] = useState<boolean>(false);

  const handleConfirmDeployGrid = async () => {
    if (!onDeployGrid) return;
    setPendingDeployGrid(false);
    onClearActionError();
    try {
      await onDeployGrid({
        coin: selectedGridCoin,
        levels: selectedGridLevels,
        maxLeverage: selectedGridMaxLev,
        maxDrawdownPct: selectedGridMaxDd,
      });
    } catch {
      // error handled in App.tsx
    }
  };

  useEffect(() => {
    setSelectedPoolPair(configuredPoolPair);
    setSelectedEfficiency(configuredEfficiency);
    setSelectedDownOorSec(configuredDownOor);
    setBarbellEnabled(configuredBarbell.enabled);
    setBarbellAllocPct(configuredBarbell.allocPct);
    setBarbellCoin(configuredBarbell.coin);
    setBarbellLeverage(configuredBarbell.leverage);
  }, [
    configuredPoolPair,
    configuredEfficiency,
    configuredDownOor,
    configuredBarbell.enabled,
    configuredBarbell.allocPct,
    configuredBarbell.coin,
    configuredBarbell.leverage,
  ]);

  const syncedGridCoin = grid?.coin || cfg?.gridConfig?.coin || 'ETH';
  const syncedGridLevels = cfg?.gridConfig?.levels || 4;
  const syncedGridMaxLev = cfg?.gridConfig?.maxLeverage || 1.5;
  const syncedGridMaxDd = cfg?.gridConfig?.maxDrawdownPct || 6.0;

  useEffect(() => {
    setActiveStrategyMode(isGridMode ? 'hl_grid' : 'lp_hedge');
  }, [isGridMode]);

  useEffect(() => {
    setSelectedGridCoin(syncedGridCoin);
    setSelectedGridLevels(syncedGridLevels);
    setSelectedGridMaxLev(syncedGridMaxLev);
    setSelectedGridMaxDd(syncedGridMaxDd);
  }, [syncedGridCoin, syncedGridLevels, syncedGridMaxLev, syncedGridMaxDd]);

  const barbellState = botState?.barbell;
  const hlEquity = hlSummary?.accountValue ?? botState?.hyperliquid?.account_val ?? null;
  const hlEthLeg = hlSummary?.positions?.ETH ?? hlSummary?.ethPosition ?? null;
  const hlBtcLeg = hlSummary?.positions?.BTC ?? hlSummary?.btcPosition ?? null;
  const hlShortEth = hlEthLeg?.szi ?? botState?.hyperliquid?.positions?.ETH?.szi ?? botState?.hyperliquid?.eth_szi ?? null;
  const hlShortBtc = hlBtcLeg?.szi ?? botState?.hyperliquid?.positions?.BTC?.szi ?? botState?.hyperliquid?.btc_szi ?? null;
  const hlUnrealizedPnl =
    hlEthLeg || hlBtcLeg
      ? (hlEthLeg?.unrealizedPnl ?? 0) + (hlBtcLeg?.unrealizedPnl ?? 0) + (hlSummary?.barbellCoin && hlSummary.barbellCoin !== 'ETH' && hlSummary.barbellCoin !== 'BTC' ? (hlSummary.barbellPosition?.unrealizedPnl ?? 0) : 0)
      : (botState?.hyperliquid?.unrealized_pnl ?? pnl?.hl_unrealized_pnl_usd ?? null);

  const lpValUsd = uni?.lp_value_usd ?? null;
  const stableValUsd = stablePool?.value_usd ?? (stablePool?.amount0 !== undefined && stablePool?.amount1 !== undefined ? stablePool.amount0 + stablePool.amount1 : null);
  const deltaUsd = botState?.delta?.delta_usd ?? null;
  const deltaEth = botState?.delta?.delta_eth ?? null;
  const deltaBtc = botState?.delta?.delta_btc ?? null;

  const totalPortfolioUsd =
    pnl?.total_portfolio_usd ??
    (hlEquity !== null || lpValUsd !== null || stableValUsd !== null
      ? (hlEquity ?? 0) + (lpValUsd ?? 0) + (stableValUsd ?? 0)
      : null);

  const baselineCap = pnl?.initial_capital_usd || cfg?.initialCapitalUsd || null;
  const netPnlUsd =
    pnl?.net_pnl_usd ??
    (totalPortfolioUsd !== null && baselineCap ? totalPortfolioUsd - baselineCap : null);
  const netPnlPct =
    pnl?.net_pnl_pct ??
    (netPnlUsd !== null && baselineCap && baselineCap > 0 ? (netPnlUsd / baselineCap) * 100 : null);

  const filteredLogs = useMemo(() => {
    const raw = reverseLogsForDisplay(status?.logs || []);
    if (logFilter === 'all') return raw;
    return raw.filter((line) => /\[WARNING\]|\[ERROR\]|❌|⚠️|🚨|🛑/.test(line));
  }, [status?.logs, logFilter]);

  const handleRunDiagnosticDownload = async () => {
    setDownloadingDiag(true);
    setDownloadNotice(null);
    try {
      const result = await onDownloadDiagnostics();
      const kb = (result.sizeBytes / 1024).toFixed(1);
      setDownloadNotice({
        kind: 'ok',
        text: `已导出 ${result.filename}（${kb} KB，含脱敏配置 / 实时仓位 / 全量关键事件摘要 / 最新原始日志，可直接发给 AI 分析）`,
      });
    } catch (err) {
      setDownloadNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : '导出诊断包失败',
      });
    } finally {
      setDownloadingDiag(false);
    }
  };

  const handleRunLogPartDownload = async (part: number) => {
    setDownloadingPart(part);
    setDownloadNotice(null);
    try {
      const result = await onDownloadLogPart(part);
      const kb = (result.sizeBytes / 1024).toFixed(1);
      setDownloadNotice({
        kind: 'ok',
        text: `已导出日志分片 ${result.filename}（${kb} KB，≤ 40 KB 安全长度，可直接发给 AI）`,
      });
    } catch (err) {
      setDownloadNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : `导出日志分片 #${part} 失败`,
      });
    } finally {
      setDownloadingPart(null);
    }
  };

  const handleAddressSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = customHlAddress.trim();
    if (!/^0x[a-fA-F0-9]{40}$/.test(trimmed)) {
      setAddressError('请输入正确的 42 位 0x 钱包地址（例如 0x...）');
      return;
    }
    setAddressError(null);
    onLookupHl(trimmed);
  };

  const handleConfirmExecute = async () => {
    if (!pendingConfirm) return;
    const action = pendingConfirm;
    setPendingConfirm(null);
    await onTriggerAction(action);
  };

  const buildCurrentProfilePayload = (): LpProfileUpdatePayload => ({
    poolPair: selectedPoolPair,
    efficiencyMode: selectedEfficiency,
    downOorConfirmSeconds: selectedDownOorSec,
    barbellEnabled,
    barbellAllocPct,
    barbellCoin,
    barbellLeverage,
  });

  const handleSaveLpProfile = async () => {
    if (!onUpdateLpProfile) return;
    setSavingProfile(true);
    setProfileNotice(null);
    try {
      const res = await onUpdateLpProfile(buildCurrentProfilePayload());
      setProfileNotice({
        kind: res.requiresRestart ? 'warn' : 'ok',
        text: res.message,
        requiresRestart: res.requiresRestart,
      });
    } catch (err) {
      setProfileNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : '保存 LP 与杠铃策略配置失败',
      });
    } finally {
      setSavingProfile(false);
    }
  };

  const handleConfirmFullDeploy = async () => {
    if (!onFullDeployAndRestart) return;
    setPendingFullDeploy(false);
    setProfileNotice(null);
    onClearActionError();
    try {
      await onFullDeployAndRestart(buildCurrentProfilePayload());
      setProfileNotice({
        kind: 'ok',
        text: '已原子写入配置并启动一键全面部署与重启流水线，请观察下方实时执行终端。',
      });
    } catch (err) {
      setProfileNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : '启动一键全面部署并重启失败',
      });
    }
  };

  const combinedPreview = computeCombinedStrategyAllocation({
    poolPair: selectedPoolPair,
    efficiencyMode: selectedEfficiency,
    barbellEnabled,
    barbellAllocPct,
  });

  const profileHasUnsavedChanges =
    selectedPoolPair !== configuredPoolPair ||
    selectedEfficiency !== configuredEfficiency ||
    selectedDownOorSec !== configuredDownOor ||
    barbellEnabled !== configuredBarbell.enabled ||
    barbellAllocPct !== configuredBarbell.allocPct ||
    barbellCoin !== configuredBarbell.coin ||
    barbellLeverage !== configuredBarbell.leverage;

  const isTaskRunning = actionTask?.status === 'running' || actionSubmitting;

  const readinessItems = cfg
    ? [
        {
          label: '.env 访问密码 (DASHBOARD_PASSWORD)',
          ok: Boolean(cfg.hasDashboardPassword),
          detail: cfg.hasDashboardPassword ? '已在 .env 中维护访问密码' : '当前使用首次初始化密码（建议写入 .env）',
        },
        {
          label: 'Arbitrum One RPC',
          ok: cfg.rpcConfigured && !cfg.rpcIsEthMainnetError,
          detail: cfg.rpcIsEthMainnetError
            ? '错误：填成了 eth-mainnet，必须改为 Arbitrum One RPC'
            : cfg.rpcConfigured
              ? '已配置 Arbitrum 节点'
              : '待配置 ARBITRUM_RPC_URL',
        },
        {
          label: '统一策略私钥 (ARBITRUM_PRIVATE_KEY)',
          ok: cfg.hasArbPrivateKey,
          detail: cfg.hasArbPrivateKey ? '已配置（链上建仓与 HL 同钱包签名就绪）' : '待填入 ARBITRUM_PRIVATE_KEY',
        },
        {
          label: 'Hyperliquid 账户与签名',
          ok: cfg.hasHlMainAddress && cfg.hasHlAgentKey,
          detail: cfg.unifiedKeyMode
            ? cfg.hlMainAddress
              ? `单私钥模式 · ${cfg.hlMainAddress}`
              : '单私钥模式（运行 allocate.py/bot.py 后自动绑定地址）'
            : cfg.hlMainAddress
              ? `${cfg.hlMainAddress}${cfg.hasExplicitAgentKey ? ' · 代理密钥' : ''}`
              : '待配置 HL_MAIN_ADDRESS',
        },
        {
          label: isGridMode ? '当前活跃策略模块' : 'Uniswap V3 LP NFT ID',
          ok: isGridMode ? Boolean(grid || cfg?.hasHlMainAddress) : Boolean(cfg.ethUsdcNftId && cfg.ethUsdcNftId !== '0'),
          detail: isGridMode
            ? `Hyperliquid 纯 Maker 动态网格 (${gridCoin}) · 挂买 ${grid?.open_buy_orders ?? 0} / 挂卖 ${grid?.open_sell_orders ?? 0}`
            : cfg.ethUsdcNftId
              ? `${activePoolMeta.label} #${cfg.ethUsdcNftId}${cfg.usdcUsdtNftId ? ` · 稳定池 #${cfg.usdcUsdtNftId}` : ''}${configuredPoolPair !== activePoolPair ? ` (已切配置为 ${configuredPoolMeta.label}，待重建)` : ''}`
              : `待建仓或已避险空仓 (目标主池 ${configuredPoolMeta.label})`,
        },
        {
          label: '无人值守全自动护盘',
          ok: isGridMode ? true : Boolean(cfg.autoRecenter ?? true) && Boolean(cfg.autoBlackSwanExit ?? true),
          detail: (() => {
            if (isGridMode) {
              const levCap = grid?.max_leverage ?? cfg?.gridConfig?.maxLeverage ?? 1.5;
              const ddCap = grid?.max_drawdown_pct ?? cfg?.gridConfig?.maxDrawdownPct ?? 6.0;
              const stepStr = grid ? `${grid.buy_step_pct.toFixed(2)}%/${grid.sell_step_pct.toFixed(2)}%` : (cfg?.gridConfig?.stepPctCfg || 'auto');
              return `纯ALO免滑点 · 格距 ${stepStr} · 硬杠杆上限 ${levCap}x · 峰值回撤硬止损 -${ddCap}% · 急涨急跌刹车`;
            }
            const prof = (cfg.ethRangeProfile || 'turbo').toLowerCase();
            const rangeMode =
              activePoolMeta.isDual && (cfg.ethRangePct || 'auto').toLowerCase() === 'auto'
                ? '双蓝筹汇率自适应 ±4%~±8.5%'
                : (cfg.ethRangePct || 'auto').toLowerCase() === 'auto'
                  ? prof === 'conservative'
                    ? '自适应 ±12%~±20%(保守)'
                    : prof === 'yield'
                      ? '自适应 ±6%~±14%(均衡)'
                      : '自适应 ±5%~±7%(极速·风暴±10%护盾)'
                  : `固定 ±${Number(((Number(cfg.ethRangePct) || 0.06) * 100).toFixed(1))}%`;
            const confirmMins = Math.max(1, Math.round((cfg.outOfRangeConfirmSeconds ?? 600) / 60));
            const downConfirmMins = Math.max(1, Math.round((cfg.downOorConfirmSeconds ?? 7200) / 60));
            const rescuePct = Math.round((cfg.autoMarginRescueRatio ?? 0.68) * 100);
            const exitPct = Math.round((cfg.autoMarginEmergencyRatio ?? 0.78) * 100);
            const effConfirmSec = botState?.automation?.effective_oor_confirm_sec ?? cfg.outOfRangeConfirmSeconds ?? 600;
            const oorSec = botState?.automation?.out_of_range_seconds ?? 0;
            const oorInfo = oorSec > 0 ? ` · 已出圈 ${oorSec}s/${effConfirmSec}s` : '';
            const downLockInfo = !activePoolMeta.isDual
              ? ` · 下破零IL锁死 ${downConfirmMins}分${botState?.automation?.downside_lock_hold ? '(护持中)' : ''}`
              : '';
            const compMin = botState?.automation?.auto_compound_min_usd ?? cfg.autoCompoundMinUsd ?? 8;
            const compInfo = (cfg.autoCompound ?? true) ? ` · 满$${compMin}复投` : '';
            const sweepInfo = (cfg.autoSweepIdle ?? true) ? ' · 零钱归集' : '';
            const adaptInfo = (cfg.autoCapitalAdapt ?? true) ? ' · 本金/比例热适应' : '';
            const effTag =
              (botState?.automation?.lp_capital_efficiency || configuredEfficiency) === 'high'
                ? '压缩提效(3.6x熔断)'
                : '标准稳健';
            const shockInfo = botState?.automation?.shock_hold ? ' · 剧烈冲击已冻结重开(保本模式)' : '';
            return `${rangeMode} · ${effTag}${compInfo}${sweepInfo}${adaptInfo} · 上破${confirmMins}分重开${downLockInfo} · 追保${rescuePct}%/撤离${exitPct}%${oorInfo}${shockInfo}`;
          })(),
        },
      ]
    : [];

  return (
    <div className="space-y-8">
      {/* 顶部标题与状态概要 */}
      <div id="overview" className="scroll-mt-20 flex flex-col sm:flex-row sm:items-end justify-between gap-4 border-b border-slate-800 pb-6">
        <div>
          <p className="text-xs text-slate-400">
            {cfg ? (cfg.dryRun ? '运行模式：模拟演练 (DRY_RUN=true)' : '运行模式：实盘交易 (DRY_RUN=false)') : '等待读取服务器配置'}
            {botState?.guard_status ? ` · 风控状态：${botState.guard_status}` : ''}
            {botState?.trades_24h !== undefined ? ` · 24h 调仓 ${botState.trades_24h} 次` : ''}
          </p>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-50 mt-1">
            对冲监控与实时盈亏看板
          </h1>
        </div>
        <div className="flex items-center gap-2 self-start sm:self-auto">
          <button
            type="button"
            onClick={onLogout}
            className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-sm font-medium transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0"
          >
            <Lock className="h-3.5 w-3.5" />
            锁定退出
          </button>
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-sm font-semibold transition-colors inline-flex items-center gap-2 whitespace-nowrap shrink-0 disabled:opacity-50"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            {loading ? '同步中...' : '同步最新数据'}
          </button>
        </div>
      </div>

      {/* 高优先级告警 */}
      {cfg?.rpcIsEthMainnetError && (
        <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 flex items-start gap-3">
          <AlertTriangle className="h-5 w-5 text-rose-400 shrink-0 mt-0.5" />
          <div className="text-sm text-rose-100 space-y-1">
            <p className="font-semibold">检测到 .env 中的 ARBITRUM_RPC_URL 填写了 eth-mainnet（以太坊主网）</p>
            <p className="text-xs text-rose-200/80">
              本系统所有 Uniswap V3 池子运行在 Arbitrum One (chainId=42161)。请将 Alchemy 链接中的 eth-mainnet 改为 arb-mainnet，或使用 https://arb1.arbitrum.io/rpc。
            </p>
          </div>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-amber-500/40 bg-amber-950/30 p-4 text-sm text-amber-100 flex items-center justify-between gap-4">
          <span>状态接口提示：{error}</span>
          <button
            type="button"
            onClick={onRefresh}
            className="px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950 text-xs font-semibold whitespace-nowrap shrink-0"
          >
            重试
          </button>
        </div>
      )}

      {/* 4 格核心总览与盈亏卡片 */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="text-xs text-slate-400">组合总资产估值</div>
          <div className="text-2xl font-bold text-slate-50 font-mono tabular-nums mt-2">
            {totalPortfolioUsd !== null ? `$${totalPortfolioUsd.toFixed(2)}` : '--'}
          </div>
          <div className="text-xs text-slate-400 font-mono tabular-nums mt-2">
            {baselineCap ? `初始本金 $${baselineCap.toFixed(2)}` : '待建仓后记录初始本金'}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="text-xs text-slate-400">实时净盈亏 (含待领手续费)</div>
          <div
            className={`text-2xl font-bold font-mono tabular-nums mt-2 ${
              netPnlUsd === null ? 'text-slate-50' : netPnlUsd >= 0 ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            {netPnlUsd !== null ? `${netPnlUsd >= 0 ? '+' : ''}$${netPnlUsd.toFixed(2)}` : '--'}
          </div>
          <div className="text-xs text-slate-400 font-mono tabular-nums mt-2">
            {netPnlPct !== null
              ? `收益率 ${netPnlPct >= 0 ? '+' : ''}${netPnlPct.toFixed(2)}% · 未领费 $${(pnl?.total_unclaimed_fees_usd ?? 0).toFixed(2)}`
              : '等待 bot.py 写入实时盈亏'}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="text-xs text-slate-400">
            {isGridMode
              ? `动态网格 24h 已实现 (${gridCoin})`
              : (cfg?.allocPcts.stable ?? 0) <= 0 && !stablePool?.nft_id
                ? `Uniswap V3 持仓 (${activePoolMeta.label})`
                : `Uniswap V3 持仓 (${activePoolMeta.shortLabel} + 稳健池)`}
          </div>
          <div
            className={`text-2xl font-bold font-mono tabular-nums mt-2 ${
              isGridMode
                ? (grid?.realized_pnl_24h_usd ?? 0) >= 0
                  ? 'text-emerald-400'
                  : 'text-rose-400'
                : 'text-slate-50'
            }`}
          >
            {isGridMode
              ? grid
                ? `${grid.realized_pnl_24h_usd >= 0 ? '+' : ''}$${grid.realized_pnl_24h_usd.toFixed(2)}`
                : '--'
              : lpValUsd !== null || stableValUsd !== null
                ? `$${((lpValUsd ?? 0) + (stableValUsd ?? 0)).toFixed(2)}`
                : '--'}
          </div>
          <div className="text-xs text-slate-400 font-mono tabular-nums mt-2">
            {isGridMode
              ? grid
                ? `成交 ${grid.fills_24h} 笔 · 挂买 ${grid.open_buy_orders} / 挂卖 ${grid.open_sell_orders} · 趋势 ${grid.trend_bias}`
                : '等待网格状态写入'
              : uni
                ? `${
                    activePoolMeta.isDual
                      ? `${(uni.btc_amt ?? 0).toFixed(5)} BTC + ${uni.eth_amt.toFixed(4)} ETH`
                      : activePoolMeta.baseCoin === 'BTC'
                        ? `${(uni.btc_amt ?? 0).toFixed(5)} BTC + ${uni.usdc_amt.toFixed(2)} USDC`
                        : `${uni.eth_amt.toFixed(4)} ETH + ${uni.usdc_amt.toFixed(2)} USDC`
                  } · ${
                    uni.in_range
                      ? '区间内'
                      : botState?.automation?.downside_lock_hold
                        ? `下破零IL锁死护持 (${botState.automation.out_of_range_seconds ?? 0}s/${Math.round((botState.automation.effective_oor_confirm_sec ?? 7200) / 60)}m)`
                        : '已出圈'
                  }`
                : '当前无活跃 LP 持仓'}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="text-xs text-slate-400">
            {isGridMode
              ? `Hyperliquid 净值与 ${gridCoin} 净持仓`
              : activePoolMeta.isDual
                ? 'Hyperliquid 净值与 BTC+ETH 双空单'
                : activePoolMeta.baseCoin === 'BTC'
                  ? 'Hyperliquid 净值与 BTC 空单'
                  : 'Hyperliquid 净值与 ETH 空单'}
          </div>
          <div className="text-2xl font-bold text-slate-50 font-mono tabular-nums mt-2">
            {hlEquity !== null ? `$${hlEquity.toFixed(2)}` : '--'}
          </div>
          <div className="text-xs text-slate-400 font-mono tabular-nums mt-2">
            {isGridMode
              ? hlShortEth !== null
                ? `持仓 ${hlShortEth.toFixed(4)} ${gridCoin} · 浮盈 ${hlUnrealizedPnl !== null ? `${hlUnrealizedPnl >= 0 ? '+' : ''}$${hlUnrealizedPnl.toFixed(2)}` : '--'}`
                : '等待 Hyperliquid 账户数据'
              : hlShortEth !== null || hlShortBtc !== null
                ? `${
                    activePoolMeta.isDual
                      ? `空单 ${(hlShortBtc ?? 0).toFixed(5)} BTC / ${(hlShortEth ?? 0).toFixed(4)} ETH`
                      : activePoolMeta.baseCoin === 'BTC'
                        ? `空单 ${(hlShortBtc ?? 0).toFixed(5)} BTC`
                        : `空单 ${(hlShortEth ?? 0).toFixed(4)} ETH`
                  } · 浮盈 ${hlUnrealizedPnl !== null ? `${hlUnrealizedPnl >= 0 ? '+' : ''}$${hlUnrealizedPnl.toFixed(2)}` : '--'}`
                : '等待 Hyperliquid 账户数据'}
          </div>
        </div>
      </div>

      {/* 动态波动网格专享实时监控面板 */}
      {isGridMode && grid && (
        <section
          aria-label="纯 Maker 动态波动网格监控"
          className="rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-5"
        >
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-800">
            <div>
              <h2 className="text-base font-semibold text-slate-100">
                {grid.coin} 纯 Maker 动态波动网格 · 7 层降损风控监控
              </h2>
              <p className="text-xs text-slate-400 mt-1">
                {grid.status_note || '全 ALO 盘口后方被动挂单，零链上 Gas 磨损'} · 年化波动率 {grid.annual_vol_pct.toFixed(0)}% · 4h ATR {grid.atr_4h_pct.toFixed(2)}%
              </p>
            </div>
            <span className="text-xs font-mono tabular-nums text-emerald-400">
              锚点 ${grid.anchor_px.toFixed(2)} · 区间 [${grid.band_lower.toFixed(1)}, ${grid.band_upper.toFixed(1)}]
            </span>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono tabular-nums text-xs">
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">自适应非对称格距</div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                买 {grid.buy_step_pct.toFixed(2)}% / 卖 {grid.sell_step_pct.toFixed(2)}%
              </div>
              <div className="text-slate-500 mt-0.5">趋势模式：{grid.trend_bias}</div>
            </div>
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">峰值回撤硬止损防线</div>
              <div className={`text-sm font-semibold mt-1 ${grid.drawdown_pct >= grid.max_drawdown_pct * 0.7 ? 'text-rose-400' : 'text-emerald-400'}`}>
                -{grid.drawdown_pct.toFixed(2)}% / 上限 -{grid.max_drawdown_pct.toFixed(1)}%
              </div>
              <div className="text-slate-500 mt-0.5">净值峰值 ${grid.peak_equity_usd.toFixed(2)}</div>
            </div>
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">硬杠杆封顶保护</div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                {(botState?.hyperliquid?.notional_leverage ?? 0).toFixed(2)}x / 上限 {grid.max_leverage.toFixed(1)}x
              </div>
              <div className="text-slate-500 mt-0.5">
                强平距离 {botState?.hyperliquid?.liq_distance_pct !== null && botState?.hyperliquid?.liq_distance_pct !== undefined ? `${botState.hyperliquid.liq_distance_pct.toFixed(1)}%` : '安全无近强平'}
              </div>
            </div>
            <div>
              <div className="text-slate-400 font-sans">24h 网格累计战果</div>
              <div className="text-sm font-semibold text-emerald-400 mt-1">
                {grid.fills_24h} 笔 · {grid.realized_pnl_24h_usd >= 0 ? '+' : ''}${grid.realized_pnl_24h_usd.toFixed(2)}
              </div>
              <div className="text-slate-500 mt-0.5">Maker 费 ${grid.maker_fees_24h_usd.toFixed(3)}</div>
            </div>
          </div>

          {Array.isArray(grid.orders) && grid.orders.length > 0 && (
            <div className="overflow-x-auto pt-2 border-t border-slate-800/80">
              <table className="w-full text-xs text-left font-mono tabular-nums">
                <thead>
                  <tr className="text-slate-400 border-b border-slate-800">
                    <th className="py-2 pr-4 font-sans">挂单方向 (ALO Maker)</th>
                    <th className="py-2 pr-4">挂单价 (USD)</th>
                    <th className="py-2 pr-4">数量 ({grid.coin})</th>
                    <th className="py-2 text-right">名义价值</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800/60">
                  {grid.orders
                    .slice()
                    .sort((a, b) => b.px - a.px)
                    .map((ord, idx) => (
                      <tr key={`${ord.side}-${ord.px}-${idx}`}>
                        <td className={`py-1.5 pr-4 font-sans ${ord.side === 'B' ? 'text-emerald-400' : 'text-rose-400'}`}>
                          {ord.side === 'B' ? '低吸买单 (Bid)' : '高抛卖单 (Ask)'}
                        </td>
                        <td className="py-1.5 pr-4 text-slate-200">${ord.px.toFixed(2)}</td>
                        <td className="py-1.5 pr-4 text-slate-300">{ord.sz.toFixed(4)}</td>
                        <td className="py-1.5 text-right text-slate-300">${(ord.px * ord.sz).toFixed(2)}</td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {/* 高收益杠铃策略实时监控面板（80% 现金牛 + 20% 逐仓趋势突破） */}
      {!isGridMode &&
        (barbellState?.enabled ||
          cfg?.barbellConfig?.enabled ||
          (barbellState && Math.abs(barbellState.szi ?? 0) > 0)) && (
          <section
            aria-label="高收益杠铃突破监控"
            className="rounded-xl border border-amber-500/30 bg-slate-900 p-6 space-y-4"
          >
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-800">
              <div>
                <h2 className="text-base font-semibold text-amber-300 flex items-center gap-2">
                  <Zap className="h-4 w-4 shrink-0" />
                  高收益杠铃侧 · {barbellState?.coin || configuredBarbell.coin} 逐仓 {barbellState?.leverage || configuredBarbell.leverage}x 趋势突破引擎
                </h2>
                <p className="text-xs text-slate-400 mt-1">
                  {barbellState?.status_note ||
                    `独立逐仓预算封顶（占总资金 ${barbellState?.alloc_pct ?? configuredBarbell.allocPct}%），4h Donchian + EMA 顺势突破，永不牵连现金牛 LP 仓位。`}
                </p>
              </div>
              <span className="text-xs font-mono tabular-nums text-amber-300">
                预算 ${(barbellState?.budget_usd ?? 0).toFixed(2)} · 配比 {barbellState?.alloc_pct ?? configuredBarbell.allocPct}% · 止损上限 -
                {configuredBarbell.maxLossPct}% 预算
              </span>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono tabular-nums text-xs">
              <div className="border-r border-slate-800 pr-3">
                <div className="text-slate-400 font-sans">当前突破持仓</div>
                <div className="text-sm font-semibold text-slate-100 mt-1">
                  {barbellState && Math.abs(barbellState.szi) > 0
                    ? `${barbellState.szi > 0 ? '做多 LONG' : '做空 SHORT'} ${Math.abs(barbellState.szi).toFixed(4)} ${barbellState.coin}`
                    : '空仓监听突破中'}
                </div>
                <div className="text-slate-500 mt-0.5">
                  {barbellState && Math.abs(barbellState.szi) > 0
                    ? `开仓 $${barbellState.entry_px.toFixed(2)} · 现价 $${barbellState.mark_px.toFixed(2)}`
                    : barbellState?.mark_px
                      ? `现价 $${barbellState.mark_px.toFixed(2)}`
                      : '等待下轮 4h 扫描'}
                </div>
              </div>

              <div className="border-r border-slate-800 pr-3">
                <div className="text-slate-400 font-sans">4h Donchian + EMA 信号</div>
                <div className="text-sm font-semibold text-slate-100 mt-1">
                  {barbellState?.donchian_low && barbellState?.donchian_high
                    ? `[${barbellState.donchian_low.toFixed(2)}, ${barbellState.donchian_high.toFixed(2)}]`
                    : '--'}
                </div>
                <div className="text-slate-500 mt-0.5">
                  趋势偏置：{barbellState?.trend_bias || 'NEUTRAL'} · ATR ${(barbellState?.atr ?? 0).toFixed(2)}
                </div>
              </div>

              <div className="border-r border-slate-800 pr-3">
                <div className="text-slate-400 font-sans">移动跟踪止损 / 冷却</div>
                <div className="text-sm font-semibold text-slate-100 mt-1">
                  {barbellState?.stop_px && barbellState.stop_px > 0 ? `$${barbellState.stop_px.toFixed(2)}` : '待触发建仓'}
                </div>
                <div className="text-slate-500 mt-0.5">
                  {(barbellState?.cooldown_remaining_sec ?? 0) > 0
                    ? `冷却中 剩 ${Math.ceil((barbellState?.cooldown_remaining_sec ?? 0) / 60)} 分钟`
                    : '突破无冷却阻断'}
                </div>
              </div>

              <div>
                <div className="text-slate-400 font-sans">杠铃侧实时浮盈</div>
                <div
                  className={`text-sm font-semibold mt-1 ${
                    (barbellState?.unrealized_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
                  }`}
                >
                  {barbellState
                    ? `${barbellState.unrealized_pnl >= 0 ? '+' : ''}$${barbellState.unrealized_pnl.toFixed(2)}`
                    : '--'}
                </div>
                <div className="text-slate-500 mt-0.5">
                  {barbellState?.liquidation_px ? `强平价 $${barbellState.liquidation_px.toFixed(2)}` : '逐仓独立隔离保证金'}
                </div>
              </div>
            </div>
          </section>
        )}

      {/* 一键策略调度与极端行情控制面板 */}
      <section id="actions" className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-800">
          <div>
            <h2 className="text-base font-semibold text-slate-100">一键调度与极端行情应急控制</h2>
            <p className="text-xs text-slate-400 mt-1">
              {cfg?.dryRun
                ? '当前为模拟演练模式 (DRY_RUN=true)，点击执行仅在日志中推演，不会扣费或移动真实资金。'
                : '当前为实盘真实资金模式 (DRY_RUN=false)，以下操作将真实调用 Arbitrum 链上合约与 Hyperliquid 交易接口。'}
            </p>
          </div>
          <span className="text-xs font-mono text-slate-400">
            {isTaskRunning ? '后台指令执行中...' : '全流程单线程防误触锁就绪'}
          </span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
          <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <h3 className="text-sm font-semibold text-emerald-400">{ACTION_META.deploy.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{ACTION_META.deploy.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('deploy');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              {ACTION_META.deploy.buttonLabel}
            </button>
          </div>

          <div className="rounded-lg border border-rose-500/30 bg-slate-950 p-4 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <h3 className="text-sm font-semibold text-rose-400">{ACTION_META.emergency.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{ACTION_META.emergency.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('emergency');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap disabled:opacity-50"
            >
              <ShieldAlert className="h-4 w-4" />
              {ACTION_META.emergency.buttonLabel}
            </button>
          </div>

          <div className="rounded-lg border border-amber-500/30 bg-slate-950 p-4 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <h3 className="text-sm font-semibold text-amber-400">{ACTION_META.restart.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{ACTION_META.restart.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('restart');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap disabled:opacity-50"
            >
              <RotateCcw className="h-4 w-4" />
              {ACTION_META.restart.buttonLabel}
            </button>
          </div>
        </div>

        {/* LP_POOL_PAIR 与高收益杠铃策略统一配置 & 一键全面部署重启面板 */}
        {(onUpdateLpProfile || onFullDeployAndRestart || onDeployGrid) && (
          <div className="rounded-lg border border-slate-800 bg-slate-950/90 p-5 space-y-5">
            <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-3 border-b border-slate-800/80">
              <div className="flex items-start gap-2.5">
                <SlidersHorizontal className="h-4 w-4 text-emerald-400 shrink-0 mt-0.5" />
                <div>
                  <h3 className="text-sm font-semibold text-slate-100">
                    全自动策略调度与一键部署中心
                  </h3>
                  <p className="text-xs text-slate-400 mt-0.5">
                    当前实盘策略：{' '}
                    <span className="text-emerald-400 font-mono font-medium">
                      {isGridMode
                        ? `Hyperliquid 纯 Maker 动态网格 (${gridCoin})`
                        : `${configuredPoolMeta.label} · ${configuredEfficiency === 'high' ? '压缩提效' : '标准稳健'}`}
                    </span>
                  </p>
                </div>
              </div>

              {/* 顶部两模式切换 Tab */}
              <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900/90 p-1 self-start lg:self-auto">
                <button
                  type="button"
                  onClick={() => {
                    setActiveStrategyMode('lp_hedge');
                    setProfileNotice(null);
                  }}
                  className={`px-3 py-1.5 rounded-md text-xs transition-colors ${
                    activeStrategyMode === 'lp_hedge'
                      ? 'bg-emerald-500 text-slate-950 font-semibold shadow-sm'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  对冲做市现金牛 (Uniswap V3 + HL)
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setActiveStrategyMode('hl_grid');
                    setProfileNotice(null);
                  }}
                  className={`px-3 py-1.5 rounded-md text-xs transition-colors inline-flex items-center gap-1.5 ${
                    activeStrategyMode === 'hl_grid'
                      ? 'bg-emerald-500 text-slate-950 font-semibold shadow-sm'
                      : 'text-slate-400 hover:text-slate-200'
                  }`}
                >
                  <Zap className="h-3 w-3" />
                  🔥 纯 Maker 动态网格 (日结现金)
                </button>
              </div>
            </div>

            {activeStrategyMode === 'hl_grid' ? (
              /* ================= 纯 Maker 动态网格控制区 ================= */
              <div className="space-y-4">
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 px-3.5 py-2.5 text-xs text-emerald-200 leading-relaxed flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <span>
                    💡 <b>方向 1：纯 Maker 动态网格特点</b>：资金 100% 在 Hyperliquid 挂限价单（ALO），<b>0 链上 Gas、0 换币滑点</b>，每成交一格利润直接实时到账可用 USDC；内置 7 层防损状态机（6% 峰值回撤硬止损、1.5x 杠杆封顶、EMA 趋势防飞刀与急涨急跌刹车）。
                  </span>
                  {onDeployGrid && (
                    <button
                      type="button"
                      disabled={isTaskRunning}
                      onClick={() => {
                        onClearActionError();
                        setPendingDeployGrid(true);
                      }}
                      className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold transition-colors inline-flex items-center gap-1.5 whitespace-nowrap self-start sm:self-auto disabled:opacity-50 shrink-0"
                    >
                      <Zap className="h-3.5 w-3.5" />
                      一键切换并启动动态网格
                    </button>
                  )}
                </div>

                {/* 资金分配模型预览 */}
                <div className="rounded-lg border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                  <span className="text-slate-300 font-medium">网格资金分层架构预览：</span>
                  <span className="font-mono tabular-nums text-emerald-300">
                    总资产 ≈ ${totalPortfolioUsd !== null ? totalPortfolioUsd.toFixed(0) : '1550'} → 32% (~${totalPortfolioUsd !== null ? (totalPortfolioUsd * 0.32).toFixed(0) : '495'}) Arbitrum 链上冷备安全垫 + 68% (~${totalPortfolioUsd !== null ? (totalPortfolioUsd * 0.68).toFixed(0) : '1055'}) Hyperliquid 动态挂单池 (每单 ~$110~$150)
                  </span>
                </div>

                {/* 参数选配 */}
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
                  {/* 标的币选择 */}
                  <div className="lg:col-span-6 space-y-2">
                    <div className="text-xs font-medium text-slate-300">1. 做市标的币种 (GRID_COIN)</div>
                    <div className="grid grid-cols-2 gap-2">
                      {GRID_COIN_OPTIONS.map((opt) => (
                        <button
                          key={opt.coin}
                          type="button"
                          onClick={() => setSelectedGridCoin(opt.coin)}
                          className={`text-left rounded-lg border px-3 py-2.5 transition-colors ${
                            selectedGridCoin === opt.coin
                              ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                              : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                          }`}
                        >
                          <div className="text-xs font-semibold font-mono">{opt.label}</div>
                          <div className="text-[11px] text-slate-400 mt-0.5 leading-snug">{opt.desc}</div>
                        </button>
                      ))}
                    </div>
                  </div>

                  {/* 网格参数 */}
                  <div className="lg:col-span-6 space-y-2">
                    <div className="text-xs font-medium text-slate-300">2. 动态风控参数配置</div>
                    <div className="grid grid-cols-3 gap-2">
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5">
                        <div className="text-[11px] text-slate-400">单边挂单档位</div>
                        <div className="text-xs font-bold font-mono text-slate-100 mt-1">{selectedGridLevels} 档 (共 {selectedGridLevels * 2} 档)</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">自适应 0.6%~2.2% 格距</div>
                      </div>
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5">
                        <div className="text-[11px] text-slate-400">硬杠杆上限</div>
                        <div className="text-xs font-bold font-mono text-emerald-400 mt-1">{selectedGridMaxLev}x 全仓</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">强平线距离 &gt; 60%</div>
                      </div>
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5">
                        <div className="text-[11px] text-slate-400">峰值回撤硬止损</div>
                        <div className="text-xs font-bold font-mono text-rose-400 mt-1">-{selectedGridMaxDd}%</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">触及自动全平认小损</div>
                      </div>
                    </div>
                    <div className="text-[11px] text-slate-400 bg-slate-900/50 rounded-lg p-2.5 border border-slate-800/80 leading-relaxed">
                      🛡️ <b>全自动无人值守保障</b>：挂单严格位于盘口后方（Pure-Maker ALO），随市价推进自动跨档推进中心档位并挂出 +1 格止盈单；急涨急跌（30m &ge; 5.5%）自动刹车冻结逆向加仓。
                    </div>
                  </div>
                </div>

                {/* 网格二次确认弹窗 */}
                {pendingDeployGrid && (
                  <div
                    role="region"
                    aria-label="一键切换并启动纯 Maker 网格确认"
                    className="rounded-lg border border-emerald-500/50 bg-emerald-950/40 p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-4"
                  >
                    <div className="space-y-1">
                      <p className="text-sm font-semibold text-emerald-300">
                        ⚠️ 确认切换：停止当前 LP 并全自动启动 Hyperliquid 纯 Maker 动态网格 ({selectedGridCoin})
                      </p>
                      <p className="text-xs text-slate-200 leading-relaxed font-mono">
                        系统将自动执行：暂停当前机器人 → 市价平掉现有的 BTC/ETH 对冲空单 → 撤出 Uniswap V3 LP ({uni?.nft_id ? `#${uni.nft_id}` : '当前主池'}) 并领取全部手续费 → 将 WBTC/WETH 自动换回安全 USDC → 保留 Arbitrum 冷备并将剩余 USDC 划转至 Hyperliquid → 以 Pure-Maker 部署挂单并固化 PM2 24 小时守护！
                      </p>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => setPendingDeployGrid(false)}
                        className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium whitespace-nowrap"
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        disabled={isTaskRunning}
                        onClick={handleConfirmDeployGrid}
                        className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold whitespace-nowrap disabled:opacity-50"
                      >
                        确认切换并部署
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              /* ================= 现有的 LP + Barbell 控制区 ================= */
              <>
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <p className="text-xs text-slate-400">
                    当前做市参数：{configuredPoolMeta.label} · {configuredEfficiency === 'high' ? '压缩提效' : '标准稳健'} · 下破锁死{' '}
                    {Math.round(configuredDownOor / 60)}分 ·{' '}
                    {configuredBarbell.enabled
                      ? `杠铃 ${configuredBarbell.allocPct}% ${configuredBarbell.coin} ${configuredBarbell.leverage}x`
                      : '杠铃已关闭 (100% 现金牛)'}
                  </p>
                  <div className="flex items-center gap-2 shrink-0">
                    {onUpdateLpProfile && (
                      <button
                        type="button"
                        disabled={savingProfile || isTaskRunning}
                        onClick={handleSaveLpProfile}
                        className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium transition-colors whitespace-nowrap disabled:opacity-50"
                      >
                        {savingProfile ? '保存中...' : profileHasUnsavedChanges ? '仅保存配置 (.env)' : '重新保存 .env'}
                      </button>
                    )}
                    {onFullDeployAndRestart && (
                      <button
                        type="button"
                        disabled={isTaskRunning || savingProfile}
                        onClick={() => {
                          onClearActionError();
                          setPendingConfirm(null);
                          setPendingFullDeploy(true);
                        }}
                        className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold transition-colors inline-flex items-center gap-1.5 whitespace-nowrap disabled:opacity-50"
                      >
                        <Zap className="h-3.5 w-3.5" />
                        一键全面部署并重启
                      </button>
                    )}
                  </div>
                </div>

                {/* 资金总分配预览条 */}
                <div className="rounded-lg border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                  <span className="text-slate-300 font-medium">实时总资金分配模型预览：</span>
                  <span className="font-mono tabular-nums text-emerald-300">{combinedPreview.summaryText}</span>
                </div>

            {/* 第一部分：LP 主池、压缩比例与下破防线 */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
              <div className="lg:col-span-5 space-y-2">
                <div className="text-xs font-medium text-slate-300">1. 目标做市主池 (LP_POOL_PAIR)</div>
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                  {(['ETH_USDC', 'WBTC_USDC', 'WBTC_ETH'] as LpPoolPair[]).map((pairKey) => {
                    const meta = LP_POOL_META[pairKey];
                    const active = selectedPoolPair === pairKey;
                    return (
                      <button
                        key={pairKey}
                        type="button"
                        onClick={() => {
                          setSelectedPoolPair(pairKey);
                          setProfileNotice(null);
                        }}
                        className={`text-left rounded-lg border px-3 py-2.5 transition-colors ${
                          active
                            ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                            : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                        }`}
                      >
                        <div className="text-xs font-semibold font-mono">{meta.shortLabel}</div>
                        <div className="text-[11px] text-slate-400 mt-0.5 leading-snug">
                          {pairKey === 'ETH_USDC'
                            ? '经典 ETH 空单对冲'
                            : pairKey === 'WBTC_USDC'
                              ? '高费率 BTC 池'
                              : '双蓝筹 ±4%~5%'}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="lg:col-span-4 space-y-2">
                <div className="text-xs font-medium text-slate-300">2. 现金牛压缩提效 (LP_CAPITAL_EFFICIENCY)</div>
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedEfficiency('standard');
                      setProfileNotice(null);
                    }}
                    className={`text-left rounded-lg border px-3 py-2.5 transition-colors ${
                      selectedEfficiency === 'standard'
                        ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                        : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                    }`}
                  >
                    <div className="text-xs font-semibold font-mono">标准 · 0/68/32</div>
                    <div className="text-[11px] text-slate-400 mt-0.5 leading-snug">高冗余 · 上限 2.6x</div>
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedEfficiency('high');
                      setProfileNotice(null);
                    }}
                    className={`text-left rounded-lg border px-3 py-2.5 transition-colors ${
                      selectedEfficiency === 'high'
                        ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                        : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                    }`}
                  >
                    <div className="text-xs font-semibold font-mono">
                      提效 · {selectedPoolPair === 'WBTC_ETH' ? '0/72/28' : '0/78/22'}
                    </div>
                    <div className="text-[11px] text-slate-400 mt-0.5 leading-snug">LP +15% · 3.6x 防护</div>
                  </button>
                </div>
              </div>

              <div className="lg:col-span-3 space-y-2">
                <div className="text-xs font-medium text-slate-300">3. 下破零 IL 锁死观察 (DOWN_OOR)</div>
                <div className="grid grid-cols-3 gap-2">
                  {[
                    { sec: 1800, label: '30 分钟' },
                    { sec: 3600, label: '1 小时' },
                    { sec: 7200, label: '2h 推荐' },
                  ].map((opt) => (
                    <button
                      key={opt.sec}
                      type="button"
                      onClick={() => {
                        setSelectedDownOorSec(opt.sec);
                        setProfileNotice(null);
                      }}
                      className={`rounded-lg border px-2 py-2.5 text-center transition-colors ${
                        selectedDownOorSec === opt.sec
                          ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                          : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                      }`}
                    >
                      <div className="text-xs font-semibold font-mono">{opt.label}</div>
                      <div className="text-[10px] text-slate-400 mt-0.5">防低位割肉</div>
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {/* 第二部分：高收益杠铃策略开关与逐仓突破参数 */}
            <div className="rounded-lg border border-amber-500/25 bg-slate-900/60 p-4 space-y-4">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <div className="text-xs font-semibold text-amber-300 flex items-center gap-1.5">
                    <Zap className="h-3.5 w-3.5" />
                    4. 高收益杠铃引擎（现金牛复利 + 逐仓高倍趋势突破）
                  </div>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    启用后自动抽取指定比例资金作为 Hyperliquid 逐仓 (Isolated) 趋势突破预算，盈利自动放大或锁定，极端插针最多止损预算上限，永不影响主 LP 现金牛。
                  </p>
                </div>
                <div className="flex items-center gap-1.5 p-1 rounded-lg bg-slate-950 border border-slate-800 self-start sm:self-auto shrink-0">
                  <button
                    type="button"
                    onClick={() => {
                      setBarbellEnabled(true);
                      setProfileNotice(null);
                    }}
                    className={`px-3 py-1.5 rounded text-xs font-semibold transition-colors ${
                      barbellEnabled ? 'bg-amber-500 text-slate-950' : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    启用杠铃突破
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setBarbellEnabled(false);
                      setProfileNotice(null);
                    }}
                    className={`px-3 py-1.5 rounded text-xs font-semibold transition-colors ${
                      !barbellEnabled ? 'bg-slate-800 text-slate-100' : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    仅纯 LP 现金牛
                  </button>
                </div>
              </div>

              {barbellEnabled && (
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 pt-2 border-t border-slate-800/80">
                  <div className="lg:col-span-3 space-y-2">
                    <div className="text-xs font-medium text-slate-300">杠铃配比 (BARBELL_ALLOC_PCT)</div>
                    <div className="grid grid-cols-3 gap-2">
                      {[15, 20, 25].map((pct) => (
                        <button
                          key={pct}
                          type="button"
                          onClick={() => {
                            setBarbellAllocPct(pct);
                            setProfileNotice(null);
                          }}
                          className={`rounded-lg border py-2 text-center transition-colors ${
                            barbellAllocPct === pct
                              ? 'border-amber-500 bg-amber-500/15 text-amber-200'
                              : 'border-slate-800 bg-slate-950 hover:border-slate-700 text-slate-300'
                          }`}
                        >
                          <div className="text-xs font-semibold font-mono">{pct}%</div>
                          <div className="text-[10px] text-slate-400">{pct === 20 ? '推荐 80/20' : pct === 15 ? '稳健' : '激进'}</div>
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="lg:col-span-6 space-y-2">
                    <div className="text-xs font-medium text-slate-300">逐仓突破标的 (BARBELL_COIN)</div>
                    <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
                      {BARBELL_COIN_OPTIONS.map((opt) => (
                        <button
                          key={opt.coin}
                          type="button"
                          onClick={() => {
                            setBarbellCoin(opt.coin);
                            setProfileNotice(null);
                          }}
                          className={`text-left rounded-lg border px-2.5 py-2 transition-colors ${
                            barbellCoin === opt.coin
                              ? 'border-amber-500 bg-amber-500/15 text-amber-200'
                              : 'border-slate-800 bg-slate-950 hover:border-slate-700 text-slate-300'
                          }`}
                        >
                          <div className="text-xs font-semibold font-mono">{opt.label}</div>
                          <div className="text-[10px] text-slate-400 truncate mt-0.5">{opt.desc}</div>
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="lg:col-span-3 space-y-2">
                    <div className="text-xs font-medium text-slate-300">逐仓杠杆 (BARBELL_LEVERAGE)</div>
                    <div className="grid grid-cols-3 gap-2">
                      {[3, 5, 7].map((lev) => (
                        <button
                          key={lev}
                          type="button"
                          onClick={() => {
                            setBarbellLeverage(lev);
                            setProfileNotice(null);
                          }}
                          className={`rounded-lg border py-2 text-center transition-colors ${
                            barbellLeverage === lev
                              ? 'border-amber-500 bg-amber-500/15 text-amber-200'
                              : 'border-slate-800 bg-slate-950 hover:border-slate-700 text-slate-300'
                          }`}
                        >
                          <div className="text-xs font-semibold font-mono">{lev}x</div>
                          <div className="text-[10px] text-slate-400">{lev === 5 ? '标准' : lev === 3 ? '低回撤' : '高弹性'}</div>
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>

            {pendingFullDeploy && (
              <div
                role="region"
                aria-label="一键全面部署并重启二次确认"
                className="rounded-lg border border-emerald-500/50 bg-emerald-950/30 p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-4"
              >
                <div className="space-y-1">
                  <p className="text-sm font-semibold text-emerald-300">
                    确认执行：一键全面部署并重启（写入配置 → 清仓旧仓位 → 全面重开 → 重启 24h 守护）
                  </p>
                  <p className="text-xs text-slate-200 font-mono tabular-nums">
                    主池 {LP_POOL_META[selectedPoolPair].label} · {selectedEfficiency === 'high' ? '压缩提效' : '标准稳健'} · 下破锁死{' '}
                    {Math.round(selectedDownOorSec / 60)}分 ·{' '}
                    {barbellEnabled ? `高收益杠铃 ${barbellAllocPct}% ${barbellCoin} ${barbellLeverage}x 逐仓` : '纯 LP 现金牛（未启用杠铃）'} · 组合比例：
                    {combinedPreview.summaryText}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => setPendingFullDeploy(false)}
                    className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium whitespace-nowrap"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={isTaskRunning}
                    onClick={handleConfirmFullDeploy}
                    className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold whitespace-nowrap disabled:opacity-50"
                  >
                    确认全面部署并重启
                  </button>
                </div>
              </div>
            )}

            {profileNotice && (
              <div
                role={profileNotice.kind === 'err' ? 'alert' : 'status'}
                className={`rounded-lg border px-3.5 py-2.5 text-xs flex flex-col sm:flex-row sm:items-center justify-between gap-2 ${
                  profileNotice.kind === 'err'
                    ? 'border-rose-500/40 bg-rose-950/30 text-rose-200'
                    : profileNotice.kind === 'warn'
                      ? 'border-amber-500/40 bg-amber-950/30 text-amber-200'
                      : 'border-emerald-500/40 bg-emerald-950/30 text-emerald-200'
                }`}
              >
                <span>{profileNotice.text}</span>
                {profileNotice.requiresRestart && onFullDeployAndRestart && (
                  <button
                    type="button"
                    disabled={isTaskRunning}
                    onClick={() => {
                      onClearActionError();
                      setPendingConfirm(null);
                      setPendingFullDeploy(true);
                    }}
                    className="px-3 py-1 rounded bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold whitespace-nowrap self-start sm:self-auto"
                  >
                    立即一键全面部署并重启
                  </button>
                )}
              </div>
            )}
            </>
            )}
          </div>
        )}

        {/* 二次确认栏 */}
        {pendingConfirm && (
          <div
            role="region"
            aria-label="操作二次确认"
            className="rounded-lg border border-amber-500/50 bg-amber-950/30 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4"
          >
            <div className="space-y-1">
              <p className="text-sm font-semibold text-amber-200">{ACTION_META[pendingConfirm].title}</p>
              <p className="text-xs text-amber-100/90">{ACTION_META[pendingConfirm].confirmText}</p>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => setPendingConfirm(null)}
                className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium whitespace-nowrap"
              >
                取消
              </button>
              <button
                type="button"
                onClick={handleConfirmExecute}
                className={`px-4 py-2 rounded-lg text-xs font-semibold whitespace-nowrap ${
                  pendingConfirm === 'emergency'
                    ? 'bg-rose-600 hover:bg-rose-500 text-white'
                    : pendingConfirm === 'restart'
                      ? 'bg-amber-500 hover:bg-amber-400 text-slate-950'
                      : 'bg-emerald-500 hover:bg-emerald-400 text-slate-950'
                }`}
              >
                确认立即执行
              </button>
            </div>
          </div>
        )}

        {actionError && (
          <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-950/40 p-3 text-xs text-rose-200">
            指令启动提示：{actionError}
          </div>
        )}

        {actionTask && (
          <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-2">
            <div className="flex items-center justify-between gap-3 text-xs">
              <span className="font-semibold text-slate-200">
                当前任务：{ACTION_META[actionTask.action].title}
              </span>
              <span
                className={`font-mono ${
                  actionTask.status === 'running'
                    ? 'text-amber-400'
                    : actionTask.status === 'succeeded'
                      ? 'text-emerald-400'
                      : 'text-rose-400'
                }`}
              >
                {actionTask.status === 'running'
                  ? '执行中...'
                  : actionTask.status === 'succeeded'
                    ? '执行成功'
                    : `执行失败 (退出码 ${actionTask.exitCode})`}
              </span>
            </div>
            <div className="max-h-44 overflow-y-auto font-mono text-xs text-slate-300 space-y-1 pt-2 border-t border-slate-800/80">
              {actionTask.outputLines.map((line, i) => (
                <div key={i} className="break-all leading-relaxed">
                  {line}
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {/* BTC / ETH 趋势查询与稳健策略参考 (仅 LP 对冲模式展示) */}
      {!isGridMode && (
        <MarketTrendSection
          coin={trendCoin}
          range={trendRange}
          data={marketTrend}
          loading={trendLoading}
          error={trendError}
          activeEthRange={
            uni && (!uni.pair || uni.pair === 'ETH_USDC')
              ? { lower: uni.price_lower, upper: uni.price_upper, inRange: uni.in_range }
              : null
          }
          onCoinChange={onTrendCoinChange}
          onRangeChange={onTrendRangeChange}
          onRefresh={onRefreshTrend}
        />
      )}

      {/* 盈亏与仓位逐项拆解表 */}
      <section id="pnl" className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-800">
          <h2 className="text-base font-semibold text-slate-100">各策略仓位与实时盈亏明细</h2>
          <span className="text-xs text-slate-400 font-mono tabular-nums">
            {deltaUsd !== null && deltaEth !== null
              ? `当前对冲偏差：${
                  activePoolMeta.isDual
                    ? `${(deltaBtc ?? 0) >= 0 ? '+' : ''}${(deltaBtc ?? 0).toFixed(5)} BTC / ${deltaEth >= 0 ? '+' : ''}${deltaEth.toFixed(4)} ETH`
                    : activePoolMeta.baseCoin === 'BTC'
                      ? `${(deltaBtc ?? 0) >= 0 ? '+' : ''}${(deltaBtc ?? 0).toFixed(5)} BTC`
                      : `${deltaEth >= 0 ? '+' : ''}${deltaEth.toFixed(4)} ETH`
                } ($${deltaUsd.toFixed(2)}) · 触发阈值 $${botState?.effective_threshold_usd !== undefined ? botState.effective_threshold_usd.toFixed(2) : '--'}${
                  (botState?.automation?.rebalance_threshold_cfg || cfg?.rebalanceThresholdCfg || 'auto').toLowerCase() === 'auto'
                    ? ' (按总资金自适应)'
                    : ''
                }`
              : '由 bot.py 每 30 秒自动核对'}
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-sm text-left">
            <thead>
              <tr className="border-b border-slate-800 text-xs text-slate-400">
                <th className="py-2.5 pr-4 font-medium">资产 / 策略模块</th>
                <th className="py-2.5 pr-4 font-medium">实时持仓与区间状态</th>
                <th className="py-2.5 pr-4 font-medium text-right">当前估值 (USD)</th>
                <th className="py-2.5 font-medium text-right">浮盈 / 待领手续费</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80 font-mono tabular-nums text-xs sm:text-sm">
              {(Boolean(stablePool?.nft_id) || (cfg?.allocPcts.stable ?? 0) > 0) && (
                <tr>
                  <td className="py-3 pr-4 font-sans text-slate-200">
                    策略一 · USDC/USDT 稳健池 {stablePool?.nft_id ? `(#${stablePool.nft_id})` : ''}
                  </td>
                  <td className="py-3 pr-4 text-slate-300">
                    {stablePool?.nft_id
                      ? `${stablePool.amount0 ?? 0} ${stablePool.sym0 ?? 'USDC'} + ${stablePool.amount1 ?? 0} ${stablePool.sym1 ?? 'USDT'} · ${stablePool.in_range ? '正常' : '偏离'}`
                      : '暂无持仓数据'}
                  </td>
                  <td className="py-3 pr-4 text-right text-slate-100">
                    {stableValUsd !== null ? `$${stableValUsd.toFixed(2)}` : '--'}
                  </td>
                  <td className="py-3 text-right text-emerald-400">
                    {pnl?.stable_pool_fees_usd !== undefined ? `+$${pnl.stable_pool_fees_usd.toFixed(4)} 费` : '--'}
                  </td>
                </tr>
              )}

              {!isGridMode && (
                <tr>
                  <td className="py-3 pr-4 font-sans text-slate-200">
                    策略二 · {activePoolMeta.label} 做市 LP {uni?.nft_id ? `(#${uni.nft_id})` : ''}
                  </td>
                  <td className="py-3 pr-4 text-slate-300">
                    {uni
                      ? activePoolMeta.isDual
                        ? `${(uni.btc_amt ?? 0).toFixed(5)} BTC + ${uni.eth_amt.toFixed(4)} ETH · 汇率区间 [${uni.price_lower.toFixed(3)}, ${uni.price_upper.toFixed(3)}]`
                        : activePoolMeta.baseCoin === 'BTC'
                          ? `${(uni.btc_amt ?? 0).toFixed(5)} BTC + ${uni.usdc_amt.toFixed(2)} USDC · 区间 [$${uni.price_lower.toFixed(0)}, $${uni.price_upper.toFixed(0)}]`
                          : `${uni.eth_amt.toFixed(4)} ETH + ${uni.usdc_amt.toFixed(2)} USDC · 区间 [$${uni.price_lower.toFixed(0)}, $${uni.price_upper.toFixed(0)}]`
                      : '暂无持仓数据'}
                  </td>
                  <td className="py-3 pr-4 text-right text-slate-100">
                    {lpValUsd !== null ? `$${lpValUsd.toFixed(2)}` : '--'}
                  </td>
                  <td className="py-3 text-right text-emerald-400">
                    {pnl?.eth_lp_fees_usd !== undefined
                      ? `+$${pnl.eth_lp_fees_usd.toFixed(4)} 费`
                      : uni
                        ? `${(uni.unclaimed_fees_btc ?? 0) > 0 ? `${(uni.unclaimed_fees_btc ?? 0).toFixed(6)} BTC + ` : ''}${uni.unclaimed_fees_eth.toFixed(5)} ETH + $${uni.unclaimed_fees_usdc.toFixed(2)}`
                        : '--'}
                  </td>
                </tr>
              )}

              <tr>
                <td className="py-3 pr-4 font-sans text-slate-200">
                  {isGridMode
                    ? `纯 Maker 动态网格 · Hyperliquid ${gridCoin}`
                    : activePoolMeta.isDual
                      ? '策略二对冲 · Hyperliquid BTC + ETH 双空单'
                      : activePoolMeta.baseCoin === 'BTC'
                        ? '策略二对冲 · Hyperliquid BTC 空单'
                        : '策略二对冲 · Hyperliquid ETH 空单'}
                </td>
                <td className="py-3 pr-4 text-slate-300">
                  {hlShortEth !== null || hlShortBtc !== null
                    ? `${
                        isGridMode
                          ? `${(hlShortEth ?? 0).toFixed(4)} ${gridCoin}`
                          : activePoolMeta.isDual
                            ? `${(hlShortBtc ?? 0).toFixed(5)} BTC / ${(hlShortEth ?? 0).toFixed(4)} ETH`
                            : activePoolMeta.baseCoin === 'BTC'
                              ? `${(hlShortBtc ?? 0).toFixed(5)} BTC`
                              : `${(hlShortEth ?? 0).toFixed(4)} ETH`
                      } · 保证金 ${(hlSummary?.marginRatioPct ?? botState?.hyperliquid?.margin_ratio_pct ?? 0).toFixed(1)}%${
                        (hlSummary?.isolatedMarginUsd ?? botState?.hyperliquid?.isolated_margin_usd ?? 0) > 1
                          ? ` (含逐仓 ${(hlSummary?.totalMarginRatioPct ?? botState?.hyperliquid?.total_margin_ratio_pct ?? 0).toFixed(1)}%)`
                          : ''
                      }${
                        botState?.hyperliquid?.notional_leverage !== undefined
                          ? ` · 杠杆 ${botState.hyperliquid.notional_leverage.toFixed(2)}x`
                          : ''
                      }${
                        botState?.hyperliquid?.liq_distance_pct !== undefined && botState?.hyperliquid?.liq_distance_pct !== null
                          ? ` · 距强平 ${botState.hyperliquid.liq_distance_pct.toFixed(1)}%`
                          : ''
                      } · 资金费 ${(hlSummary?.annualFundingPct ?? botState?.hyperliquid?.annual_funding_pct ?? 0).toFixed(1)}%`
                    : '暂无合约数据'}
                </td>
                <td className="py-3 pr-4 text-right text-slate-100">
                  {hlEquity !== null ? `$${hlEquity.toFixed(2)}` : '--'}
                </td>
                <td
                  className={`py-3 text-right ${
                    hlUnrealizedPnl === null ? 'text-slate-400' : hlUnrealizedPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                  }`}
                >
                  {hlUnrealizedPnl !== null ? `${hlUnrealizedPnl >= 0 ? '+' : ''}$${hlUnrealizedPnl.toFixed(2)}` : '--'}
                </td>
              </tr>

              {!isGridMode &&
                (barbellState?.enabled ||
                  cfg?.barbellConfig?.enabled ||
                  (barbellState && Math.abs(barbellState.szi ?? 0) > 0)) && (
                  <tr>
                    <td className="py-3 pr-4 font-sans text-amber-300">
                      高收益杠铃突破 · {barbellState?.coin || configuredBarbell.coin} (逐仓 {barbellState?.leverage || configuredBarbell.leverage}x)
                    </td>
                    <td className="py-3 pr-4 text-slate-300">
                      {barbellState && Math.abs(barbellState.szi) > 0
                        ? `${barbellState.szi > 0 ? '做多' : '做空'} ${Math.abs(barbellState.szi).toFixed(4)} ${barbellState.coin} @ $${barbellState.entry_px.toFixed(2)} · 止损 $${(barbellState.stop_px ?? 0).toFixed(2)}`
                        : `空仓待 4h 突破 · 趋势 ${barbellState?.trend_bias || 'NEUTRAL'}`}
                    </td>
                    <td className="py-3 pr-4 text-right text-slate-100">
                      ${(barbellState?.budget_usd ?? 0).toFixed(2)} 预算
                    </td>
                    <td
                      className={`py-3 text-right ${
                        (barbellState?.unrealized_pnl ?? 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {barbellState
                        ? `${barbellState.unrealized_pnl >= 0 ? '+' : ''}$${barbellState.unrealized_pnl.toFixed(2)}`
                        : '--'}
                    </td>
                  </tr>
                )}

              <tr>
                <td className="py-3 pr-4 font-sans text-slate-200">Arbitrum 钱包闲置与 Gas</td>
                <td className="py-3 pr-4 text-slate-300">
                  {pnl
                    ? `Gas ${pnl.arb_gas_eth.toFixed(5)} ETH · 闲置 ${pnl.arb_idle_usdc.toFixed(2)} USDC / ${(pnl.arb_idle_usdt ?? 0).toFixed(2)} USDT0${(pnl.arb_idle_weth ?? 0) > 0.0001 ? ` / ${(pnl.arb_idle_weth ?? 0).toFixed(4)} WETH` : ''}${(pnl.arb_idle_wbtc ?? 0) > 0.00001 ? ` / ${(pnl.arb_idle_wbtc ?? 0).toFixed(6)} WBTC` : ''}`
                    : '等待 bot.py 读取链上余额'}
                </td>
                <td className="py-3 pr-4 text-right text-slate-100">
                  {pnl ? `$${(pnl.arb_idle_total_usd ?? pnl.arb_idle_usdc).toFixed(2)}` : '--'}
                </td>
                <td className="py-3 text-right text-slate-400">含未入池零钱</td>
              </tr>
            </tbody>
          </table>
        </div>

        <PnlAttributionChart
          data={status?.analytics?.pnlHistory ?? []}
          isGridMode={isGridMode}
          gridCoin={gridCoin}
          liveLpPnl={
            pnl?.lp_realized_pnl_usd ??
            (netPnlUsd !== null && hlUnrealizedPnl !== null ? netPnlUsd - hlUnrealizedPnl : null)
          }
          liveHlPnl={hlUnrealizedPnl}
          liveNetPnl={netPnlUsd}
        />
      </section>

      {/* 环境就绪检查 + Hyperliquid 公开账户只读核验 */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-stretch">
        <section className="rounded-xl border border-slate-800 bg-slate-900 p-6 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between gap-4 pb-4 border-b border-slate-800">
              <h2 className="text-base font-semibold text-slate-100">服务器配置与运行就绪检查</h2>
              <span className="text-xs text-slate-400 font-mono">
                {readinessItems.filter((i) => i.ok).length}/{readinessItems.length} 项就绪
              </span>
            </div>

            {readinessItems.length === 0 ? (
              <p className="text-sm text-slate-400 py-6">正在加载配置状态...</p>
            ) : (
              <ul className="divide-y divide-slate-800/80 mt-2">
                {readinessItems.map((item) => (
                  <li key={item.label} className="py-3 flex flex-col sm:flex-row sm:items-start sm:justify-between gap-1.5 sm:gap-4">
                    <div className="flex items-start gap-2.5 sm:shrink-0">
                      {item.ok ? (
                        <CheckCircle2 className="h-4 w-4 text-emerald-400 shrink-0 mt-0.5" />
                      ) : (
                        <XCircle className="h-4 w-4 text-amber-400 shrink-0 mt-0.5" />
                      )}
                      <span className="text-sm font-medium text-slate-200">{item.label}</span>
                    </div>
                    <span className="text-xs text-slate-400 font-mono sm:text-right break-all sm:max-w-[58%] pl-6 sm:pl-0">
                      {item.detail}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="pt-4 mt-4 border-t border-slate-800 text-xs text-slate-400 font-mono tabular-nums space-y-1">
            {isGridMode ? (
              <>
                <div>
                  策略引擎：Hyperliquid 纯 Maker 动态波动网格 ({gridCoin}) · 单边 {cfg?.gridConfig?.levels ?? 4} 档 · 格距{' '}
                  {grid ? `${grid.buy_step_pct.toFixed(2)}% / ${grid.sell_step_pct.toFixed(2)}%` : (cfg?.gridConfig?.stepPctCfg || 'auto')} ·{' '}
                  硬杠杆上限 {grid?.max_leverage ?? cfg?.gridConfig?.maxLeverage ?? 1.5}x
                </div>
                <div>
                  7层防损：峰值硬止损 -{grid?.max_drawdown_pct ?? cfg?.gridConfig?.maxDrawdownPct ?? 6.0}% · 破网减仓止损 · 急涨急跌防飞刀刹车 · 资金费率偏置过滤 · 纯 ALO 零滑点
                </div>
              </>
            ) : (
              <>
                <div>
                  主池与配比：[{activePoolMeta.label}] {(cfg?.allocPcts.stable ?? 0) > 0
                    ? `${cfg?.allocPcts.stable}% 稳健池(±${((cfg?.stableRangePct ?? 0.0004) * 100).toFixed(2)}%) / `
                    : '0% 稳健池(集中资金) / '}
                  {cfg?.allocPcts.hedgedLp ?? 68}% 做市 LP / {cfg?.allocPcts.hlMargin ?? 32}% HL 保证金 ·{' '}
                  {(cfg?.idleUsdcReserveCfg || 'auto').toLowerCase() === 'auto'
                    ? `追保金自适应 (${
                        typeof botState?.automation?.adaptive_reserve_usd === 'number'
                          ? `$${botState.automation.adaptive_reserve_usd.toFixed(0)}`
                          : '$25~$250'
                      })`
                    : `固定追保金 $${cfg?.idleUsdcReserveUsd ?? 40}`}
                  {' '}· HL 全仓{' '}
                  {(cfg?.hlCrossLeverageCfg || 'auto').toLowerCase() === 'auto'
                    ? `自适应 (${
                        botState?.hyperliquid?.cross_leverage_cap !== undefined
                          ? `${botState.hyperliquid.cross_leverage_cap}x`
                          : configuredEfficiency === 'high' || activePoolMeta.isDual
                            ? '3x~5x'
                            : '3x~4x'
                      })`
                    : `${cfg?.hlCrossLeverageCfg}x`}
                </div>
                <div>
                  自动风控：调仓阈值{' '}
                  {(botState?.automation?.rebalance_threshold_cfg || cfg?.rebalanceThresholdCfg || 'auto').toLowerCase() === 'auto'
                    ? `防锯齿自适应${botState?.effective_threshold_usd !== undefined ? ` (顺向 $${botState.effective_threshold_usd.toFixed(2)}${botState?.automation?.required_threshold_usd && botState.automation.required_threshold_usd > botState.effective_threshold_usd ? ` / 反向 $${botState.automation.required_threshold_usd.toFixed(2)}` : ''})` : ''}`
                    : `固定 $${cfg?.rebalanceThresholdUsd ?? botState?.effective_threshold_usd ?? '--'}`}
                  {botState?.automation?.anti_whipsaw_hold ? ` · 🛡️ ${botState.automation.anti_whipsaw_reason || '防锯齿缓冲中'}` : ''}
                  {' '}· 常规上限 {cfg?.maxDailyTrades ?? 36} 次(平空无上限) · 本日重开 {botState?.automation?.recenters_24h ?? 0} 次 · 黑天鹅自动避险 {(cfg?.autoBlackSwanExit ?? true) ? '已启用' : '已关闭'}
                </div>
              </>
            )}
          </div>
        </section>

        <section className="rounded-xl border border-slate-800 bg-slate-900 p-6 flex flex-col justify-between space-y-5">
          <div>
            <div className="pb-4 border-b border-slate-800">
              <h2 className="text-base font-semibold text-slate-100">Hyperliquid 实时账户只读核验</h2>
              <p className="text-xs text-slate-400 mt-1">
                直接查询 Hyperliquid 官方接口，支持填写任意 0x 公开地址即时核对。
              </p>
            </div>

            <form onSubmit={handleAddressSubmit} className="mt-4 space-y-2">
              <label htmlFor="hl-lookup-address" className="block text-xs font-medium text-slate-300">
                Hyperliquid 钱包公开地址 (0x...)
              </label>
              <div className="flex items-center gap-2">
                <input
                  id="hl-lookup-address"
                  type="text"
                  value={customHlAddress}
                  onChange={(e) => onCustomHlAddressChange(e.target.value)}
                  placeholder="输入 0x 开头的 42 位公开地址查询"
                  className="flex-1 min-w-0 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 font-mono placeholder:text-slate-600 focus:outline-none focus:border-emerald-500"
                />
                <button
                  type="submit"
                  className="px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 text-sm font-medium transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0"
                >
                  <Search className="h-4 w-4" />
                  查询
                </button>
              </div>
              {addressError && <p className="text-xs text-rose-400">{addressError}</p>}
            </form>

            <div className="mt-5">
              {liveHl?.error ? (
                <p className="text-sm text-rose-300 py-4">{liveHl.error}</p>
              ) : !liveHl?.configured ? (
                <p className="text-sm text-slate-400 py-4">
                  {liveHl?.reason || '未配置公开地址。运行一次 allocate.py / bot.py 或在上方输入 0x 地址即可读取实时数据。'}
                </p>
              ) : (
                <dl className="grid grid-cols-2 gap-4 pt-2 text-sm">
                  <div>
                    <dt className="text-xs text-slate-400">当前账户地址</dt>
                    <dd className="font-mono text-xs text-slate-200 truncate mt-1">{liveHl.address}</dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-400">ETH / BTC 标价 · 可提现</dt>
                    <dd className="font-mono tabular-nums text-slate-100 mt-1">
                      ${liveHl.ethMarkPx?.toFixed(1)} / ${(liveHl.btcMarkPx ?? 0).toFixed(0)} · ${liveHl.withdrawable?.toFixed(2)}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-400">ETH 永续仓位 / 浮盈</dt>
                    <dd className="font-mono tabular-nums text-slate-100 mt-1">
                      {hlEthLeg
                        ? `${hlEthLeg.szi.toFixed(4)} ETH @ $${hlEthLeg.entryPx.toFixed(1)} (${hlEthLeg.unrealizedPnl >= 0 ? '+' : ''}$${hlEthLeg.unrealizedPnl.toFixed(2)})`
                        : '当前无 ETH 持仓'}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-400">BTC 永续仓位 / 浮盈</dt>
                    <dd className="font-mono tabular-nums text-slate-100 mt-1">
                      {hlBtcLeg
                        ? `${hlBtcLeg.szi.toFixed(5)} BTC @ $${hlBtcLeg.entryPx.toFixed(0)} (${hlBtcLeg.unrealizedPnl >= 0 ? '+' : ''}$${hlBtcLeg.unrealizedPnl.toFixed(2)})`
                        : '当前无 BTC 持仓'}
                    </dd>
                  </div>
                </dl>
              )}
            </div>
          </div>
        </section>
      </div>

      {/* 底部：真实 bot.log 运行日志 */}
      <section id="logs" className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-3 border-b border-slate-800">
          <div className="flex flex-wrap items-center gap-2.5">
            <Terminal className="h-4 w-4 text-emerald-400 shrink-0" />
            <h2 className="text-base font-semibold text-slate-100">实时运行日志 (bot.log)</h2>
            <span className="text-xs font-mono text-emerald-400/90">最新在最前 · 倒序</span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-1 p-1 rounded-lg bg-slate-950 border border-slate-800">
              <button
                type="button"
                onClick={() => setLogFilter('all')}
                className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                  logFilter === 'all' ? 'bg-slate-800 text-slate-100' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                全部 ({status?.logs.length ?? 0})
              </button>
              <button
                type="button"
                onClick={() => setLogFilter('alerts')}
                className={`px-3 py-1 rounded text-xs font-medium transition-colors ${
                  logFilter === 'alerts' ? 'bg-slate-800 text-slate-100' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                仅警告与报错
              </button>
            </div>

            <button
              type="button"
              onClick={handleRunDiagnosticDownload}
              disabled={downloadingDiag}
              aria-label="一键下载 AI 诊断包"
              className="px-3.5 py-1.5 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 disabled:opacity-50"
            >
              <Download className="h-3.5 w-3.5" />
              {downloadingDiag ? '打包导出中...' : '一键下载 AI 诊断包'}
            </button>

            {status?.logMeta && status.logMeta.chunkCount > 1 && (
              <button
                type="button"
                onClick={() => setShowChunkPicker((prev) => !prev)}
                aria-expanded={showChunkPicker}
                className="px-3 py-1.5 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0"
              >
                <FileArchive className="h-3.5 w-3.5 text-slate-400" />
                日志分片 ({status.logMeta.chunkCount} 片 · ≤38KB/片)
              </button>
            )}

            <span className="text-xs text-slate-400 font-mono hidden xl:inline">
              {status?.botStateUpdatedAt ? `更新于 ${new Date(status.botStateUpdatedAt).toLocaleString('zh-CN')}` : '尚未生成 bot_state.json'}
            </span>
          </div>
        </div>

        {downloadNotice && (
          <div
            role={downloadNotice.kind === 'err' ? 'alert' : 'status'}
            className={`rounded-lg border px-3.5 py-2.5 text-xs flex items-center justify-between gap-3 ${
              downloadNotice.kind === 'err'
                ? 'border-rose-500/40 bg-rose-950/30 text-rose-200'
                : 'border-emerald-500/40 bg-emerald-950/30 text-emerald-200'
            }`}
          >
            <span>{downloadNotice.text}</span>
            <button
              type="button"
              onClick={() => setDownloadNotice(null)}
              className="text-xs opacity-75 hover:opacity-100 whitespace-nowrap"
            >
              关闭
            </button>
          </div>
        )}

        {showChunkPicker && status?.logMeta && status.logMeta.chunkCount > 1 && (
          <div className="rounded-lg border border-slate-800 bg-slate-950/80 p-3.5 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
              <span>
                当前完整 bot.log 共 {(status.logMeta.totalBytes / 1024).toFixed(1)} KB（{status.logMeta.totalLines} 行），已按最新倒序切割为{' '}
                {status.logMeta.chunkCount} 个小文件（每片 ≤ 38 KB，防止超出 AI 单次读取上限）：
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {Array.from({ length: status.logMeta.chunkCount }, (_, idx) => idx + 1).map((part) => (
                <button
                  key={part}
                  type="button"
                  disabled={downloadingPart !== null}
                  onClick={() => handleRunLogPartDownload(part)}
                  className="px-2.5 py-1.5 rounded border border-slate-700 bg-slate-900 hover:bg-slate-800 text-slate-200 text-xs font-mono transition-colors disabled:opacity-50"
                >
                  {downloadingPart === part
                    ? `下载第 ${part} 片...`
                    : part === 1
                      ? `第 1 片 (最新)`
                      : `第 ${part} 片`}
                </button>
              ))}
            </div>
          </div>
        )}

        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 font-mono text-xs text-slate-300 h-80 overflow-y-auto space-y-1.5">
          {filteredLogs.length > 0 ? (
            filteredLogs.map((line, index) => (
              <div
                key={index}
                className={`leading-relaxed break-all ${
                  /\[ERROR\]|❌|🚨|🛑/.test(line)
                    ? 'text-rose-300'
                    : /\[WARNING\]|⚠️/.test(line)
                      ? 'text-amber-300'
                      : 'text-slate-300'
                }`}
              >
                {line}
              </div>
            ))
          ) : (
            <div className="h-full flex flex-col items-center justify-center text-center text-slate-400 space-y-2 px-4">
              <p className="text-sm font-medium text-slate-300">
                {logFilter === 'alerts' ? '当前日志中无警告或报错记录' : '当前尚无 bot.log 日志记录'}
              </p>
              <p className="text-xs text-slate-500 max-w-lg">
                {logFilter === 'alerts'
                  ? '系统运行正常，无熔断或异常记录。'
                  : '您可以直接点击上方「一键执行」启动部署与守护，此处将每 30 秒自动同步真实链上、盈亏与调仓日志。'}
              </p>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
