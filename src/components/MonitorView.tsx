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
import {
  collectLiveHlAssetRows,
  computeGridCapitalPreview,
  formatDdThrottleTag,
  formatGridRegimeTag,
  resolveActionMeta,
  resolveGridPairDisplayLabel,
} from '../utils/gridDisplay';
import type {
  ActionName,
  ActionTaskState,
  BarbellCoin,
  DeployGridPayload,
  DeployGridResponse,
  FullDeployRestartResponse,
  GridProfileUpdatePayload,
  GridProfileUpdateResponse,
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
  onUpdateGridProfile?: (payload: GridProfileUpdatePayload) => Promise<GridProfileUpdateResponse>;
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

const SECONDARY_GRID_OPTIONS: Array<{ coin: string; label: string; desc: string }> = [
  { coin: 'PAXG', label: 'PAXG 黄金对冲', desc: '与币圈低相关 · 避险硬资产平滑回撤' },
  { coin: 'HYPE', label: 'HYPE 高频增收', desc: '强阿尔法震荡 · 放大单日 Maker 成交' },
  { coin: 'BTC', label: 'BTC 蓝筹稳健', desc: '与 ETH 互补 · 降低单币突发偏离' },
  { coin: 'NONE', label: '单币专注', desc: '仅运行主币种 · 集中 100% 网格保证金' },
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
  onUpdateGridProfile,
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
  const gridPairLabel = resolveGridPairDisplayLabel(gridCoin, grid);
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
  const [selectedGridSecCoin, setSelectedGridSecCoin] = useState<string>(
    cfg?.gridConfig?.secondaryCoin || 'PAXG',
  );
  const [selectedGridAllocPct, setSelectedGridAllocPct] = useState<number>(
    cfg?.gridConfig?.primaryAllocPct || 65,
  );
  const [selectedGridReserveCfg, setSelectedGridReserveCfg] = useState<'lean' | 'auto'>(
    cfg?.gridConfig?.reserveCfg === 'auto' ? 'auto' : 'lean',
  );
  const [selectedGridLevels, setSelectedGridLevels] = useState<number>(
    cfg?.gridConfig?.levels || 5,
  );
  const [selectedGridStepCfg, setSelectedGridStepCfg] = useState<string>(
    cfg?.gridConfig?.stepPctCfg || 'auto',
  );
  const [selectedGridMaxLev, setSelectedGridMaxLev] = useState<number>(
    cfg?.gridConfig?.maxLeverage || 1.5,
  );
  const [selectedGridMaxDd, setSelectedGridMaxDd] = useState<number>(
    cfg?.gridConfig?.maxDrawdownPct || 3.5,
  );
  const [selectedInnerDense, setSelectedInnerDense] = useState<boolean>(
    cfg?.gridConfig?.innerDense ?? true,
  );
  const [selectedTrailingLock, setSelectedTrailingLock] = useState<boolean>(
    cfg?.gridConfig?.trailingLock ?? true,
  );
  const [selectedAutoResume, setSelectedAutoResume] = useState<boolean>(
    cfg?.gridConfig?.autoResume ?? true,
  );
  const [savingGridProfile, setSavingGridProfile] = useState<boolean>(false);
  const [gridNotice, setGridNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const [pendingDeployGrid, setPendingDeployGrid] = useState<boolean>(false);

  const effectiveSecCoin = selectedGridSecCoin === selectedGridCoin ? 'NONE' : selectedGridSecCoin;

  const handleSaveGridProfile = async () => {
    if (!onUpdateGridProfile) return;
    setSavingGridProfile(true);
    setGridNotice(null);
    onClearActionError();
    try {
      const resp = await onUpdateGridProfile({
        secondaryCoin: effectiveSecCoin,
        primaryAllocPct: selectedGridAllocPct,
        reserveCfg: selectedGridReserveCfg,
        levels: selectedGridLevels,
        stepPctCfg: selectedGridStepCfg,
        maxLeverage: selectedGridMaxLev,
        maxDrawdownPct: selectedGridMaxDd,
        innerDense: selectedInnerDense,
        trailingLock: selectedTrailingLock,
        autoResume: selectedAutoResume,
      });
      setGridNotice({ kind: 'ok', text: resp.message });
    } catch (err) {
      setGridNotice({
        kind: 'err',
        text: err instanceof Error ? err.message : '保存网格风控参数失败',
      });
    } finally {
      setSavingGridProfile(false);
    }
  };

  const handleConfirmDeployGrid = async () => {
    if (!onDeployGrid) return;
    setPendingDeployGrid(false);
    setGridNotice(null);
    onClearActionError();
    try {
      await onDeployGrid({
        coin: selectedGridCoin,
        secondaryCoin: effectiveSecCoin,
        primaryAllocPct: selectedGridAllocPct,
        reserveCfg: selectedGridReserveCfg,
        levels: selectedGridLevels,
        stepPctCfg: selectedGridStepCfg,
        maxLeverage: selectedGridMaxLev,
        maxDrawdownPct: selectedGridMaxDd,
        innerDense: selectedInnerDense,
        trailingLock: selectedTrailingLock,
        autoResume: selectedAutoResume,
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
  const syncedGridSecCoin = cfg?.gridConfig?.secondaryCoin || 'PAXG';
  const syncedGridAllocPct = cfg?.gridConfig?.primaryAllocPct || 65;
  const syncedGridReserveCfg: 'lean' | 'auto' = cfg?.gridConfig?.reserveCfg === 'auto' ? 'auto' : 'lean';
  const syncedGridLevels = cfg?.gridConfig?.levels || 5;
  const syncedGridStepCfg = cfg?.gridConfig?.stepPctCfg || 'auto';
  const syncedGridMaxLev = cfg?.gridConfig?.maxLeverage || 1.5;
  const syncedGridMaxDd = cfg?.gridConfig?.maxDrawdownPct || 3.5;
  const syncedInnerDense = cfg?.gridConfig?.innerDense ?? true;
  const syncedTrailingLock = cfg?.gridConfig?.trailingLock ?? true;
  const syncedAutoResume = cfg?.gridConfig?.autoResume ?? true;

  useEffect(() => {
    setActiveStrategyMode(isGridMode ? 'hl_grid' : 'lp_hedge');
  }, [isGridMode]);

  useEffect(() => {
    setSelectedGridCoin(syncedGridCoin);
    setSelectedGridSecCoin(syncedGridSecCoin);
    setSelectedGridAllocPct(syncedGridAllocPct);
    setSelectedGridReserveCfg(syncedGridReserveCfg);
    setSelectedGridLevels(syncedGridLevels);
    setSelectedGridStepCfg(syncedGridStepCfg);
    setSelectedGridMaxLev(syncedGridMaxLev);
    setSelectedGridMaxDd(syncedGridMaxDd);
    setSelectedInnerDense(syncedInnerDense);
    setSelectedTrailingLock(syncedTrailingLock);
    setSelectedAutoResume(syncedAutoResume);
  }, [
    syncedGridCoin,
    syncedGridSecCoin,
    syncedGridAllocPct,
    syncedGridReserveCfg,
    syncedGridLevels,
    syncedGridStepCfg,
    syncedGridMaxLev,
    syncedGridMaxDd,
    syncedInnerDense,
    syncedTrailingLock,
    syncedAutoResume,
  ]);

  const barbellState = botState?.barbell;
  const hlEquity = hlSummary?.accountValue ?? botState?.hyperliquid?.account_val ?? null;
  const hlEthLeg = hlSummary?.positions?.ETH ?? hlSummary?.ethPosition ?? null;
  const hlBtcLeg = hlSummary?.positions?.BTC ?? hlSummary?.btcPosition ?? null;
  const hlShortEth = hlEthLeg?.szi ?? botState?.hyperliquid?.positions?.ETH?.szi ?? botState?.hyperliquid?.eth_szi ?? null;
  const hlShortBtc = hlBtcLeg?.szi ?? botState?.hyperliquid?.positions?.BTC?.szi ?? botState?.hyperliquid?.btc_szi ?? null;
  const hlUnrealizedPnl = isGridMode
    ? (botState?.hyperliquid?.unrealized_pnl ?? pnl?.hl_unrealized_pnl_usd ?? (hlEthLeg ? hlEthLeg.unrealizedPnl : null))
    : hlEthLeg || hlBtcLeg
      ? (hlEthLeg?.unrealizedPnl ?? 0) +
        (hlBtcLeg?.unrealizedPnl ?? 0) +
        (hlSummary?.barbellCoin && hlSummary.barbellCoin !== 'ETH' && hlSummary.barbellCoin !== 'BTC'
          ? (hlSummary.barbellPosition?.unrealizedPnl ?? 0)
          : 0)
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

  const gridPreview = useMemo(
    () =>
      computeGridCapitalPreview({
        totalPortfolioUsd,
        reserveCfg: selectedGridReserveCfg,
        primaryAllocPct: selectedGridAllocPct,
        secondaryCoin: effectiveSecCoin,
      }),
    [totalPortfolioUsd, selectedGridReserveCfg, selectedGridAllocPct, effectiveSecCoin],
  );

  const actionMetaMap = useMemo(() => {
    const activeReserveCfg: 'lean' | 'auto' = cfg?.gridConfig?.reserveCfg === 'auto' ? 'auto' : selectedGridReserveCfg;
    const activePair = gridPairLabel || (effectiveSecCoin !== 'NONE' ? `${gridCoin}+${effectiveSecCoin}` : gridCoin);
    const estReserve = computeGridCapitalPreview({
      totalPortfolioUsd,
      reserveCfg: activeReserveCfg,
      primaryAllocPct: cfg?.gridConfig?.primaryAllocPct ?? selectedGridAllocPct,
      secondaryCoin: cfg?.gridConfig?.secondaryCoin ?? effectiveSecCoin,
    }).estReserveUsd;
    return {
      deploy: resolveActionMeta('deploy', {
        isGridMode,
        gridPairLabel: activePair,
        reserveCfg: activeReserveCfg,
        estimatedReserveUsd: estReserve,
      }),
      emergency: resolveActionMeta('emergency', {
        isGridMode,
        gridPairLabel: activePair,
        reserveCfg: activeReserveCfg,
        estimatedReserveUsd: estReserve,
      }),
      restart: resolveActionMeta('restart', {
        isGridMode,
        gridPairLabel: activePair,
        reserveCfg: activeReserveCfg,
        estimatedReserveUsd: estReserve,
      }),
      full_deploy_restart: resolveActionMeta('full_deploy_restart', {
        isGridMode,
        gridPairLabel: activePair,
        reserveCfg: activeReserveCfg,
        estimatedReserveUsd: estReserve,
      }),
    };
  }, [
    isGridMode,
    gridPairLabel,
    gridCoin,
    effectiveSecCoin,
    cfg?.gridConfig?.reserveCfg,
    cfg?.gridConfig?.primaryAllocPct,
    cfg?.gridConfig?.secondaryCoin,
    selectedGridReserveCfg,
    selectedGridAllocPct,
    totalPortfolioUsd,
  ]);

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
          label: 'Telegram 实时告警 (TG)',
          ok: Boolean(cfg.hasTgConfig),
          detail: cfg.hasTgConfig ? '已配置成交播报 / 软降档 / 止损实时推送' : '未配置 TG_BOT_TOKEN 与 TG_CHAT_ID',
        },
        {
          label: isGridMode ? '当前活跃策略模块' : 'Uniswap V3 LP NFT ID',
          ok: isGridMode ? Boolean(grid || cfg?.hasHlMainAddress) : Boolean(cfg.ethUsdcNftId && cfg.ethUsdcNftId !== '0'),
          detail: isGridMode
            ? `机构级纯 Maker 网格 (${gridPairLabel}) · ${grid?.ws_connected ? 'WS 亚秒级实时' : 'REST 10s容灾'} · 买 ${grid?.open_buy_orders ?? 0} / 卖 ${grid?.open_sell_orders ?? 0}`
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
              const ddCap = grid?.max_drawdown_pct ?? cfg?.gridConfig?.maxDrawdownPct ?? 3.5;
              const stepStr = grid ? `${grid.buy_step_pct.toFixed(2)}%/${grid.sell_step_pct.toFixed(2)}%` : (cfg?.gridConfig?.stepPctCfg || 'auto');
              const trailTag = (grid?.trailing_profit_lock ?? cfg?.gridConfig?.trailingLock ?? true) ? ' · 追踪锁盈' : '';
              const denseTag = (grid?.inner_dense ?? cfg?.gridConfig?.innerDense ?? true) ? ' · 内密微格距' : '';
              const erTag = formatGridRegimeTag(grid?.regime_style, grid?.efficiency_ratio);
              return `纯ALO免滑点${denseTag} · 格距 ${stepStr}${erTag ? ` (${erTag})` : ''} · 杠杆 ${levCap}x · 回撤护栏 -${ddCap}%${trailTag}`;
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
            {isGridMode
              ? ` · 24h 成交 ${grid?.fills_24h ?? botState?.trades_24h ?? 0} 笔${grid ? ` · ${grid.ws_connected ? 'WS 秒级在线' : 'REST 10s 轮询'}` : ''}`
              : botState?.trades_24h !== undefined
                ? ` · 24h 调仓 ${botState.trades_24h} 次`
                : ''}
          </p>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-50 mt-1">
            {isGridMode ? '纯 Maker 动态网格与实时盈亏看板' : '对冲监控与实时盈亏看板'}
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
          <div className="text-xs text-slate-400">
            {isGridMode ? '实时净盈亏 (含 Maker 返佣与浮盈)' : '实时净盈亏 (含待领手续费)'}
          </div>
          <div
            className={`text-2xl font-bold font-mono tabular-nums mt-2 ${
              netPnlUsd === null ? 'text-slate-50' : netPnlUsd >= 0 ? 'text-emerald-400' : 'text-rose-400'
            }`}
          >
            {netPnlUsd !== null ? `${netPnlUsd >= 0 ? '+' : ''}$${netPnlUsd.toFixed(2)}` : '--'}
          </div>
          <div className="text-xs text-slate-400 font-mono tabular-nums mt-2">
            {netPnlPct !== null
              ? isGridMode
                ? `收益率 ${netPnlPct >= 0 ? '+' : ''}${netPnlPct.toFixed(2)}% · 峰值回撤 -${(grid?.drawdown_pct ?? 0).toFixed(2)}% / -${(grid?.max_drawdown_pct ?? cfg?.gridConfig?.maxDrawdownPct ?? 3.5).toFixed(1)}%`
                : `收益率 ${netPnlPct >= 0 ? '+' : ''}${netPnlPct.toFixed(2)}% · 未领费 $${(pnl?.total_unclaimed_fees_usd ?? 0).toFixed(2)}`
              : isGridMode
                ? '等待 grid_bot.py 写入实时盈亏'
                : '等待 bot.py 写入实时盈亏'}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900 p-5">
          <div className="text-xs text-slate-400">
            {isGridMode
              ? `动态网格 24h 已实现 (${grid?.dual_active && grid?.secondary_coin ? `${gridCoin}+${grid.secondary_coin}` : gridCoin})`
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
                ? `成交 ${grid.fills_24h} 笔 · 挂买 ${grid.open_buy_orders} / 卖 ${grid.open_sell_orders} · ${grid.ws_connected ? 'WS秒级' : 'REST容灾'}`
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
              ? `Hyperliquid 净值与组合持仓 (${grid?.dual_active && grid?.secondary_coin ? `${gridCoin}+${grid.secondary_coin}` : gridCoin})`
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
              ? botState?.hyperliquid || hlShortEth !== null
                ? `${(botState?.hyperliquid?.eth_szi ?? hlShortEth ?? 0).toFixed(4)} ${gridCoin}${
                    grid?.secondary_grid
                      ? ` / ${grid.secondary_grid.szi.toFixed(3)} ${grid.secondary_grid.coin}`
                      : ''
                  } · 浮盈 ${hlUnrealizedPnl !== null ? `${hlUnrealizedPnl >= 0 ? '+' : ''}$${hlUnrealizedPnl.toFixed(2)}` : '--'}`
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
          id="grid-monitor"
          aria-label="纯 Maker 动态波动网格监控"
          className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-5"
        >
          <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-3 border-b border-slate-800">
            <div>
              <h2 className="text-base font-semibold text-slate-100">
                {grid.coin}
                {grid.dual_active && grid.secondary_coin ? ` + ${grid.secondary_coin} 双币低相关` : ''} 机构级纯 Maker 动态波动网格
              </h2>
              <p className="text-xs text-slate-400 mt-1">
                {grid.status_note || '全 ALO 盘口后方被动挂单 · ER 智控格距 · 30m 闲置自动归集'} · 年化波动率 {grid.annual_vol_pct.toFixed(0)}% · 4h ATR {grid.atr_4h_pct.toFixed(2)}%
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs font-mono tabular-nums">
              <span className={grid.ws_connected ? 'text-emerald-400' : 'text-amber-300'}>
                {grid.ws_connected ? `WS 秒级实时 (唤醒 ${grid.ws_fill_triggers ?? 0})` : 'REST 10s 容灾'}
              </span>
              <span className="text-slate-600">·</span>
              <span className="text-slate-300">
                追踪锁盈 {(grid.trailing_profit_lock ?? true) ? `${grid.trailing_lock_count ?? 0} 次` : '关'}
              </span>
              <span className="text-slate-600">·</span>
              <span className="text-emerald-400">
                {grid.coin} 锚点 ${grid.anchor_px.toFixed(2)} [{grid.band_lower.toFixed(1)}, {grid.band_upper.toFixed(1)}]
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-4 font-mono tabular-nums text-xs">
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">
                {grid.inner_dense ? '内密外疏非对称格距' : '自适应非对称格距'}
              </div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                买 {grid.buy_step_pct.toFixed(2)}% / 卖 {grid.sell_step_pct.toFixed(2)}%
              </div>
              <div className="text-slate-500 mt-0.5">
                {grid.trend_bias}
                {formatGridRegimeTag(grid.regime_style, grid.efficiency_ratio)
                  ? ` · ${formatGridRegimeTag(grid.regime_style, grid.efficiency_ratio)}`
                  : ''}
              </div>
            </div>
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">峰值回撤平滑防线</div>
              <div className={`text-sm font-semibold mt-1 ${grid.drawdown_pct >= grid.max_drawdown_pct * 0.7 ? 'text-rose-400' : grid.dd_throttle_zone && grid.dd_throttle_zone !== 'FULL' ? 'text-amber-300' : 'text-emerald-400'}`}>
                -{grid.drawdown_pct.toFixed(2)}% / 上限 -{grid.max_drawdown_pct.toFixed(1)}%
              </div>
              <div className="text-slate-500 mt-0.5">
                峰值 ${grid.peak_equity_usd.toFixed(2)} · {formatDdThrottleTag(grid.dd_throttle_zone, grid.dd_leverage_scale, grid.auto_resume)}
              </div>
            </div>
            <div className="border-r border-slate-800 pr-3">
              <div className="text-slate-400 font-sans">组合杠杆封顶保护</div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                {(botState?.hyperliquid?.notional_leverage ?? 0).toFixed(2)}x / 上限 {grid.max_leverage.toFixed(1)}x
              </div>
              <div className="text-slate-500 mt-0.5">
                强平距离 {botState?.hyperliquid?.liq_distance_pct !== null && botState?.hyperliquid?.liq_distance_pct !== undefined ? `${botState.hyperliquid.liq_distance_pct.toFixed(1)}%` : '安全无近强平'}
              </div>
            </div>
            <div>
              <div className="text-slate-400 font-sans">24h 组合网格战果</div>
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
                    <th className="py-2 pr-4 font-sans">主引擎 {grid.coin} 挂单 (ALO Maker)</th>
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

          {grid.secondary_grid && (
            <div
              aria-label="副引擎低相关对冲网格监控"
              className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-3"
            >
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-2 border-b border-slate-800/80">
                <div>
                  <h3 className="text-xs sm:text-sm font-semibold text-emerald-300">
                    副引擎低相关分仓 · {grid.secondary_grid.coin} ({grid.secondary_grid.alloc_pct}% 动态权重 · 预算 ${grid.secondary_grid.budget_usd.toFixed(0)})
                  </h3>
                  <p className="text-[11px] text-slate-400 mt-0.5">
                    {grid.secondary_grid.status_note || '独立 ER 趋势与波幅识别，动态 ±12% 移仓平滑回撤'}
                  </p>
                </div>
                <span className="text-xs font-mono tabular-nums text-slate-300">
                  标价 ${grid.secondary_grid.mark_px.toFixed(2)} · 区间 [{grid.secondary_grid.band_lower.toFixed(1)}, {grid.secondary_grid.band_upper.toFixed(1)}]
                </span>
              </div>

              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 font-mono tabular-nums text-xs">
                <div>
                  <div className="text-slate-400 font-sans">当前持仓与浮盈</div>
                  <div className="text-slate-100 font-semibold mt-0.5">
                    {grid.secondary_grid.szi.toFixed(grid.secondary_grid.coin === 'PAXG' ? 3 : 4)} {grid.secondary_grid.coin}
                  </div>
                  <div className={grid.secondary_grid.unrealized_pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                    {grid.secondary_grid.unrealized_pnl >= 0 ? '+' : ''}${grid.secondary_grid.unrealized_pnl.toFixed(2)}
                  </div>
                </div>
                <div>
                  <div className="text-slate-400 font-sans">网格格距 / ER 状态</div>
                  <div className="text-slate-100 font-semibold mt-0.5">
                    买 {grid.secondary_grid.buy_step_pct.toFixed(2)}% / 卖 {grid.secondary_grid.sell_step_pct.toFixed(2)}%
                  </div>
                  <div className="text-slate-500">
                    {grid.secondary_grid.trend_bias}
                    {formatGridRegimeTag(grid.secondary_grid.regime_style, grid.secondary_grid.efficiency_ratio)
                      ? ` · ${formatGridRegimeTag(grid.secondary_grid.regime_style, grid.secondary_grid.efficiency_ratio)}`
                      : ''}
                  </div>
                </div>
                <div>
                  <div className="text-slate-400 font-sans">活跃被动挂单</div>
                  <div className="text-slate-100 font-semibold mt-0.5">
                    买 {grid.secondary_grid.open_buy_orders} / 卖 {grid.secondary_grid.open_sell_orders}
                  </div>
                  <div className="text-slate-500">风控 {grid.secondary_grid.guard || 'OK'}</div>
                </div>
                <div>
                  <div className="text-slate-400 font-sans">24h 副引擎战果</div>
                  <div className="text-emerald-400 font-semibold mt-0.5">
                    {grid.secondary_grid.fills_24h} 笔 · {grid.secondary_grid.realized_pnl_24h_usd >= 0 ? '+' : ''}${grid.secondary_grid.realized_pnl_24h_usd.toFixed(2)}
                  </div>
                  <div className="text-slate-500">Maker 费 ${grid.secondary_grid.maker_fees_24h_usd.toFixed(3)}</div>
                </div>
              </div>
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
              <h3 className="text-sm font-semibold text-emerald-400">{actionMetaMap.deploy.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{actionMetaMap.deploy.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('deploy');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap shrink-0 disabled:opacity-50"
            >
              <Play className="h-4 w-4 shrink-0" />
              {actionMetaMap.deploy.buttonLabel}
            </button>
          </div>

          <div className="rounded-lg border border-rose-500/30 bg-slate-950 p-4 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <h3 className="text-sm font-semibold text-rose-400">{actionMetaMap.emergency.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{actionMetaMap.emergency.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('emergency');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap shrink-0 disabled:opacity-50"
            >
              <ShieldAlert className="h-4 w-4 shrink-0" />
              {actionMetaMap.emergency.buttonLabel}
            </button>
          </div>

          <div className="rounded-lg border border-amber-500/30 bg-slate-950 p-4 flex flex-col justify-between gap-4">
            <div className="space-y-1.5">
              <h3 className="text-sm font-semibold text-amber-400">{actionMetaMap.restart.title}</h3>
              <p className="text-xs text-slate-400 leading-relaxed">{actionMetaMap.restart.subtitle}</p>
            </div>
            <button
              type="button"
              disabled={isTaskRunning}
              onClick={() => {
                onClearActionError();
                setPendingFullDeploy(false);
                setPendingConfirm('restart');
              }}
              className="w-full py-2.5 px-4 rounded-lg bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs sm:text-sm font-semibold transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap shrink-0 disabled:opacity-50"
            >
              <RotateCcw className="h-4 w-4 shrink-0" />
              {actionMetaMap.restart.buttonLabel}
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
                        ? `Hyperliquid 纯 Maker 动态网格 (${grid?.dual_active && grid?.secondary_coin ? `${gridCoin}+${grid.secondary_coin}` : gridCoin})`
                        : `${configuredPoolMeta.label} · ${configuredEfficiency === 'high' ? '压缩提效' : '标准稳健'}`}
                    </span>
                  </p>
                </div>
              </div>

              {/* 模式状态展示：实盘 hl_grid 网格模式下直通双资产网格控制中心，隐去无关 LP 选项 */}
              {isGridMode ? (
                <div className="inline-flex items-center gap-2 rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3.5 py-1.5 text-xs text-emerald-300 font-semibold self-start lg:self-auto shadow-sm">
                  <Zap className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
                  当前实盘模式 · 机构级纯 Maker 动态网格 (双资产低回撤)
                </div>
              ) : (
                <div className="inline-flex rounded-lg border border-slate-800 bg-slate-900/90 p-1 self-start lg:self-auto">
                  <button
                    type="button"
                    onClick={() => {
                      setActiveStrategyMode('lp_hedge');
                      setProfileNotice(null);
                    }}
                    className={`px-3 py-1.5 rounded-md text-xs transition-colors whitespace-nowrap shrink-0 ${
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
                    className={`px-3 py-1.5 rounded-md text-xs transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 ${
                      activeStrategyMode === 'hl_grid'
                        ? 'bg-emerald-500 text-slate-950 font-semibold shadow-sm'
                        : 'text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    <Zap className="h-3 w-3 shrink-0" />
                    机构级纯 Maker 动态网格
                  </button>
                </div>
              )}
            </div>

            {activeStrategyMode === 'hl_grid' ? (
              /* ================= 机构级纯 Maker 动态网格控制区 ================= */
              <div className="space-y-4">
                <div className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 px-3.5 py-2.5 text-xs text-emerald-200 leading-relaxed flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                  <span>
                    <b>机构级 8 维防御与增效</b>：WS 秒级成交唤醒补单 + Kaufman ER 震荡加密 / 趋势宽防 + 0.35%+ 内密微格距 + 40%/70% 回撤渐进软降档 + ±12% 双币动态移仓 + 94.5% HL 高效利用率（30m 自动归集）+ 浮盈回吐 48% 追踪锁盈 + 熔断 2h 轻仓自恢复。
                  </span>
                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {onUpdateGridProfile && isGridMode && (
                      <button
                        type="button"
                        disabled={savingGridProfile || isTaskRunning}
                        onClick={handleSaveGridProfile}
                        className="px-3.5 py-2 rounded-lg border border-emerald-500/50 hover:bg-emerald-500/10 text-emerald-200 text-xs font-medium transition-colors whitespace-nowrap shrink-0 disabled:opacity-50"
                      >
                        {savingGridProfile ? '保存中...' : '保存机构参数 (10s热生效)'}
                      </button>
                    )}
                    {onDeployGrid && (
                      <button
                        type="button"
                        disabled={isTaskRunning || savingGridProfile}
                        onClick={() => {
                          onClearActionError();
                          setPendingDeployGrid(true);
                        }}
                        className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 disabled:opacity-50"
                      >
                        <Zap className="h-3.5 w-3.5 shrink-0" />
                        {isGridMode ? '清仓重置并重建网格' : '一键切换并启动动态网格'}
                      </button>
                    )}
                  </div>
                </div>

                {gridNotice && (
                  <div
                    role="status"
                    className={`rounded-lg border px-3.5 py-2 text-xs ${
                      gridNotice.kind === 'ok'
                        ? 'border-emerald-500/40 bg-emerald-950/40 text-emerald-200'
                        : 'border-rose-500/40 bg-rose-950/40 text-rose-200'
                    }`}
                  >
                    {gridNotice.text}
                  </div>
                )}

                {/* 资金分配模型动态预览 */}
                <div className="rounded-lg border border-slate-800/90 bg-slate-900/70 px-3.5 py-2.5 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
                  <span className="text-slate-300 font-medium">实时资金利用率 ({gridPreview.hlUtilizationPct.toFixed(1)}%) 与双引擎预算：</span>
                  <span className="font-mono tabular-nums text-emerald-300">
                    总资产 ≈ ${gridPreview.estTotalUsd.toFixed(0)} → Arbitrum 备付金 ${gridPreview.estReserveUsd.toFixed(0)} + HL 工作池 ${gridPreview.estHlUsd.toFixed(0)}
                    {gridPreview.hasSecondary
                      ? ` (${selectedGridCoin} $${gridPreview.primaryUsd.toFixed(0)} + ${effectiveSecCoin} $${gridPreview.secondaryUsd.toFixed(0)})`
                      : ` (${selectedGridCoin} 100% 集中)`}
                  </span>
                </div>

                {/* 参数选配 */}
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
                  {/* 左列：主/副标的与分仓配比 */}
                  <div className="lg:col-span-5 space-y-3">
                    <div className="space-y-1.5">
                      <div className="text-xs font-medium text-slate-300">1. 主做市标的 (GRID_COIN)</div>
                      <div className="grid grid-cols-2 gap-2">
                        {GRID_COIN_OPTIONS.map((opt) => (
                          <button
                            key={opt.coin}
                            type="button"
                            onClick={() => {
                              setSelectedGridCoin(opt.coin);
                              if (selectedGridSecCoin === opt.coin) {
                                setSelectedGridSecCoin(opt.coin === 'PAXG' ? 'ETH' : 'PAXG');
                              }
                            }}
                            className={`text-left rounded-lg border px-3 py-2 transition-colors ${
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

                    <div className="space-y-1.5">
                      <div className="text-xs font-medium text-slate-300">2. 低相关性副引擎分仓 (GRID_SECONDARY_COIN)</div>
                      <div className="grid grid-cols-2 gap-2">
                        {SECONDARY_GRID_OPTIONS.filter((o) => o.coin !== selectedGridCoin).map((opt) => {
                          const isActive = effectiveSecCoin === opt.coin;
                          return (
                            <button
                              key={opt.coin}
                              type="button"
                              onClick={() => setSelectedGridSecCoin(opt.coin)}
                              className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                                isActive
                                  ? 'border-emerald-500 bg-emerald-500/10 text-slate-50'
                                  : 'border-slate-800 bg-slate-900 hover:border-slate-700 text-slate-300'
                              }`}
                            >
                              <div className="text-xs font-semibold font-mono">{opt.label}</div>
                              <div className="text-[11px] text-slate-400 mt-0.5 leading-snug">{opt.desc}</div>
                            </button>
                          );
                        })}
                      </div>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">主/副资金配比</div>
                        <div className="grid grid-cols-3 gap-1">
                          {[65, 75, 55].map((pct) => (
                            <button
                              key={pct}
                              type="button"
                              disabled={effectiveSecCoin === 'NONE'}
                              onClick={() => setSelectedGridAllocPct(pct)}
                              className={`py-1.5 rounded border text-[11px] font-mono transition-colors disabled:opacity-40 ${
                                selectedGridAllocPct === pct
                                  ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                              }`}
                            >
                              {pct}/{100 - pct}
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">HL 资金利用率</div>
                        <div className="grid grid-cols-2 gap-1">
                          <button
                            type="button"
                            onClick={() => setSelectedGridReserveCfg('lean')}
                            className={`py-1.5 rounded border text-[11px] font-mono transition-colors ${
                              selectedGridReserveCfg === 'lean'
                                ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                            }`}
                          >
                            94% 精简
                          </button>
                          <button
                            type="button"
                            onClick={() => setSelectedGridReserveCfg('auto')}
                            className={`py-1.5 rounded border text-[11px] font-mono transition-colors ${
                              selectedGridReserveCfg === 'auto'
                                ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                            }`}
                          >
                            68% 保守
                          </button>
                        </div>
                      </div>
                    </div>
                  </div>

                  {/* 右列：网格参数 + 机构增强开关 */}
                  <div className="lg:col-span-7 space-y-2.5">
                    <div className="text-xs font-medium text-slate-300">3. 机构级降损增效参数（可微调后点“保存机构参数”10s热生效）</div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">单边挂单档位 (拆分单格减少暴跌堆仓)</div>
                        <div className="grid grid-cols-3 gap-1.5">
                          {[4, 5, 6].map((lv) => (
                            <button
                              key={lv}
                              type="button"
                              onClick={() => setSelectedGridLevels(lv)}
                              className={`py-1.5 rounded border text-xs font-mono transition-colors ${
                                selectedGridLevels === lv
                                  ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                              }`}
                            >
                              {lv} 档
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">组合峰值回撤硬止损</div>
                        <div className="grid grid-cols-3 gap-1.5">
                          {[3.5, 4.5, 6.0].map((dd) => (
                            <button
                              key={dd}
                              type="button"
                              onClick={() => setSelectedGridMaxDd(dd)}
                              className={`py-1.5 rounded border text-xs font-mono transition-colors ${
                                Math.abs(selectedGridMaxDd - dd) < 0.05
                                  ? 'border-rose-500 bg-rose-500/15 text-rose-300 font-semibold'
                                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                              }`}
                            >
                              -{dd.toFixed(1)}%
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">硬杠杆上限 (1.5x 平衡 · 1.0x 低回撤)</div>
                        <div className="grid grid-cols-4 gap-1">
                          {[1.0, 1.2, 1.5, 1.8].map((lev) => (
                            <button
                              key={lev}
                              type="button"
                              onClick={() => setSelectedGridMaxLev(lev)}
                              className={`py-1.5 rounded border text-xs font-mono transition-colors ${
                                Math.abs(selectedGridMaxLev - lev) < 0.05
                                  ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                              }`}
                            >
                              {lev.toFixed(1)}x
                            </button>
                          ))}
                        </div>
                      </div>

                      <div className="rounded-lg border border-slate-800 bg-slate-900/80 p-2.5 space-y-1.5">
                        <div className="text-[11px] text-slate-400">格距模式 (自适应高频吃单 vs 固定格距)</div>
                        <div className="grid grid-cols-4 gap-1">
                          {[
                            { val: 'auto', label: '自适应' },
                            { val: '0.008', label: '0.8%' },
                            { val: '0.01', label: '1.0%' },
                            { val: '0.012', label: '1.2%' },
                          ].map((opt) => (
                            <button
                              key={opt.val}
                              type="button"
                              onClick={() => setSelectedGridStepCfg(opt.val)}
                              className={`py-1.5 rounded border text-[11px] font-mono transition-colors ${
                                selectedGridStepCfg === opt.val
                                  ? 'border-emerald-500 bg-emerald-500/15 text-emerald-300 font-semibold'
                                  : 'border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700'
                              }`}
                            >
                              {opt.label}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                      <button
                        type="button"
                        aria-pressed={selectedInnerDense}
                        onClick={() => setSelectedInnerDense((v) => !v)}
                        className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                          selectedInnerDense
                            ? 'border-emerald-500 bg-emerald-500/10 text-emerald-200'
                            : 'border-slate-800 bg-slate-900 text-slate-400'
                        }`}
                      >
                        <div className="text-xs font-semibold">内密外疏微格距</div>
                        <div className="text-[11px] opacity-80 mt-0.5">
                          {selectedInnerDense ? '已开启 (1档 0.35%+ · ER自适应)' : '已关闭 (常规等距)'}
                        </div>
                      </button>

                      <button
                        type="button"
                        aria-pressed={selectedTrailingLock}
                        onClick={() => setSelectedTrailingLock((v) => !v)}
                        className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                          selectedTrailingLock
                            ? 'border-emerald-500 bg-emerald-500/10 text-emerald-200'
                            : 'border-slate-800 bg-slate-900 text-slate-400'
                        }`}
                      >
                        <div className="text-xs font-semibold">浮盈追踪锁盈</div>
                        <div className="text-[11px] opacity-80 mt-0.5">
                          {selectedTrailingLock ? '已开启 (回吐48%落袋60%)' : '已关闭'}
                        </div>
                      </button>

                      <button
                        type="button"
                        aria-pressed={selectedAutoResume}
                        onClick={() => setSelectedAutoResume((v) => !v)}
                        className={`text-left rounded-lg border px-3 py-2 transition-colors ${
                          selectedAutoResume
                            ? 'border-emerald-500 bg-emerald-500/10 text-emerald-200'
                            : 'border-slate-800 bg-slate-900 text-slate-400'
                        }`}
                      >
                        <div className="text-xs font-semibold">熔断 2h 轻仓自恢复</div>
                        <div className="text-[11px] opacity-80 mt-0.5">
                          {selectedAutoResume ? '已开启 (波动平复70%复工)' : '已关闭 (人工重启)'}
                        </div>
                      </button>
                    </div>

                    <div className="text-[11px] text-slate-400 bg-slate-900/50 rounded-lg p-2.5 border border-slate-800/80 leading-relaxed">
                      <b>推荐机构级配置</b>：<code>ETH (65%) + PAXG 黄金 (35% · ±12%动态移仓)</code> + <code>94.5% 精简备付</code> + <code>1.5x</code> 杠杆 + <b>5 档微格距 (ER智控)</b> + <b>渐进降档 & -3.5% 硬止损</b> + <b>追踪锁盈 & WS 秒级补单</b>。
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
                        确认{isGridMode ? '重建' : '切换'}：全自动部署机构级纯 Maker 动态网格 (
                        {effectiveSecCoin !== 'NONE'
                          ? `${selectedGridCoin} ${selectedGridAllocPct}% + ${effectiveSecCoin} ${100 - selectedGridAllocPct}%`
                          : selectedGridCoin}
                        )
                      </p>
                      <p className="text-xs text-slate-200 leading-relaxed font-mono">
                        系统将自动执行：安全平掉旧合约单 → 撤出冗余 LP（如有）→ 将多余闲置 USDC（保留 {selectedGridReserveCfg === 'lean' ? `~$${Math.round(gridPreview.estReserveUsd)} 精简备付金 / ${gridPreview.hlUtilizationPct.toFixed(1)}% 投入 HL` : '32% 安全垫'}）划转至 Hyperliquid → 启动 WS 亚秒级双币挂单引擎与 24 小时守护！
                      </p>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() => setPendingDeployGrid(false)}
                        className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium whitespace-nowrap shrink-0"
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        disabled={isTaskRunning}
                        onClick={handleConfirmDeployGrid}
                        className="px-4 py-2 rounded-lg bg-emerald-500 hover:bg-emerald-400 text-slate-950 text-xs font-semibold whitespace-nowrap shrink-0 disabled:opacity-50"
                      >
                        {isGridMode ? '确认清仓并重建网格' : '确认切换并部署'}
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
              <p className="text-sm font-semibold text-amber-200">{actionMetaMap[pendingConfirm].title}</p>
              <p className="text-xs text-amber-100/90">{actionMetaMap[pendingConfirm].confirmText}</p>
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
                当前任务：{actionMetaMap[actionTask.action].title}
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
            {isGridMode
              ? grid
                ? `净方向敞口 ${deltaUsd !== null ? `$${Math.abs(deltaUsd).toFixed(2)}` : '--'} · 回撤风控 ${formatDdThrottleTag(grid.dd_throttle_zone, grid.dd_leverage_scale, grid.auto_resume)} · 30m闲置归集HL`
                : '由 grid_bot.py WS + 10s 双驱核对'
              : deltaUsd !== null && deltaEth !== null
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
                <th className="py-2.5 font-medium text-right">{isGridMode ? '浮盈 / 资金配置' : '浮盈 / 待领手续费'}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80 font-mono tabular-nums text-xs sm:text-sm">
              {!isGridMode && (Boolean(stablePool?.nft_id) || (cfg?.allocPcts.stable ?? 0) > 0) && (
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
                    ? `纯 Maker 动态网格 · Hyperliquid ${gridPairLabel}`
                    : activePoolMeta.isDual
                      ? '策略二对冲 · Hyperliquid BTC + ETH 双空单'
                      : activePoolMeta.baseCoin === 'BTC'
                        ? '策略二对冲 · Hyperliquid BTC 空单'
                        : '策略二对冲 · Hyperliquid ETH 空单'}
                </td>
                <td className="py-3 pr-4 text-slate-300">
                  {hlShortEth !== null || hlShortBtc !== null || botState?.hyperliquid
                    ? `${
                        isGridMode
                          ? `${(botState?.hyperliquid?.eth_szi ?? hlShortEth ?? 0).toFixed(4)} ${gridCoin}${
                              grid?.secondary_grid
                                ? ` / ${grid.secondary_grid.szi.toFixed(grid.secondary_grid.coin === 'PAXG' ? 3 : 4)} ${grid.secondary_grid.coin}`
                                : ''
                            }`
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
                <td className="py-3 pr-4 font-sans text-slate-200">Arbitrum 钱包备付金与 Gas</td>
                <td className="py-3 pr-4 text-slate-300">
                  {pnl
                    ? `Gas ${pnl.arb_gas_eth.toFixed(5)} ETH · 备付 ${pnl.arb_idle_usdc.toFixed(2)} USDC / ${(pnl.arb_idle_usdt ?? 0).toFixed(2)} USDT0${(pnl.arb_idle_weth ?? 0) > 0.0001 ? ` / ${(pnl.arb_idle_weth ?? 0).toFixed(4)} WETH` : ''}${(pnl.arb_idle_wbtc ?? 0) > 0.00001 ? ` / ${(pnl.arb_idle_wbtc ?? 0).toFixed(6)} WBTC` : ''}`
                    : isGridMode
                      ? '等待 grid_bot.py 读取链上余额'
                      : '等待 bot.py 读取链上余额'}
                </td>
                <td className="py-3 pr-4 text-right text-slate-100">
                  {pnl ? `$${(pnl.arb_idle_total_usd ?? pnl.arb_idle_usdc).toFixed(2)}` : '--'}
                </td>
                <td className="py-3 text-right text-slate-400">
                  {isGridMode
                    ? (cfg?.gridConfig?.reserveCfg ?? selectedGridReserveCfg) === 'lean'
                      ? '精简安全垫 (超$35归集HL)'
                      : '保守备付安全垫'
                    : '含未入池零钱'}
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <PnlAttributionChart
          data={status?.analytics?.pnlHistory ?? []}
          isGridMode={isGridMode}
          gridCoin={gridPairLabel}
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
                  策略引擎：机构级纯 Maker 动态网格 ({gridPairLabel}) · 单边 {cfg?.gridConfig?.levels ?? 5} 档 · 格距{' '}
                  {grid ? `${grid.buy_step_pct.toFixed(2)}% / ${grid.sell_step_pct.toFixed(2)}%` : (cfg?.gridConfig?.stepPctCfg || 'auto')} ·{' '}
                  硬杠杆上限 {grid?.max_leverage ?? cfg?.gridConfig?.maxLeverage ?? 1.5}x
                </div>
                <div>
                  机构级降损：{grid?.ws_connected ? 'WS亚秒级补单' : 'REST容灾'} · ER 震荡加密/趋势宽防 · 40%/70% 软降档 · 硬止损 -{grid?.max_drawdown_pct ?? cfg?.gridConfig?.maxDrawdownPct ?? 3.5}% · {(grid?.trailing_profit_lock ?? cfg?.gridConfig?.trailingLock ?? true) ? '追踪锁盈' : '常规止盈'} · ±12% 双币移仓 · 30m 闲置归集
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
                  {liveHl?.reason || `未配置公开地址。运行一次 ${isGridMode ? 'grid_bot.py' : 'allocate.py / bot.py'} 或在上方输入 0x 地址即可读取实时数据。`}
                </p>
              ) : (
                <dl className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2 text-sm">
                  <div>
                    <dt className="text-xs text-slate-400">当前账户地址</dt>
                    <dd className="font-mono text-xs text-slate-200 truncate mt-1">{liveHl.address}</dd>
                  </div>
                  <div>
                    <dt className="text-xs text-slate-400">
                      {liveHl.secondaryCoin && liveHl.secondaryMarkPx
                        ? `${gridCoin} / ${liveHl.secondaryCoin} 标价 · 可提现`
                        : 'ETH / BTC 标价 · 可提现'}
                    </dt>
                    <dd className="font-mono tabular-nums text-slate-100 mt-1">
                      {liveHl.secondaryCoin && liveHl.secondaryMarkPx
                        ? `$${liveHl.ethMarkPx?.toFixed(1)} / $${liveHl.secondaryMarkPx.toFixed(1)} · $${liveHl.withdrawable?.toFixed(2)}`
                        : `$${liveHl.ethMarkPx?.toFixed(1)} / $${(liveHl.btcMarkPx ?? 0).toFixed(0)} · $${liveHl.withdrawable?.toFixed(2)}`}
                    </dd>
                  </div>
                  {collectLiveHlAssetRows(liveHl, {
                    isGridMode,
                    primaryGridCoin: gridCoin,
                    secondaryGridCoin: grid?.secondary_coin ?? cfg?.gridConfig?.secondaryCoin,
                  }).map((row) => (
                    <div key={row.coin}>
                      <dt className="text-xs text-slate-400">{row.coin} 永续仓位 / 浮盈</dt>
                      <dd className="font-mono tabular-nums text-slate-100 mt-1">
                        {row.leg && Math.abs(row.leg.szi) > 0
                          ? `${row.leg.szi.toFixed(row.sizeDecimals)} ${row.coin} @ $${row.leg.entryPx.toFixed(row.priceDecimals)} (${row.leg.unrealizedPnl >= 0 ? '+' : ''}$${row.leg.unrealizedPnl.toFixed(2)})`
                          : `当前无 ${row.coin} 持仓`}
                      </dd>
                    </div>
                  ))}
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
                  : `您可以直接点击上方「${actionMetaMap.deploy.buttonLabel}」启动部署与守护，此处将每 ${isGridMode ? '10' : '30'} 秒自动同步真实资产、盈亏与成交日志。`}
              </p>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
