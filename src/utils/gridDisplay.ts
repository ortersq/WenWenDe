import type {
  ActionName,
  GridStatePayload,
  LiveHlPositionLeg,
  LiveHlResponse,
} from '../types/terminal';

export interface GridCapitalPreview {
  estTotalUsd: number;
  estReserveUsd: number;
  estHlUsd: number;
  hlUtilizationPct: number;
  primaryUsd: number;
  secondaryUsd: number;
  hasSecondary: boolean;
}

export function computeGridCapitalPreview(params: {
  totalPortfolioUsd: number | null;
  reserveCfg: 'lean' | 'auto';
  primaryAllocPct: number;
  secondaryCoin: string;
}): GridCapitalPreview {
  const estTotalUsd =
    params.totalPortfolioUsd !== null && Number.isFinite(params.totalPortfolioUsd) && params.totalPortfolioUsd > 100
      ? params.totalPortfolioUsd
      : 1550;

  const estReserveUsd =
    params.reserveCfg === 'lean'
      ? Math.max(45, Math.min(110, estTotalUsd * 0.055))
      : Math.max(15, Math.min(600, estTotalUsd * 0.32));

  const estHlUsd = Math.max(0, estTotalUsd - estReserveUsd);
  const hlUtilizationPct = estTotalUsd > 0 ? (estHlUsd / estTotalUsd) * 100 : 0;
  const hasSecondary = Boolean(params.secondaryCoin && params.secondaryCoin.toUpperCase() !== 'NONE');
  const clampedPrimary = Math.max(50, Math.min(100, params.primaryAllocPct));
  const primaryUsd = hasSecondary ? estHlUsd * (clampedPrimary / 100) : estHlUsd;
  const secondaryUsd = hasSecondary ? Math.max(0, estHlUsd - primaryUsd) : 0;

  return {
    estTotalUsd,
    estReserveUsd,
    estHlUsd,
    hlUtilizationPct,
    primaryUsd,
    secondaryUsd,
    hasSecondary,
  };
}

export function formatGridRegimeTag(regimeStyle?: string, efficiencyRatio?: number): string {
  const clean = (regimeStyle || '').trim().toUpperCase();
  const label =
    clean === 'CHOP'
      ? '震荡加密'
      : clean === 'TREND'
        ? '趋势宽防'
        : clean === 'BALANCED'
          ? '均衡'
          : '';
  const hasEr = typeof efficiencyRatio === 'number' && Number.isFinite(efficiencyRatio);
  if (label && hasEr) return `${label} (ER ${efficiencyRatio.toFixed(2)})`;
  if (label) return label;
  if (hasEr) return `ER ${efficiencyRatio.toFixed(2)}`;
  return '';
}

export function formatDdThrottleTag(
  zone?: string,
  leverageScale?: number,
  autoResume?: boolean,
): string {
  const clean = (zone || 'FULL').trim().toUpperCase();
  if (clean === 'HARD_STOP') return '触发硬止损熔断';
  if (clean === 'DEFENSIVE') {
    const scale = typeof leverageScale === 'number' && Number.isFinite(leverageScale) ? leverageScale : 0.45;
    return `防御减仓 ${scale.toFixed(2)}x`;
  }
  if (clean === 'SOFT_THROTTLE') {
    const scale = typeof leverageScale === 'number' && Number.isFinite(leverageScale) ? leverageScale : 0.7;
    return `软降档 ${scale.toFixed(2)}x`;
  }
  return autoResume ? '正常 1.00x · 2h自恢复' : '正常 1.00x';
}

export function resolveGridPairDisplayLabel(
  primaryCoin: string,
  grid?: GridStatePayload | null,
): string {
  const base = (grid?.coin || primaryCoin || 'ETH').trim().toUpperCase();
  if (grid?.dual_active && grid?.secondary_coin) {
    return `${base}+${grid.secondary_coin.trim().toUpperCase()}`;
  }
  if (grid?.secondary_grid?.coin) {
    return `${base}+${grid.secondary_grid.coin.trim().toUpperCase()}`;
  }
  return base;
}

export interface ActionCopyMeta {
  title: string;
  subtitle: string;
  confirmText: string;
  buttonLabel: string;
}

export function resolveActionMeta(
  action: ActionName,
  params: {
    isGridMode: boolean;
    gridPairLabel: string;
    reserveCfg: 'lean' | 'auto';
    estimatedReserveUsd: number;
  },
): ActionCopyMeta {
  if (params.isGridMode) {
    const pair = params.gridPairLabel || 'ETH+PAXG';
    const reserveDesc =
      params.reserveCfg === 'lean'
        ? `精简安全垫 (~$${Math.round(params.estimatedReserveUsd)} 含 Gas，94% 投入 Hyperliquid)`
        : '稳健安全垫 (留存 32% USDC)';

    switch (action) {
      case 'deploy':
        return {
          title: '一键执行 · 补齐挂单 / 资金归集',
          subtitle: `按 ${reserveDesc} 自动整理 Arbitrum 与 Hyperliquid 资金，部署 ${pair} 纯 Maker 网格（0.35%+ 微格距 · ER 自适应 · WS 秒级唤醒）并启动 24 小时守护。`,
          confirmText: `确认按当前配置归集闲置资金并启动 ${pair} 纯 Maker 动态网格与 24 小时守护？`,
          buttonLabel: '一键执行 / 同步部署',
        };
      case 'emergency':
        return {
          title: '黑天鹅 / 极端行情一键撤防',
          subtitle: `立即暂停 24 小时守护进程，撤消 Hyperliquid 全部挂单并以可控滑点平掉 ${pair} 全部持仓，彻底清零合约敞口。`,
          confirmText: `高危确认：将立即撤销全部网格挂单并全平 ${pair} 合约持仓（同时暂停守护进程）！确定执行吗？`,
          buttonLabel: '一键撤单平仓',
        };
      case 'restart':
        return {
          title: '一键重置网格 · 重置峰值并重开',
          subtitle: `撤销旧挂单、清平当前 ${pair} 合约仓位并重置历史回撤峰值基线，按当前总净值与最新市价重建动态网格并重启守护。`,
          confirmText: `确认撤单清仓 ${pair}、重置峰值基线，并按当前总资产与最新市价重启纯 Maker 动态网格？`,
          buttonLabel: '重置基线并重开',
        };
      case 'full_deploy_restart':
        return {
          title: '切换策略模式并全面部署重启',
          subtitle: '写入选定策略参数，平掉旧头寸并重建组合持仓，同时重启 24 小时守护进程。',
          confirmText: '确认写入选定策略配置、清空旧仓位并全面重启守护进程？',
          buttonLabel: '确认全面部署并重启',
        };
    }
  }

  switch (action) {
    case 'deploy':
      return {
        title: '一键执行 · 建仓 / 追加投入',
        subtitle:
          '只需转入 USDC 即可全自动完成：自动维护 $5~$10 ETH Gas、按总资金自适应预留追保 USDC（$25~$250），其余资金按目标比例缺口优先建仓/补投、自适应对冲并启动 24h 守护。',
        confirmText:
          '确认执行一键建仓 / 追加资金（自动维护 ETH Gas + 自适应追保 USDC）并启动 24 小时守护机器人？',
        buttonLabel: '一键执行',
      };
    case 'emergency':
      return {
        title: '黑天鹅 / 极端行情一键避险',
        subtitle:
          '立即暂停守护机器人，以市场可成交滑点全平 Hyperliquid 全部空单、撤出 Uniswap V3 LP 并将全部代币换回安全 USDC，彻底清零敞口。',
        confirmText:
          '高危确认：将立即全平所有合约空单并撤出 LP 全部换回 USDC（同时暂停 24 小时机器人）！确定执行吗？',
        buttonLabel: '一键避险平仓',
      };
    case 'restart':
      return {
        title: '一键重新开始 · 清仓并重开',
        subtitle:
          '先安全撤出全部旧池并平掉旧空单，清空旧 NFT 与旧基线后，按当前钱包 + HL 总资金及最新市价（含已保存的主池配置）重新建仓开单并重启守护。',
        confirmText:
          '确认清空全部现有仓位并按当前总资产、最新市价与当前选择的交易对重新建仓开单吗？',
        buttonLabel: '一键重新开始',
      };
    case 'full_deploy_restart':
      return {
        title: '一键全面部署并重启 (LP_POOL_PAIR + 高收益杠铃)',
        subtitle:
          '写入最新 LP 主池、资金压缩比例、下破防线与杠铃突破参数，自动清仓旧头寸与旧基线，按新组合全量分配并启动 24 小时守护。',
        confirmText:
          '确认立即写入当前选择的 LP_POOL_PAIR 与杠铃策略参数、清空旧仓位与基线并完成全自动建仓与守护重启？',
        buttonLabel: '一键全面部署并重启',
      };
  }
}

export interface LiveHlCoinLegRow {
  coin: string;
  leg: LiveHlPositionLeg | null;
  priceDecimals: number;
  sizeDecimals: number;
}

export function collectLiveHlAssetRows(
  liveHl: LiveHlResponse | null,
  options: {
    isGridMode: boolean;
    primaryGridCoin?: string;
    secondaryGridCoin?: string | null;
  },
): LiveHlCoinLegRow[] {
  if (!liveHl || !liveHl.configured || liveHl.error) return [];

  const positions = liveHl.positions || {};
  const orderedCoins: string[] = [];
  const pushCoin = (c?: string | null) => {
    const clean = (c || '').trim().toUpperCase();
    if (!clean || clean === 'NONE' || orderedCoins.includes(clean)) return;
    orderedCoins.push(clean);
  };

  if (options.isGridMode) {
    pushCoin(options.primaryGridCoin || 'ETH');
    pushCoin(options.secondaryGridCoin);
    pushCoin(liveHl.secondaryCoin);
    pushCoin('ETH');
    pushCoin('BTC');
  } else {
    pushCoin('ETH');
    pushCoin('BTC');
    pushCoin(liveHl.barbellCoin);
  }

  for (const key of Object.keys(positions)) {
    const leg = positions[key];
    if (leg && Math.abs(leg.szi) > 0) {
      pushCoin(key);
    }
  }

  return orderedCoins.map((coin) => {
    const leg =
      positions[coin] ??
      (coin === 'ETH' ? (liveHl.ethPosition ?? null) : coin === 'BTC' ? (liveHl.btcPosition ?? null) : null);
    const priceDecimals = coin === 'BTC' ? 0 : coin === 'HYPE' || coin === 'SOL' ? 2 : 1;
    const sizeDecimals = coin === 'BTC' ? 5 : coin === 'PAXG' ? 3 : 4;
    return { coin, leg, priceDecimals, sizeDecimals };
  });
}
