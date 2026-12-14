import React, { useState, useMemo } from 'react';
import type { PnlAttributionPoint } from '../types/terminal';

interface PnlAttributionChartProps {
  data: PnlAttributionPoint[];
  isGridMode?: boolean;
  gridCoin?: string;
  liveLpPnl?: number | null;
  liveHlPnl?: number | null;
  liveNetPnl?: number | null;
}

type SeriesKey = 'lpRealizedPnl' | 'hlUnrealizedPnl' | 'netPnl';

function formatSignedUsd(val: number): string {
  const prefix = val > 0 ? '+' : '';
  return `${prefix}$${val.toFixed(2)}`;
}

export function PnlAttributionChart({
  data,
  isGridMode,
  gridCoin = 'ETH',
  liveLpPnl,
  liveHlPnl,
  liveNetPnl,
}: PnlAttributionChartProps) {
  const SERIES_META = useMemo(
    () =>
      isGridMode
        ? [
            { key: 'lpRealizedPnl' as SeriesKey, label: `网格已实现盈亏 (${gridCoin})`, color: '#38bdf8' },
            { key: 'hlUnrealizedPnl' as SeriesKey, label: `网格持仓浮盈 (${gridCoin})`, color: '#fbbf24' },
            { key: 'netPnl' as SeriesKey, label: '总组合净盈亏 (含Maker费)', color: '#10b981' },
          ]
        : [
            { key: 'lpRealizedPnl' as SeriesKey, label: 'LP 实现盈亏', color: '#38bdf8' },
            { key: 'hlUnrealizedPnl' as SeriesKey, label: 'Hyperliquid 空单浮盈', color: '#fbbf24' },
            { key: 'netPnl' as SeriesKey, label: '总组合净盈亏', color: '#10b981' },
          ],
    [isGridMode, gridCoin],
  );
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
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

  // SVG Geometry Calculation
  const width = 800;
  const height = 240;
  const padLeft = 44;
  const padRight = 36;
  const padTop = 18;
  const padBottom = 26;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const chartState = useMemo(() => {
    if (data.length === 0) {
      return {
        minY: -10,
        maxY: 10,
        yTicks: [-10, -5, 0, 5, 10],
        points: [],
        toX: () => padLeft,
        toY: () => padTop + plotH / 2,
      };
    }

    const allValues: number[] = [0];
    for (const pt of data) {
      if (visibleSeries.lpRealizedPnl) allValues.push(pt.lpRealizedPnl);
      if (visibleSeries.hlUnrealizedPnl) allValues.push(pt.hlUnrealizedPnl);
      if (visibleSeries.netPnl) allValues.push(pt.netPnl);
    }

    let min = Math.min(...allValues);
    let max = Math.max(...allValues);
    const span = max - min;
    const margin = span > 0 ? span * 0.12 : 2;
    min -= margin;
    max += margin;

    const toX = (i: number) => {
      return data.length <= 1 ? padLeft + plotW / 2 : padLeft + (i / (data.length - 1)) * plotW;
    };

    const toY = (val: number) => {
      return max === min ? padTop + plotH / 2 : padTop + ((max - val) / (max - min)) * plotH;
    };

    const midPositive = (max + 0) / 2;
    const midNegative = (min + 0) / 2;
    const yTicks = [max, midPositive, 0, midNegative, min];

    const points = data.map((d, i) => ({
      x: toX(i),
      lpY: toY(d.lpRealizedPnl),
      hlY: toY(d.hlUnrealizedPnl),
      netY: toY(d.netPnl),
      item: d,
    }));

    return { minY: min, maxY: max, yTicks, points, toX, toY };
  }, [data, visibleSeries, plotW, plotH, padLeft, padTop]);

  const activeIdx =
    hoveredIdx !== null && hoveredIdx >= 0 && hoveredIdx < data.length
      ? hoveredIdx
      : data.length > 0
        ? data.length - 1
        : null;
  const activePt = activeIdx !== null && chartState.points[activeIdx] ? chartState.points[activeIdx] : null;

  const buildPath = (key: 'lpY' | 'hlY' | 'netY') => {
    return chartState.points
      .map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p[key].toFixed(1)}`)
      .join(' ');
  };

  return (
    <div className="pt-5 mt-2 border-t border-slate-800 space-y-4">
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-slate-100">
            {isGridMode
              ? `动态网格盈亏来源归因（网格已实现盈亏 / 网格持仓浮盈 / 总组合净盈亏）`
              : '盈亏来源归因趋势（LP 实现盈亏 / Hyperliquid 空单浮盈 / 总组合净盈亏）'}
          </h3>
          <p className="text-xs text-slate-400 mt-1">
            {isGridMode
              ? `实时追踪网格高抛低吸高频价差成交与持仓浮动盈亏，总组合实时收拢 Maker 费与资金费率。`
              : '三条曲线直观呈现双边对冲关系：LP 侧与 HL 空单涨跌互抵，总组合净盈亏平滑收拢手续费与资金费率。'}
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
          <span className="text-sky-300 font-sans">
            {isGridMode ? `网格已实现盈亏 (${gridCoin})` : 'LP 实现盈亏 (含费与现货变动)'}
          </span>
          <span className="font-semibold text-slate-100">
            {displayLp !== null ? formatSignedUsd(displayLp) : '--'}
          </span>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 flex items-center justify-between gap-2">
          <span className="text-amber-300 font-sans">
            {isGridMode ? `网格持仓浮盈 (${gridCoin})` : 'Hyperliquid 空单浮盈'}
          </span>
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
            {isGridMode
              ? `待 grid_bot.py 巡检写入历史净值与成交快照后，此处会自动绘制「网格已实现盈亏 (${gridCoin})」「网格持仓浮盈 (${gridCoin})」和「总组合净盈亏」三条实时对比曲线。`
              : '待 bot.py 巡检写入历史净值与仓位快照后，此处会自动绘制「LP 实现盈亏」「Hyperliquid 空单浮盈」和「总组合净盈亏」三条实时对比曲线。'}
          </p>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 relative">
          <div
            className="w-full relative"
            data-testid="pnl-attribution-chart"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            <svg
              viewBox={`0 0 ${width} ${height}`}
              className="w-full h-auto aspect-[800/240] select-none"
              role="img"
              aria-label="盈亏归因三曲线折线图"
            >
              {/* Y 轴网格线与刻度 */}
              {chartState.yTicks.map((tick, i) => {
                const y = chartState.toY(tick);
                const isZero = Math.abs(tick) < 0.05;
                return (
                  <g key={i}>
                    <line
                      x1={padLeft}
                      x2={padLeft + plotW}
                      y1={y}
                      y2={y}
                      stroke={isZero ? '#475569' : '#1e293b'}
                      strokeWidth={isZero ? '1.2' : '1'}
                      strokeDasharray={isZero ? '4 4' : 'none'}
                    />
                    <text
                      x={padLeft - 8}
                      y={y + 4}
                      textAnchor="end"
                      fill={isZero ? '#cbd5e1' : '#64748b'}
                      fontSize="10"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {Math.abs(tick) < 0.05 ? '$0' : `${tick > 0 ? '+' : '-'}$${Math.abs(tick).toFixed(0)}`}
                    </text>
                  </g>
                );
              })}

              {/* 三条平滑折线 */}
              {visibleSeries.lpRealizedPnl && chartState.points.length > 0 && (
                <path
                  className="recharts-line-curve"
                  d={buildPath('lpY')}
                  fill="none"
                  stroke="#38bdf8"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {visibleSeries.hlUnrealizedPnl && chartState.points.length > 0 && (
                <path
                  className="recharts-line-curve"
                  d={buildPath('hlY')}
                  fill="none"
                  stroke="#fbbf24"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {visibleSeries.netPnl && chartState.points.length > 0 && (
                <path
                  className="recharts-line-curve"
                  d={buildPath('netY')}
                  fill="none"
                  stroke="#10b981"
                  strokeWidth="2.4"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {/* 十字准星与锚点 */}
              {activePt && (
                <g>
                  <line
                    x1={activePt.x}
                    x2={activePt.x}
                    y1={padTop}
                    y2={padTop + plotH}
                    stroke="#64748b"
                    strokeWidth="1"
                    strokeDasharray="3 3"
                  />
                  {visibleSeries.lpRealizedPnl && (
                    <circle cx={activePt.x} cy={activePt.lpY} r="3.5" fill="#38bdf8" stroke="#020617" strokeWidth="1.5" />
                  )}
                  {visibleSeries.hlUnrealizedPnl && (
                    <circle cx={activePt.x} cy={activePt.hlY} r="3.5" fill="#fbbf24" stroke="#020617" strokeWidth="1.5" />
                  )}
                  {visibleSeries.netPnl && (
                    <circle cx={activePt.x} cy={activePt.netY} r="4.5" fill="#10b981" stroke="#020617" strokeWidth="1.5" />
                  )}
                </g>
              )}

              {/* X 轴时间刻度标签（首/中/尾） */}
              {[0, Math.floor((data.length - 1) / 2), data.length - 1]
                .filter((idx, i, arr) => idx >= 0 && arr.indexOf(idx) === i)
                .map((idx) => {
                  const pt = chartState.points[idx];
                  if (!pt) return null;
                  return (
                    <text
                      key={idx}
                      x={pt.x}
                      y={padTop + plotH + 18}
                      textAnchor={idx === 0 ? 'start' : idx === data.length - 1 ? 'end' : 'middle'}
                      fill="#64748b"
                      fontSize="11"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {pt.item.timeLabel}
                    </text>
                  );
                })}

              {/* 鼠标悬停切片热区 */}
              {chartState.points.map((pt, idx) => {
                const sliceW = data.length > 1 ? plotW / (data.length - 1) : plotW;
                return (
                  <rect
                    key={idx}
                    x={Math.max(padLeft, pt.x - sliceW / 2)}
                    y={padTop}
                    width={sliceW}
                    height={plotH}
                    fill="transparent"
                    onMouseEnter={() => setHoveredIdx(idx)}
                    onClick={() => setHoveredIdx(idx)}
                  />
                );
              })}
            </svg>

            {/* 悬停 Tooltip 浮层 */}
            {activePt && (
              <div
                className="absolute z-20 pointer-events-none rounded-lg border border-slate-700 bg-slate-950/95 px-3 py-2.5 text-xs shadow-xl space-y-1.5 font-mono tabular-nums"
                style={{
                  left: `${Math.min(78, Math.max(16, (activePt.x / width) * 100))}%`,
                  top: '12px',
                  transform: 'translateX(-50%)',
                }}
              >
                <div className="font-semibold text-slate-200">{activePt.item.timeLabel}</div>
                {visibleSeries.lpRealizedPnl && (
                  <div className="flex items-center justify-between gap-4">
                    <span className="text-sky-300">
                      {isGridMode ? `网格已实现盈亏 (${gridCoin})` : 'LP 实现盈亏'}
                    </span>
                    <span className="text-slate-100">{formatSignedUsd(activePt.item.lpRealizedPnl)}</span>
                  </div>
                )}
                {visibleSeries.hlUnrealizedPnl && (
                  <div className="flex items-center justify-between gap-4">
                    <span className="text-amber-300">
                      {isGridMode ? `网格持仓浮盈 (${gridCoin})` : 'Hyperliquid 空单浮盈'}
                    </span>
                    <span className="text-slate-100">{formatSignedUsd(activePt.item.hlUnrealizedPnl)}</span>
                  </div>
                )}
                {visibleSeries.netPnl && (
                  <div className="flex items-center justify-between gap-4 pt-1 border-t border-slate-800">
                    <span className="text-emerald-400 font-semibold">总组合净盈亏</span>
                    <span
                      className={`font-semibold ${
                        activePt.item.netPnl >= 0 ? 'text-emerald-400' : 'text-rose-400'
                      }`}
                    >
                      {formatSignedUsd(activePt.item.netPnl)}
                    </span>
                  </div>
                )}
                {isGridMode ? (
                  <div className="text-[11px] text-slate-400">
                    总净值 ${activePt.item.totalPortfolio.toFixed(2)}
                  </div>
                ) : (
                  activePt.item.unclaimedFees !== null && (
                    <div className="text-[11px] text-slate-400">
                      待领手续费 {formatSignedUsd(activePt.item.unclaimedFees)} · 总净值 ${activePt.item.totalPortfolio.toFixed(2)}
                    </div>
                  )
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
