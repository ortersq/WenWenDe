import { useMemo, useState } from 'react';
import { Activity, Coins, Gauge, ShieldCheck } from 'lucide-react';
import type {
  LiveHlResponse,
  LogDiagnosticsReport,
  ServerStatusResponse,
} from '../types/terminal';
import {
  computeStrategyHealthMetrics,
  SIMULATOR_WIDTH_OPTIONS,
  simulateWidthEconomics,
  type SimulatorWidthPct,
} from '../utils/strategySimulator';

interface StrategyHealthMatrixProps {
  status: ServerStatusResponse | null;
  liveHl: LiveHlResponse | null;
  logDiagnostics: LogDiagnosticsReport | null;
}

function getDefaultWidth(cfg?: string, lowerPct?: number | null): SimulatorWidthPct {
  if (typeof lowerPct === 'number' && lowerPct > 0) {
    let closest: SimulatorWidthPct = 6;
    let bestDiff = Number.POSITIVE_INFINITY;
    for (const w of SIMULATOR_WIDTH_OPTIONS) {
      const diff = Math.abs(w - lowerPct);
      if (diff < bestDiff) {
        bestDiff = diff;
        closest = w;
      }
    }
    return closest;
  }
  const num = Number(cfg);
  if (Number.isFinite(num) && num > 0) {
    const pct = num <= 1 ? num * 100 : num;
    let closest: SimulatorWidthPct = 6;
    let bestDiff = Number.POSITIVE_INFINITY;
    for (const w of SIMULATOR_WIDTH_OPTIONS) {
      const diff = Math.abs(w - pct);
      if (diff < bestDiff) {
        bestDiff = diff;
        closest = w;
      }
    }
    return closest;
  }
  return 6;
}

export function StrategyHealthMatrix({
  status,
  liveHl,
  logDiagnostics,
}: StrategyHealthMatrixProps) {
  const health = useMemo(
    () => computeStrategyHealthMetrics({ status, liveHl, logDiagnostics }),
    [status, liveHl, logDiagnostics],
  );

  const botAuto = status?.botState?.automation;
  const cfg = status?.config;
  const [selectedWidth, setSelectedWidth] = useState<SimulatorWidthPct>(() =>
    getDefaultWidth(cfg?.ethRangePct, health.rangeLowerPct),
  );
  const [fundingAprSlider, setFundingAprSlider] = useState<number>(() =>
    Math.max(-30, Math.min(30, Math.round(health.currentFundingAprPct ?? 10))),
  );

  const simCapital = health.activeCapitalUsd >= 100 ? health.activeCapitalUsd : 1500;
  const lpAllocPct = botAuto?.alloc_pcts?.hedged_lp ?? cfg?.allocPcts.hedgedLp ?? 68;
  const makerEnabled = botAuto?.hl_maker_first ?? cfg?.hlMakerFirst ?? true;

  const observedBpsAt11 = useMemo(() => {
    if (health.lpDailyFeeUsd !== null && simCapital > 0) {
      const curLpUsd = Math.max(50, simCapital * (lpAllocPct / 100));
      const curWidth = health.rangeLowerPct && health.rangeLowerPct >= 3 ? health.rangeLowerPct : 6;
      const rawBps = (health.lpDailyFeeUsd / curLpUsd) * 10000;
      const normBps = rawBps / Math.pow(11 / curWidth, 0.9);
      return Math.max(10, Math.min(80, normBps));
    }
    return 24;
  }, [health.lpDailyFeeUsd, health.rangeLowerPct, lpAllocPct, simCapital]);

  const simResult = useMemo(
    () =>
      simulateWidthEconomics({
        capitalUsd: simCapital,
        lpAllocationPct: lpAllocPct,
        widthPct: selectedWidth,
        annualFundingPct: fundingAprSlider,
        baselineDailyFeeBpsAt11Pct: observedBpsAt11,
        makerEnabled,
      }),
    [simCapital, lpAllocPct, selectedWidth, fundingAprSlider, observedBpsAt11, makerEnabled],
  );

  const trendLabel =
    health.trendBias === 'BULLISH'
      ? '偏多上移'
      : health.trendBias === 'BEARISH'
        ? '偏空下移'
        : '中性均衡';

  const fundingStatusText =
    health.fundingCarryStatus === 'guard'
      ? '深负费率护栏触发 (已切宽带)'
      : health.fundingCarryStatus === 'paying'
        ? '空单净贴水支付 (已抬升阈值)'
        : health.fundingCarryStatus === 'earning'
          ? '空单净赚正资金费率'
          : '中性温和 Carry';

  return (
    <section
      aria-label="收益摩擦健康矩阵与区间回本模拟器"
      className="rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-6"
    >
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 pb-3 border-b border-slate-800">
        <div>
          <h2 className="text-base font-semibold text-slate-100">
            收益摩擦健康矩阵与区间回本模拟
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            实时对比 LP 手续费产出、Hyperliquid 资金费率 Carry、调仓重开磨损及 Maker ALO 省费执行表现
          </p>
        </div>
        <div className="text-xs font-mono tabular-nums text-slate-400">
          {health.rangeLowerPct !== null && health.rangeUpperPct !== null
            ? `当前区间 -${health.rangeLowerPct.toFixed(1)}% / +${health.rangeUpperPct.toFixed(1)}% (${trendLabel})`
            : `趋势模型：${trendLabel}`}
          {botAuto?.active_rpc_host ? ` · RPC ${botAuto.active_rpc_host}` : ''}
        </div>
      </div>

      {/* Part A: 4-Column Yield vs Friction Health Matrix */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        {/* Metric 1: LP Fee Contribution */}
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>LP 手续费年化贡献</span>
            <Coins className="h-3.5 w-3.5 text-emerald-400" />
          </div>
          <div className="text-xl font-bold font-mono tabular-nums text-emerald-400">
            {health.lpFeeAprPct !== null ? `+${health.lpFeeAprPct.toFixed(1)}%` : '--'}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-400">
            {health.lpDailyFeeUsd !== null
              ? `日均收租 $${health.lpDailyFeeUsd.toFixed(2)}/天`
              : '等待累计手续费样本'}
            {health.netStrategyAprPct !== null
              ? ` · 净APR ${health.netStrategyAprPct >= 0 ? '+' : ''}${health.netStrategyAprPct.toFixed(1)}%`
              : ''}
          </div>
        </div>

        {/* Metric 2: HL Funding Carry */}
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>HL 资金费率 Carry</span>
            <Activity
              className={`h-3.5 w-3.5 ${
                health.currentFundingAprPct === null
                  ? 'text-slate-400'
                  : health.currentFundingAprPct >= 0
                    ? 'text-emerald-400'
                    : 'text-amber-400'
              }`}
            />
          </div>
          <div
            className={`text-xl font-bold font-mono tabular-nums ${
              health.currentFundingAprPct === null
                ? 'text-slate-200'
                : health.currentFundingAprPct >= 0
                  ? 'text-emerald-400'
                  : 'text-rose-400'
            }`}
          >
            {health.currentFundingAprPct !== null
              ? `${health.currentFundingAprPct >= 0 ? '+' : ''}${health.currentFundingAprPct.toFixed(1)}%`
              : '--'}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-400">
            {health.avg24hFundingAprPct !== null
              ? `24h均 ${health.avg24hFundingAprPct >= 0 ? '+' : ''}${health.avg24hFundingAprPct.toFixed(1)}%`
              : fundingStatusText}
            {health.funding24hUsd !== null
              ? ` · 24h ${health.funding24hUsd >= 0 ? '+' : '-'}$${Math.abs(health.funding24hUsd).toFixed(2)}`
              : ''}
          </div>
        </div>

        {/* Metric 3: Rebalance & Recenter Wear Drag */}
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>重开与对冲年化磨损</span>
            <Gauge className="h-3.5 w-3.5 text-amber-400" />
          </div>
          <div className="text-xl font-bold font-mono tabular-nums text-slate-100">
            {health.wearDragAprPct !== null ? `-${health.wearDragAprPct.toFixed(1)}%` : '--'}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-400">
            {health.dailyWearUsd !== null
              ? `日均磨损 $${health.dailyWearUsd.toFixed(2)}`
              : '零额外磨损'}
            {health.feeToWearRatio !== null ? ` · 费损比 ${health.feeToWearRatio.toFixed(1)}x` : ''}
            {health.preRecenterHold
              ? ' · 重开前防抵消锁中'
              : health.oorHysteresisHold
                ? ' · 0.3%边缘防锯齿缓冲中'
                : ''}
          </div>
        </div>

        {/* Metric 4: Maker ALO Savings */}
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-1.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Maker ALO 省费执行</span>
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
          </div>
          <div className="text-xl font-bold font-mono tabular-nums text-slate-100">
            {health.makerSharePct !== null
              ? `${health.makerSharePct.toFixed(0)}% Maker`
              : makerEnabled
                ? 'ALO 就绪'
                : 'IOC 直连'}
          </div>
          <div className="text-xs font-mono tabular-nums text-slate-400">
            {health.totalHedgeOrders > 0
              ? `${health.makerOrderCount}/${health.totalHedgeOrders} 笔挂单成交 · 省 +$${health.makerSavedUsd.toFixed(2)}`
              : '普通调仓优先 Post-Only 被动成交 (省 0.030%)'}
          </div>
        </div>
      </div>

      {/* Part B: Interactive Width & Recenter Break-Even Simulator */}
      <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-4">
        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
          <div className="space-y-1">
            <h3 className="text-sm font-semibold text-slate-100">
              区间宽度与重开回本周期模拟器
            </h3>
            <p className="text-xs text-slate-400 font-mono tabular-nums">
              基于当前实盘规模 ${simCapital.toFixed(0)} (LP {lpAllocPct}%) ·{' '}
              {makerEnabled ? 'Maker ALO 省费路由' : '常规 IOC 路由'}推演
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-slate-400">模拟做市半宽：</span>
            <div className="flex items-center gap-1 p-1 rounded-lg bg-slate-900 border border-slate-800">
              {SIMULATOR_WIDTH_OPTIONS.map((w) => (
                <button
                  key={w}
                  type="button"
                  onClick={() => setSelectedWidth(w)}
                  className={`px-2.5 py-1 rounded text-xs font-mono tabular-nums font-medium transition-colors ${
                    selectedWidth === w
                      ? 'bg-emerald-500 text-slate-950 font-semibold'
                      : 'text-slate-300 hover:bg-slate-800'
                  }`}
                >
                  ±{w}%
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-center pt-1">
          <div className="lg:col-span-5 space-y-2">
            <div className="flex items-center justify-between text-xs">
              <label htmlFor="funding-apr-slider" className="text-slate-300">
                假设 Hyperliquid ETH 年化资金费率
              </label>
              <span
                className={`font-mono tabular-nums font-semibold ${
                  fundingAprSlider >= 0 ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                {fundingAprSlider >= 0 ? '+' : ''}
                {fundingAprSlider}% APR
              </span>
            </div>
            <input
              id="funding-apr-slider"
              type="range"
              min={-30}
              max={30}
              step={1}
              value={fundingAprSlider}
              onChange={(e) => setFundingAprSlider(Number(e.target.value))}
              className="w-full accent-emerald-500 cursor-pointer"
            />
            <div className="flex justify-between text-[11px] font-mono tabular-nums text-slate-500">
              <span>-30% (空头重度贴水)</span>
              <span>0%</span>
              <span>+30% (多头高溢价)</span>
            </div>
          </div>

          <div className="lg:col-span-7 grid grid-cols-2 sm:grid-cols-4 gap-3 font-mono tabular-nums">
            <div className="rounded-lg border border-slate-800 bg-slate-900 p-3">
              <div className="text-[11px] text-slate-400 font-sans">集中倍率 / 日收租</div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                {simResult.concentrationMultiplier.toFixed(2)}x · +${simResult.estDailyFeeUsd.toFixed(2)}/日
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-900 p-3">
              <div className="text-[11px] text-slate-400 font-sans">资金费 + 日均磨损</div>
              <div className="text-sm font-semibold text-slate-100 mt-1">
                {simResult.estDailyFundingUsd >= 0 ? '+' : '-'}$
                {Math.abs(simResult.estDailyFundingUsd).toFixed(2)} / -$
                {simResult.estDailyWearUsd.toFixed(2)}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-900 p-3">
              <div className="text-[11px] text-slate-400 font-sans">每次重开回本周期</div>
              <div
                className={`text-sm font-semibold mt-1 ${
                  simResult.breakEvenHoursPerRecenter <= 16
                    ? 'text-emerald-400'
                    : simResult.breakEvenHoursPerRecenter <= 36
                      ? 'text-amber-300'
                      : 'text-rose-400'
                }`}
              >
                {simResult.breakEvenHoursPerRecenter.toFixed(1)} 小时
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-900 p-3">
              <div className="text-[11px] text-slate-400 font-sans">预期净日赚 / 净APR</div>
              <div
                className={`text-sm font-semibold mt-1 ${
                  simResult.estNetDailyUsd >= 0 ? 'text-emerald-400' : 'text-rose-400'
                }`}
              >
                {simResult.estNetDailyUsd >= 0 ? '+' : '-'}$
                {Math.abs(simResult.estNetDailyUsd).toFixed(2)} ({simResult.estNetAprPct >= 0 ? '+' : ''}
                {simResult.estNetAprPct.toFixed(1)}%)
              </div>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
