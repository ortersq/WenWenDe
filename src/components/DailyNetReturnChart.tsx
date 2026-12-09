import React, { useMemo, useState } from 'react';
import type { DailyNetReturnPoint, LogDiagnosticsReport } from '../types/terminal';

interface DailyNetReturnChartProps {
  report?: LogDiagnosticsReport | null;
  selectedDays: 3 | 7 | 14;
  loading?: boolean;
  error?: string | null;
  onSelectDays: (days: 3 | 7 | 14) => void;
}

function formatSignedUsd(val: number, decimals = 2): string {
  return `${val >= 0 ? '+' : '-'}$${Math.abs(val).toFixed(decimals)}`;
}

export function DailyNetReturnChart({
  report,
  selectedDays,
  loading = false,
  error = null,
  onSelectDays,
}: DailyNetReturnChartProps) {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [showEvents, setShowEvents] = useState<boolean>(false);

  const summary = report?.summary;
  const dailySeries: DailyNetReturnPoint[] = report?.dailySeries ?? [];
  const recenterEvents = report?.recenterEvents ?? [];
  const insights = report?.insights ?? [];

  // SVG Geometry
  const width = 800;
  const height = 248;
  const padLeft = 52;
  const padRight = 24;
  const padTop = 22;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const chartGeom = useMemo(() => {
    if (dailySeries.length === 0) {
      return {
        minY: -5,
        maxY: 5,
        yTicks: [5, 2.5, 0, -2.5, -5],
        toY: (v: number) => padTop + ((5 - v) / 10) * plotH,
        slotW: plotW,
        barW: 28,
        points: [] as Array<{
          x: number;
          cumY: number;
          barY: number;
          barH: number;
          item: DailyNetReturnPoint;
        }>,
        linePath: '',
      };
    }

    const values: number[] = [0];
    for (const d of dailySeries) {
      values.push(d.dailyNetPnlUsd);
      values.push(d.cumulativeNetPnlUsd);
    }

    let minY = Math.min(...values);
    let maxY = Math.max(...values);
    const span = maxY - minY;
    const pad = span > 0 ? span * 0.16 : 2;
    minY -= pad;
    maxY += pad;
    if (minY > -0.5) minY = -0.5;
    if (maxY < 0.5) maxY = 0.5;

    const toY = (val: number) => {
      return maxY === minY ? padTop + plotH / 2 : padTop + ((maxY - val) / (maxY - minY)) * plotH;
    };

    const yTicks = [maxY, maxY / 2, 0, minY / 2, minY];
    const zeroY = toY(0);
    const slotW = plotW / dailySeries.length;
    const barW = Math.min(42, Math.max(12, slotW * 0.44));

    const points = dailySeries.map((d, idx) => {
      const x = padLeft + idx * slotW + slotW / 2;
      const valY = toY(d.dailyNetPnlUsd);
      const barY = Math.min(valY, zeroY);
      const barH = Math.max(d.hasData ? 2 : 1, Math.abs(valY - zeroY));
      const cumY = toY(d.cumulativeNetPnlUsd);
      return { x, cumY, barY, barH, item: d };
    });

    const linePath = points
      .map((pt, i) => `${i === 0 ? 'M' : 'L'} ${pt.x.toFixed(1)} ${pt.cumY.toFixed(1)}`)
      .join(' ');

    return { minY, maxY, yTicks, toY, slotW, barW, points, linePath };
  }, [dailySeries, plotW, plotH, padLeft, padTop]);

  const activeIdx =
    hoveredIdx !== null && hoveredIdx >= 0 && hoveredIdx < dailySeries.length ? hoveredIdx : null;
  const activePoint = activeIdx !== null ? chartGeom.points[activeIdx] : null;
  const zeroY = chartGeom.toY(0);

  return (
    <section
      id="log-diagnostics"
      aria-label="后端日志诊断与每日净收益曲线"
      className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-5"
    >
      {/* 头部标题与统计天数切换 */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3 pb-4 border-b border-slate-800">
        <div>
          <h2 className="text-base font-semibold text-slate-100">
            后端日志诊断 · 重开磨损与每日净收益曲线
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            {summary
              ? `统计区间 ${summary.startDate} ~ ${summary.endDate} · 已扫描 ${summary.totalLogLines} 行运行日志（自动剥离加仓入金与清仓重开导致的本金跳变）`
              : '正在解析后端运行日志与历史净值切片...'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <div
            role="group"
            aria-label="选择日志诊断统计天数"
            className="inline-flex items-center gap-1 p-1 rounded-lg bg-slate-950 border border-slate-800"
          >
            {([3, 7, 14] as const).map((daysOpt) => (
              <button
                key={daysOpt}
                type="button"
                disabled={loading}
                onClick={() => onSelectDays(daysOpt)}
                className={`px-3 py-1 rounded text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                  selectedDays === daysOpt
                    ? 'bg-slate-800 text-slate-100'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                近 {daysOpt} 天
              </button>
            ))}
          </div>
          {loading && <span className="text-xs text-slate-400 font-mono">分析中...</span>}
        </div>
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-200">
          日志诊断读取提示：{error}
        </div>
      )}

      {/* 四项核心诊断指标条 */}
      {summary && (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 font-mono tabular-nums">
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-1.5">
            <div className="text-xs text-slate-400 font-sans">自动重开频率</div>
            <div className="text-xl font-bold text-slate-50">
              {summary.totalRecenters} 次
            </div>
            <div className="text-xs text-slate-400">
              日均 {summary.avgDailyRecenters.toFixed(2)} 次/天
              {summary.avgRecenterIntervalHours !== null
                ? ` · 均隔 ${summary.avgRecenterIntervalHours.toFixed(1)}h`
                : ' · 节奏稳定'}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-1.5">
            <div className="text-xs text-slate-400 font-sans">手续费收入总额</div>
            <div className="text-xl font-bold text-emerald-400">
              +${summary.totalFeeIncomeUsd.toFixed(2)}
            </div>
            <div className="text-xs text-slate-400">
              复投 ${summary.claimedCompoundFeesUsd.toFixed(2)} · 重开 ${summary.recenterCollectedFeesUsd.toFixed(2)} · 待领 ${summary.activeUnclaimedFeesUsd.toFixed(2)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-1.5">
            <div className="text-xs text-slate-400 font-sans">
              重开 Gas 与滑点磨损
              {summary.estimatedRecenterCount > 0 ? ' (含推算)' : ''}
            </div>
            <div className="text-xl font-bold text-rose-400">
              -${summary.totalRecenterWearUsd.toFixed(2)}
            </div>
            <div className="text-xs text-slate-400">
              Gas ${summary.totalRecenterGasUsd.toFixed(2)} ({summary.totalRecenterGasEth.toFixed(5)} ETH) · 滑点 ${summary.totalRecenterSlippageUsd.toFixed(2)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-1.5">
            <div className="text-xs text-slate-400 font-sans">近 {summary.days} 天净收益汇总</div>
            <div
              className={`text-xl font-bold ${
                summary.periodNetPnlUsd >= 0 ? 'text-emerald-400' : 'text-rose-400'
              }`}
            >
              {formatSignedUsd(summary.periodNetPnlUsd)}
            </div>
            <div className="text-xs text-slate-400">
              费损净留存 {formatSignedUsd(summary.feeMinusRecenterWearUsd)}
              {summary.feeToWearRatio !== null ? ` · 费损比 ${summary.feeToWearRatio.toFixed(1)}x` : ''}
            </div>
          </div>
        </div>
      )}

      {/* 每日净收益与累计净收益曲线图 */}
      {dailySeries.length === 0 ? (
        <div className="h-56 rounded-lg border border-slate-800 bg-slate-950 flex flex-col items-center justify-center text-center px-4 gap-2">
          <p className="text-sm text-slate-300">暂无可解析的每日净收益日志</p>
          <p className="text-xs text-slate-500 max-w-lg">
            待守护机器人持续写入巡检与交易记录后，此处将展示近 {selectedDays} 天的每日净收益柱状对比与累计净收益走势曲线。
          </p>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-3 relative">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
            <div className="flex flex-wrap items-center gap-4">
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className="inline-block w-2.5 h-2.5 rounded-sm bg-emerald-500" />
                当日正净收益
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className="inline-block w-2.5 h-2.5 rounded-sm bg-rose-500" />
                当日负净收益
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span aria-hidden="true" className="inline-block w-3.5 h-0.5 bg-sky-400" />
                窗口累计净收益曲线
              </span>
            </div>
            <span className="font-mono tabular-nums text-slate-400">
              悬停日期查看当日手续费与重开损耗
            </span>
          </div>

          <div
            className="w-full relative"
            data-testid="daily-net-return-chart"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            <svg
              viewBox={`0 0 ${width} ${height}`}
              className="w-full h-auto aspect-[800/248] select-none"
              role="img"
              aria-label="每日净收益与累计净收益曲线图"
            >
              {/* Y轴刻度网格 */}
              {chartGeom.yTicks.map((tick, idx) => {
                const y = chartGeom.toY(tick);
                const isZero = Math.abs(tick) < 0.04;
                return (
                  <g key={idx}>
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
                      {isZero
                        ? '$0'
                        : `${tick > 0 ? '+' : '-'}$${Math.abs(tick).toFixed(Math.abs(tick) < 10 ? 1 : 0)}`}
                    </text>
                  </g>
                );
              })}

              {/* 每日净收益柱 */}
              {chartGeom.points.map((pt, idx) => {
                const isPos = pt.item.dailyNetPnlUsd >= 0;
                const isHovered = activeIdx === idx;
                const fill = !pt.item.hasData ? '#334155' : isPos ? '#10b981' : '#f43f5e';
                return (
                  <g key={pt.item.date}>
                    <rect
                      x={padLeft + idx * chartGeom.slotW}
                      y={padTop}
                      width={chartGeom.slotW}
                      height={plotH}
                      fill={isHovered ? 'rgba(255,255,255,0.04)' : 'transparent'}
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onClick={() => setHoveredIdx(idx)}
                    />
                    <rect
                      x={pt.x - chartGeom.barW / 2}
                      y={pt.item.hasData ? pt.barY : zeroY - 1}
                      width={chartGeom.barW}
                      height={pt.barH}
                      rx="3"
                      fill={fill}
                      fillOpacity={pt.item.hasData ? (isHovered ? 0.95 : 0.72) : 0.45}
                    />
                  </g>
                );
              })}

              {/* 累计净收益折线 */}
              {chartGeom.linePath && (
                <path
                  d={chartGeom.linePath}
                  fill="none"
                  stroke="#38bdf8"
                  strokeWidth="2.2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                />
              )}

              {/* 折线圆点与日期刻度 */}
              {chartGeom.points.map((pt, idx) => {
                const showLabel =
                  dailySeries.length <= 10 || idx === 0 || idx === dailySeries.length - 1 || idx % 2 === 0;
                const isHovered = activeIdx === idx;
                return (
                  <g key={`${pt.item.date}-dot`} className="pointer-events-none">
                    <circle
                      cx={pt.x}
                      cy={pt.cumY}
                      r={isHovered ? 5 : 3.2}
                      fill={pt.item.hasData ? '#38bdf8' : '#475569'}
                      stroke="#020617"
                      strokeWidth="1.5"
                    />
                    {showLabel && (
                      <text
                        x={pt.x}
                        y={padTop + plotH + 19}
                        textAnchor="middle"
                        fill={isHovered ? '#f1f5f9' : '#94a3b8'}
                        fontSize="10.5"
                        fontFamily="JetBrains Mono, monospace"
                      >
                        {pt.item.label}
                      </text>
                    )}
                  </g>
                );
              })}
            </svg>

            {/* 悬停明细 Tooltip */}
            {activePoint && (
              <div
                className="absolute z-20 pointer-events-none rounded-lg border border-slate-700 bg-slate-950/95 px-3.5 py-2.5 text-xs shadow-xl space-y-1 font-mono tabular-nums min-w-[215px]"
                style={{
                  left: `${Math.min(78, Math.max(20, (activePoint.x / width) * 100))}%`,
                  top: '10px',
                  transform: 'translateX(-50%)',
                }}
              >
                <div className="font-semibold text-slate-100 pb-1 border-b border-slate-800">
                  {activePoint.item.date} {!activePoint.item.hasData ? '· 无运行记录' : ''}
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="text-slate-400">当日净收益</span>
                  <span
                    className={`font-semibold ${
                      activePoint.item.dailyNetPnlUsd >= 0 ? 'text-emerald-400' : 'text-rose-400'
                    }`}
                  >
                    {formatSignedUsd(activePoint.item.dailyNetPnlUsd)}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="text-sky-300">窗口累计净收益</span>
                  <span
                    className={`font-semibold ${
                      activePoint.item.cumulativeNetPnlUsd >= 0 ? 'text-sky-300' : 'text-rose-300'
                    }`}
                  >
                    {formatSignedUsd(activePoint.item.cumulativeNetPnlUsd)}
                  </span>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="text-slate-400">手续费收入</span>
                  <span className="text-emerald-400">+${activePoint.item.feeIncomeUsd.toFixed(2)}</span>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="text-slate-400">重开 / 调仓</span>
                  <span className="text-slate-200">
                    {activePoint.item.recenterCount} 次 / {activePoint.item.rebalanceCount} 次
                  </span>
                </div>
                <div className="flex items-center justify-between gap-4">
                  <span className="text-slate-400">重开磨损</span>
                  <span className="text-rose-300">
                    -${activePoint.item.recenterWearUsd.toFixed(2)} (Gas ${activePoint.item.recenterGasUsd.toFixed(2)})
                  </span>
                </div>
                {activePoint.item.endingPortfolioUsd !== null && (
                  <div className="pt-1 border-t border-slate-800 text-[11px] text-slate-400 flex items-center justify-between gap-3">
                    <span>日终总资产</span>
                    <span>${activePoint.item.endingPortfolioUsd.toFixed(2)}</span>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* 后端自动诊断结论与重开成本台账开关 */}
      {insights.length > 0 && (
        <div className="pt-1 space-y-2">
          <div className="flex items-center justify-between gap-3">
            <h3 className="text-xs font-semibold text-slate-300">后端日志诊断结论</h3>
            {recenterEvents.length > 0 && (
              <button
                type="button"
                onClick={() => setShowEvents((prev) => !prev)}
                className="text-xs text-emerald-400 hover:text-emerald-300 transition-colors whitespace-nowrap shrink-0"
              >
                {showEvents ? '收起逐次重开磨损明细' : `查看逐次重开磨损明细 (${recenterEvents.length}条)`}
              </button>
            )}
          </div>
          <ul className="divide-y divide-slate-800/70 text-xs text-slate-300">
            {insights.map((line, i) => (
              <li key={i} className="py-2 leading-relaxed">
                {line}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* 逐次自动重开 Gas 与滑点成本明细表 */}
      {showEvents && recenterEvents.length > 0 && (
        <div className="pt-2 border-t border-slate-800 overflow-x-auto">
          <table className="w-full text-xs text-left font-mono tabular-nums">
            <thead>
              <tr className="border-b border-slate-800 text-slate-400 font-sans">
                <th className="py-2 pr-3 font-medium">重开时间</th>
                <th className="py-2 pr-3 font-medium">触发原因</th>
                <th className="py-2 pr-3 font-medium text-right">换币规模</th>
                <th className="py-2 pr-3 font-medium text-right">领手续费</th>
                <th className="py-2 pr-3 font-medium text-right">Gas 磨损</th>
                <th className="py-2 pr-3 font-medium text-right">滑点与池费</th>
                <th className="py-2 font-medium text-right">合计磨损 / 口径</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {recenterEvents.map((ev, idx) => (
                <tr key={`${ev.ts}-${idx}`}>
                  <td className="py-2 pr-3 text-slate-300 whitespace-nowrap">{ev.timeLabel}</td>
                  <td className="py-2 pr-3 font-sans text-slate-200 max-w-[260px] truncate" title={ev.triggerReason}>
                    {ev.triggerReason}
                  </td>
                  <td className="py-2 pr-3 text-right text-slate-300">
                    ${ev.swapNotionalUsd.toFixed(2)}
                  </td>
                  <td className="py-2 pr-3 text-right text-emerald-400">
                    +${ev.collectedFeesUsd.toFixed(2)}
                  </td>
                  <td className="py-2 pr-3 text-right text-slate-300">
                    ${ev.gasUsd.toFixed(3)} ({ev.gasEth.toFixed(5)} ETH)
                  </td>
                  <td className="py-2 pr-3 text-right text-slate-300">
                    ${ev.slippageUsd.toFixed(3)}
                  </td>
                  <td className="py-2 text-right text-rose-400 whitespace-nowrap">
                    -${ev.totalWearUsd.toFixed(3)} · {ev.isEstimated ? '换币推算' : '链上实测'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
