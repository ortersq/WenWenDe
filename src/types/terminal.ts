export interface ServerConfigStatus {
  dryRun: boolean;
  pollIntervalSeconds: number;
  gridPollSeconds?: number;
  hasDashboardPassword?: boolean;
  rpcConfigured: boolean;
  rpcIsEthMainnetError: boolean;
  hasArbPrivateKey: boolean;
  unifiedKeyMode: boolean;
  hasHlMainAddress: boolean;
  hlMainAddress: string | null;
  hasHlAgentKey: boolean;
  hasExplicitAgentKey: boolean;
  hasTgConfig: boolean;
  ethUsdcNftId: string;
  usdcUsdtNftId: string;
  initialCapitalUsd: number;
  allocPcts: {
    stable: number;
    hedgedLp: number;
    hlMargin: number;
  };
  rebalanceThresholdCfg?: string;
  rebalanceThresholdUsd: number | null;
  ethRangePct?: string;
  ethRangeProfile?: string;
  stableRangePct?: number;
  autoCompound?: boolean;
  autoCompoundMinUsd?: number;
  autoSweepIdle?: boolean;
  autoRecenter?: boolean;
  outOfRangeConfirmSeconds?: number;
  autoBlackSwanExit?: boolean;
  autoMarginRescueRatio?: number;
  autoMarginEmergencyRatio?: number;
  maxDailyTrades?: number;
  autoGasTopup?: boolean;
  gasMinUsd?: number;
  gasTargetUsd?: number;
  idleUsdcReserveCfg?: string;
  idleUsdcReserveUsd?: number;
  hlCrossLeverageCfg?: string;
  autoCapitalAdapt?: boolean;
  hlMakerFirst?: boolean;
  ethRangeFundingGuard?: boolean;
  hasFallbackRpc?: boolean;
  lpPoolPair?: LpPoolPair;
  lpCapitalEfficiency?: LpEfficiencyMode;
  downOorConfirmSeconds?: number;
  strategyMode?: 'lp_hedge' | 'hl_grid';
  barbellConfig?: BarbellConfigPayload;
  gridConfig?: {
    coin: string;
    secondaryCoin: string;
    primaryAllocPct: number;
    reserveCfg: string;
    levels: number;
    stepPctCfg: string;
    maxLeverage: number;
    maxDrawdownPct: number;
    innerDense: boolean;
    trailingLock: boolean;
    autoResume: boolean;
  };
}

export type LpPoolPair = 'ETH_USDC' | 'WBTC_USDC' | 'WBTC_ETH';
export type LpEfficiencyMode = 'standard' | 'high';
export type BarbellCoin = 'SOL' | 'BTC' | 'ETH' | 'PAXG' | 'HYPE';

export interface BarbellConfigPayload {
  enabled: boolean;
  allocPct: number;
  coin: BarbellCoin;
  leverage: number;
  lookback: number;
  stopAtr: number;
  trailAtr: number;
  maxLossPct: number;
}

export interface LpProfileUpdatePayload {
  poolPair: LpPoolPair;
  efficiencyMode: LpEfficiencyMode;
  downOorConfirmSeconds?: number;
  barbellEnabled?: boolean;
  barbellAllocPct?: number;
  barbellCoin?: BarbellCoin;
  barbellLeverage?: number;
}

export interface LpProfileUpdateResponse {
  ok: boolean;
  requiresRestart: boolean;
  message: string;
  config: {
    lpPoolPair: LpPoolPair;
    lpCapitalEfficiency: LpEfficiencyMode;
    allocPcts: {
      stable: number;
      hedgedLp: number;
      hlMargin: number;
    };
    downOorConfirmSeconds: number;
    barbell?: BarbellConfigPayload;
  };
}

export interface FullDeployRestartResponse {
  task: ActionTaskState;
  config: LpProfileUpdateResponse['config'];
}

export interface DeployGridPayload {
  coin?: string;
  secondaryCoin?: string;
  primaryAllocPct?: number;
  reserveCfg?: string;
  levels?: number;
  stepPctCfg?: string;
  maxLeverage?: number;
  maxDrawdownPct?: number;
  innerDense?: boolean;
  trailingLock?: boolean;
  autoResume?: boolean;
}

export interface GridConfigSummary {
  coin: string;
  secondaryCoin: string;
  primaryAllocPct: number;
  reserveCfg: string;
  levels: number;
  stepPctCfg: string;
  maxLeverage: number;
  maxDrawdownPct: number;
  innerDense: boolean;
  trailingLock: boolean;
  autoResume: boolean;
}

export interface DeployGridResponse {
  task: ActionTaskState;
  message: string;
  gridConfig: GridConfigSummary;
}

export interface GridProfileUpdatePayload {
  secondaryCoin: string;
  primaryAllocPct: number;
  reserveCfg: string;
  levels: number;
  stepPctCfg: string;
  maxLeverage: number;
  maxDrawdownPct: number;
  innerDense: boolean;
  trailingLock: boolean;
  autoResume: boolean;
}

export interface GridProfileUpdateResponse {
  ok: boolean;
  message: string;
  gridConfig: GridConfigSummary;
}

export interface GridOrderSummary {
  side: string;
  px: number;
  sz: number;
}

export interface SecondaryGridStatePayload {
  coin: string;
  alloc_pct: number;
  budget_usd: number;
  mark_px: number;
  szi: number;
  entry_px: number;
  unrealized_pnl: number;
  anchor_px: number;
  band_lower: number;
  band_upper: number;
  buy_step_pct: number;
  sell_step_pct: number;
  trend_bias: string;
  regime_style?: string;
  efficiency_ratio?: number;
  open_buy_orders: number;
  open_sell_orders: number;
  fills_24h: number;
  realized_pnl_24h_usd: number;
  maker_fees_24h_usd: number;
  guard?: string;
  status_note?: string;
  orders?: GridOrderSummary[];
}

export interface GridStatePayload {
  coin: string;
  dual_active?: boolean;
  secondary_coin?: string | null;
  ws_connected?: boolean;
  ws_fill_triggers?: number;
  inner_dense?: boolean;
  trailing_profit_lock?: boolean;
  trailing_lock_count?: number;
  auto_resume?: boolean;
  dd_throttle_zone?: string;
  dd_leverage_scale?: number;
  regime_style?: string;
  efficiency_ratio?: number;
  anchor_px: number;
  band_lower: number;
  band_upper: number;
  base_step_pct: number;
  buy_step_pct: number;
  sell_step_pct: number;
  trend_bias: string;
  annual_vol_pct: number;
  atr_4h_pct: number;
  max_leverage: number;
  max_drawdown_pct: number;
  peak_equity_usd: number;
  drawdown_pct: number;
  open_buy_orders: number;
  open_sell_orders: number;
  fills_24h: number;
  realized_pnl_24h_usd: number;
  maker_fees_24h_usd: number;
  status_note?: string;
  orders?: GridOrderSummary[];
  secondary_grid?: SecondaryGridStatePayload | null;
}

export interface BarbellStatePayload {
  enabled: boolean;
  coin: string;
  alloc_pct: number;
  budget_usd: number;
  leverage: number;
  szi: number;
  entry_px: number;
  mark_px: number;
  unrealized_pnl: number;
  liquidation_px?: number | null;
  stop_px?: number;
  peak_px?: number;
  trough_px?: number;
  donchian_high?: number;
  donchian_low?: number;
  atr?: number;
  ema_fast?: number;
  ema_slow?: number;
  trend_bias?: string;
  cooldown_until_ts?: number;
  cooldown_remaining_sec?: number;
  status_note?: string;
}

export interface BotStatePayload {
  timestamp?: string;
  strategy_mode?: 'lp_hedge' | 'hl_grid';
  lp_pool_pair?: LpPoolPair;
  mode?: string;
  status?: string;
  wallet_address?: string;
  guard_status?: string;
  effective_threshold_usd?: number;
  trades_24h?: number;
  eth_usdc_nft_id?: number;
  usdc_usdt_nft_id?: number;
  target_short_eth?: number;
  grid?: GridStatePayload;
  barbell?: BarbellStatePayload;
  automation?: {
    lp_pool_pair?: LpPoolPair;
    lp_pool_label?: string;
    lp_capital_efficiency?: LpEfficiencyMode;
    down_oor_confirm_sec?: number;
    effective_oor_confirm_sec?: number;
    downside_lock_hold?: boolean;
    eth_range_cfg?: string;
    eth_range_profile?: string;
    eth_range_funding_guard?: boolean;
    eth_range_trend_bias?: string;
    eth_range_lower_pct?: number;
    eth_range_upper_pct?: number;
    hl_maker_first?: boolean;
    maker_orders_24h?: number;
    maker_saved_usd_24h?: number;
    active_rpc_host?: string;
    rebalance_threshold_cfg?: string;
    effective_threshold_reason?: string;
    idle_reserve_cfg?: string;
    adaptive_reserve_usd?: number;
    idle_reserve_reason?: string;
    hl_cross_leverage_cfg?: string;
    hl_lev_reason?: string;
    auto_capital_adapt?: boolean;
    alloc_pcts?: {
      stable?: number;
      hedged_lp?: number;
      hl_margin?: number;
    };
    stable_range_pct?: number;
    auto_compound?: boolean;
    auto_compound_min_usd?: number;
    auto_sweep_idle?: boolean;
    auto_recenter?: boolean;
    auto_black_swan_exit?: boolean;
    anti_whipsaw_hold?: boolean;
    anti_whipsaw_reason?: string;
    oor_hysteresis_hold?: boolean;
    pre_recenter_hold?: boolean;
    required_threshold_usd?: number;
    last_trade_side?: string;
    shock_hold?: boolean;
    price_move_30m_pct?: number;
    price_move_2h_pct?: number;
    out_of_range_seconds?: number;
    out_of_range_confirm_sec?: number;
    recenters_24h?: number;
    margin_rescue_ratio_pct?: number;
    margin_emergency_ratio_pct?: number;
    barbell_enabled?: boolean;
    barbell_coin?: string;
    barbell_budget_usd?: number;
  };
  pnl?: {
    initial_capital_usd: number;
    total_portfolio_usd: number;
    net_pnl_usd: number;
    net_pnl_pct: number;
    lp_realized_pnl_usd?: number;
    total_unclaimed_fees_usd: number;
    eth_lp_fees_usd: number;
    stable_pool_fees_usd: number;
    hl_unrealized_pnl_usd: number;
    barbell_unrealized_pnl_usd?: number;
    grid_realized_24h_usd?: number;
    arb_gas_eth: number;
    arb_idle_usdc: number;
    arb_idle_usdt?: number;
    arb_idle_weth?: number;
    arb_idle_wbtc?: number;
    arb_idle_total_usd?: number;
  };
  uniswap?: {
    nft_id: number;
    pair?: LpPoolPair;
    label?: string;
    btc_amt?: number;
    eth_amt: number;
    usdc_amt: number;
    lp_value_usd: number;
    eth_price: number;
    price_lower: number;
    price_upper: number;
    in_range: boolean;
    unclaimed_fees_btc?: number;
    unclaimed_fees_eth: number;
    unclaimed_fees_usdc: number;
  };
  stable_pool?: {
    nft_id?: number;
    amount0?: number;
    amount1?: number;
    sym0?: string;
    sym1?: string;
    price?: number;
    in_range?: boolean;
    value_usd?: number;
    unclaimed_fees_usd?: number;
  };
  hyperliquid?: {
    account_val: number;
    lp_account_val?: number;
    margin_ratio_pct: number;
    total_margin_ratio_pct?: number;
    isolated_margin_usd?: number;
    notional_leverage?: number;
    cross_leverage_cap?: number;
    liq_distance_pct?: number | null;
    eth_szi: number;
    btc_szi?: number;
    entry_px?: number;
    unrealized_pnl?: number;
    liquidation_px?: number | null;
    mark_px: number;
    btc_mark_px?: number;
    annual_funding_pct: number;
    avg_funding_24h_pct?: number;
    funding_24h_usd?: number | null;
    cum_funding_since_open?: number | null;
    cum_funding_all_time?: number | null;
    positions?: {
      ETH?: {
        szi: number;
        entry_px: number;
        mark_px: number;
        unrealized_pnl: number;
        liquidation_px: number | null;
        annual_funding_pct: number;
      };
      BTC?: {
        szi: number;
        entry_px: number;
        mark_px: number;
        unrealized_pnl: number;
        liquidation_px: number | null;
        annual_funding_pct: number;
      };
    };
  };
  delta?: {
    delta_eth: number;
    delta_btc?: number;
    delta_usd: number;
  };
}

export interface LogFileMeta {
  totalBytes: number;
  totalLines: number;
  chunkCount: number;
  maxChunkBytes: number;
}

export type RebalanceZone = 'normal' | 'elevated' | 'frequent';

export interface DailyRebalancePoint {
  date: string;
  label: string;
  rebalanceCount: number;
  recenterCount: number;
  totalCount: number;
  zone: RebalanceZone;
}

export interface PnlAttributionPoint {
  ts: number;
  timeLabel: string;
  lpRealizedPnl: number;
  hlUnrealizedPnl: number;
  netPnl: number;
  totalPortfolio: number;
  unclaimedFees: number | null;
}

export interface TerminalAnalyticsPayload {
  dailyRebalances: DailyRebalancePoint[];
  rebalanceSummary: {
    days: number;
    totalRebalances7d: number;
    totalRecenters7d: number;
    avgDailyRebalances: number;
    todayRebalances: number;
    normalMaxDaily: number;
    frequentMinDaily: number;
  };
  pnlHistory: PnlAttributionPoint[];
}

export interface RecenterDiagnosticEvent {
  ts: number;
  timeLabel: string;
  date: string;
  kind: 'eth_recenter' | 'stable_recenter';
  triggerReason: string;
  oldNftId: number | null;
  newNftId: number | null;
  swapNotionalUsd: number;
  hlAlignNotionalUsd: number;
  collectedFeesUsd: number;
  gasUsd: number;
  gasEth: number;
  slippageUsd: number;
  totalWearUsd: number;
  isEstimated: boolean;
}

export interface DailyNetReturnPoint {
  date: string;
  label: string;
  dailyNetPnlUsd: number;
  cumulativeNetPnlUsd: number;
  activeEpochNetPnlUsd: number | null;
  endingPortfolioUsd: number | null;
  feeIncomeUsd: number;
  recenterCount: number;
  rebalanceCount: number;
  recenterGasUsd: number;
  recenterSlippageUsd: number;
  recenterWearUsd: number;
  hasData: boolean;
}

export interface LogDiagnosticsSummary {
  days: number;
  startDate: string;
  endDate: string;
  totalLogLines: number;
  totalRecenters: number;
  ethRecenters: number;
  stableRecenters: number;
  manualRestarts: number;
  avgDailyRecenters: number;
  avgRecenterIntervalHours: number | null;
  recenterFrequencyLevel: 'low' | 'optimal' | 'high';
  totalFeeIncomeUsd: number;
  claimedCompoundFeesUsd: number;
  recenterCollectedFeesUsd: number;
  activeUnclaimedFeesUsd: number;
  compoundCount: number;
  totalRecenterGasUsd: number;
  totalRecenterGasEth: number;
  totalRecenterSlippageUsd: number;
  totalRecenterWearUsd: number;
  measuredRecenterCount: number;
  estimatedRecenterCount: number;
  totalHedgeTrades: number;
  estimatedHedgeCostUsd: number;
  makerOrderCount: number;
  takerOrderCount: number;
  makerSharePct: number | null;
  totalSavedVsTakerUsd: number;
  periodNetPnlUsd: number;
  activeEpochNetPnlUsd: number | null;
  feeMinusRecenterWearUsd: number;
  feeToWearRatio: number | null;
}

export interface LogDiagnosticsReport {
  generatedAt: string;
  summary: LogDiagnosticsSummary;
  dailySeries: DailyNetReturnPoint[];
  recenterEvents: RecenterDiagnosticEvent[];
  insights: string[];
}

export interface ServerStatusResponse {
  serverTime: string;
  envExists: boolean;
  config: ServerConfigStatus;
  botState: BotStatePayload | null;
  botStateUpdatedAt: string | null;
  logs: string[];
  logMeta?: LogFileMeta;
  analytics?: TerminalAnalyticsPayload;
  logDiagnostics?: LogDiagnosticsReport;
}

export interface LiveHlPositionLeg {
  szi: number;
  entryPx: number;
  unrealizedPnl: number;
  liquidationPx: number | null;
}

export interface LiveHlResponse {
  configured: boolean;
  address?: string;
  reason?: string;
  error?: string;
  fetchedAt?: string;
  accountValue?: number;
  marginUsed?: number;
  marginRatioPct?: number;
  totalMarginRatioPct?: number;
  isolatedMarginUsd?: number;
  withdrawable?: number;
  ethMarkPx?: number;
  btcMarkPx?: number;
  annualFundingPct?: number;
  btcAnnualFundingPct?: number;
  ethPosition?: LiveHlPositionLeg | null;
  btcPosition?: LiveHlPositionLeg | null;
  secondaryCoin?: string | null;
  secondaryMarkPx?: number | null;
  barbellCoin?: string | null;
  barbellMarkPx?: number | null;
  barbellPosition?: LiveHlPositionLeg | null;
  positions?: {
    ETH?: LiveHlPositionLeg | null;
    BTC?: LiveHlPositionLeg | null;
    [coin: string]: LiveHlPositionLeg | null | undefined;
  };
}

export interface AuthStateResponse {
  envPasswordConfigured: boolean;
  needsSetup: boolean;
}

export type ActionName = 'deploy' | 'emergency' | 'restart' | 'full_deploy_restart';

export interface ActionTaskState {
  id: string;
  action: ActionName;
  status: 'running' | 'succeeded' | 'failed';
  startedAt: string;
  finishedAt: string | null;
  exitCode: number | null;
  outputLines: string[];
}

export type MarketCoin = 'ETH' | 'BTC';
export type MarketRange = '24h' | '7d' | '30d';

export interface MarketCandle {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface AssetMarketSnapshot {
  coin: MarketCoin;
  markPx: number;
  prevDayPx: number;
  dayChangePct: number;
  annualFundingPct: number;
  dayVolumeUsd: number;
}

export interface MarketTrendResponse {
  coin: MarketCoin;
  range: MarketRange;
  interval: '1h' | '4h' | '1d';
  fetchedAt: string;
  sourceLabel?: string;
  snapshots: Record<MarketCoin, AssetMarketSnapshot>;
  candles: MarketCandle[];
}
