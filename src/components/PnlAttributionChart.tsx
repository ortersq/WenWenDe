import React, { useState } from 'react';
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import type { PnlAttributionPoint } from '../types/terminal';

interface PnlAttributionChartProps {
  data: PnlAttributionPoint[];
  liveLpPnl?: number | null;
  liveHlPnl?: number | null;
  liveNetPnl?: number | null;
}

type SeriesKey = 'lpRealizedPnl' | 'hlUnrealizedPnl' | 'netPnl';

const SERIES_META: Array<{ key: SeriesKey; label: string; color: string }> = [
  { key: 'lpRealizedPnl', label: 'LP 实现盈亏', color: '#38bdf8' },
  { key: 'hlUnrealizedPnl', label: 'Hyperliquid 空单浮盈', color: '#fbbf24' },
  { key: 'netPnl', label: '总组合净盈亏', color: '#10b981' },
];

function formatSignedUsd(val: number): string {
  return `${val >= 0 ? '+' : '-'}$${Math.abs(val).toFixed(2)}`;
}

interface PnlTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: PnlAttributionPoint }>;
}

function PnlAttributionTooltip({ active, payload }: PnlTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  const pt = payload[0].payload;

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-950/95 px-3 py-2.5 text-xs shadow-lg space-y-1.5 font-mono tabular-nums">
      <div className="font-semibold text-slate-200">{pt.timeLabel}</div>
      <div className="flex items-center justify-between gap-4">
        <span className="text-sky-300">LP 实现盈亏</span>
        <span className="text-slate-100">{formatSignedUsd(pt.lpRealizedPnl)}</span>
      </div>
      <div className="flex items-center justify-between gap-4">
        <span className="text-amber-300">Hyperliquid 空单浮盈</span>
        <span className="text-slate-100">{formatSignedUsd(pt.hlUnrealizedPnl)}</span>
      </div>
      <div className="flex items-center justify-between gap-4 pt-1 border-t border-slate-800">
        <span className="text-emerald-400 font-semibold">总组合净盈亏</span>
        <span className={`font-semibold ${pt.netPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
          {formatSignedUsd(pt.netPnl)}
        </span>
      </div>
      {pt.unclaimedFees !== null && (
        <div className="text-[11px] text-slate-400">
          其中待领手续费 {formatSignedUsd(pt.unclaimedFees)} · 总净值 ${pt.totalPortfolio.toFixed(2)}
        </div>
      )}
    </div>
  );
}

export function PnlAttributionChart({
  data,
  liveLpPnl,
  liveHlPnl,
  liveNetPnl,
}: PnlAttributionChartProps) {
  const [visibleSeries, setVisibleSeries] = useState<Record<SeriesKey, boolean>>({
    lpRealizedPnl: true,
    hlUnrealizedPnl: true,
    netPnl: true,
  });

  const latest = data.length > 0 ? data[data.length - 1] : null;
  const displayLp = liveLpPnl ?? latest?.lpRealizedPnl ?? null;
  const displayHl = liveHlPnl ?? latest?.hlUnrealizedPnl ?? null;
  const displayNet = liveNetPnl ?? latest?.netPnl ?? null;

  const toggleSeries = (key: SeriesKey) => {
    setVisibleSeries((prev) => {
      const next = { ...prev, [key]: !prev[key] };
      if (!next.lpRealizedPnl && !next.hlUnrealizedPnl && !next.netPnl) {
        return prev;
      }
      return next;
    });
  };

  return (
    <div className="pt-5 mt-2 border-t border-slate-800 space-y-4">
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">
            盈亏来源归因趋势（LP 实现盈亏 / Hyperliquid 空单浮盈 / 总组合净盈亏）
          </h3>
          <p className="text-xs text-slate-400 mt-1">
            三条曲线直观呈现双边对冲关系：LP 侧与 HL 空单涨跌互抵，总组合净盈亏平滑收拢手续费与资金费率。
          </p>
        </div>

        <div
          role="group"
          aria-label="切换盈亏曲线"
          className="flex flex-wrap items-center gap-1.5 shrink-0"
        >
          {SERIES_META.map((item) => {
            const active = visibleSeries[item.key];
            return (
              <button
                key={item.key}
                type="button"
                aria-pressed={active}
                onClick={() => toggleSeries(item.key)}
                className={`px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors inline-flex items-center gap-2 whitespace-nowrap shrink-0 ${
                  active
                    ? 'border-slate-700 bg-slate-950 text-slate-100'
                    : 'border-slate-800/80 bg-slate-900 text-slate-500 hover:text-slate-300'
                }`}
              >
                <span
                  aria-hidden="true"
                  className="inline-block h-0.5 w-3.5"
                  style={{ backgroundColor: active ? item.color : '#475569' }}
                />
                {item.label}
              </button>
            );
          })}
        </div>
      </div>

      {/* 最新三曲线实时对照数值 */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs font-mono tabular-nums">
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 flex items-center justify-between gap-2">
          <span className="text-sky-300 font-sans">LP 实现盈亏 (含费与现货变动)</span>
          <span className="font-semibold text-slate-100">
            {displayLp !== null ? formatSignedUsd(displayLp) : '--'}
          </span>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 flex items-center justify-between gap-2">
          <span className="text-amber-300 font-sans">Hyperliquid 空单浮盈</span>
          <span className="font-semibold text-slate-100">
            {displayHl !== null ? formatSignedUsd(displayHl) : '--'}
          </span>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 flex items-center justify-between gap-2">
          <span className="text-emerald-400 font-sans">总组合净盈亏</span>
          <span
            className={`font-semibold ${
              displayNet === null
                ? 'text-slate-100'
                : displayNet >= 0
                  ? 'text-emerald-400'
                  : 'text-rose-400'
            }`}
          >
            {displayNet !== null ? formatSignedUsd(displayNet) : '--'}
          </span>
        </div>
      </div>

      {data.length === 0 ? (
        <div className="h-60 rounded-lg border border-slate-800 bg-slate-950 flex flex-col items-center justify-center text-center px-4 gap-2">
          <p className="text-sm text-slate-300">暂无盈亏历史曲线数据</p>
          <p className="text-xs text-slate-500 max-w-lg">
            待 bot.py 巡检写入历史净值与仓位快照后，此处会自动绘制「LP 实现盈亏」「Hyperliquid 空单浮盈」和「总组合净盈亏」三条实时对比曲线。
          </p>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4">
          <div className="h-64 w-full min-w-0" data-testid="pnl-attribution-chart">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={data} margin={{ top: 14, right: 28, left: 2, bottom: 6 }}>
                <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" vertical={false} />
                <XAxis
                  dataKey="timeLabel"
                  stroke="#64748b"
                  padding={{ left: 12, right: 16 }}
                  minTickGap={42}
                  tick={{ fill: '#94a3b8', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={{ stroke: '#1e293b' }}
                  tickLine={false}
                />
                <YAxis
                  stroke="#64748b"
                  width={52}
                  tickFormatter={(v: number) =>
                    Math.abs(v) < 0.005 ? '$0' : `${v > 0 ? '+' : '-'}$${Math.abs(v).toFixed(0)}`
                  }
                  tick={{ fill: '#94a3b8', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip content={<PnlAttributionTooltip />} />
                <ReferenceLine y={0} stroke="#475569" strokeDasharray="4 4" />
                {visibleSeries.lpRealizedPnl && (
                  <Line
                    type="monotone"
                    dataKey="lpRealizedPnl"
                    name="LP 实现盈亏"
                    stroke="#38bdf8"
                    strokeWidth={1.8}
                    dot={data.length <= 2 ? { r: 3.5 } : false}
                    activeDot={{ r: 4 }}
                    isAnimationActive={false}
                  />
                )}
                {visibleSeries.hlUnrealizedPnl && (
                  <Line
                    type="monotone"
                    dataKey="hlUnrealizedPnl"
                    name="Hyperliquid 空单浮盈"
                    stroke="#fbbf24"
                    strokeWidth={1.8}
                    dot={data.length <= 2 ? { r: 3.5 } : false}
                    activeDot={{ r: 4 }}
                    isAnimationActive={false}
                  />
                )}
                {visibleSeries.netPnl && (
                  <Line
                    type="monotone"
                    dataKey="netPnl"
                    name="总组合净盈亏"
                    stroke="#10b981"
                    strokeWidth={2.5}
                    dot={data.length <= 2 ? { r: 4 } : false}
                    activeDot={{ r: 5 }}
                    isAnimationActive={false}
                  />
                )}
              </LineChart>
            </ResponsiveContainer>
          </div>
        </div>
      )}
    </div>
  );
}
