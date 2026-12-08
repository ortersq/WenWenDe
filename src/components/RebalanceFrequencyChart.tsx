import React, { useState } from 'react';
import type { DailyRebalancePoint, TerminalAnalyticsPayload } from '../types/terminal';

interface RebalanceFrequencyChartProps {
  analytics?: TerminalAnalyticsPayload;
  onJumpToLogs?: () => void;
}

function getZoneColor(zone: DailyRebalancePoint['zone']): string {
  if (zone === 'frequent') return '#f43f5e';
  if (zone === 'elevated') return '#f59e0b';
  return '#10b981';
}

function getZoneLabel(zone: DailyRebalancePoint['zone']): string {
  if (zone === 'frequent') return '频繁调仓（磨损偏高）';
  if (zone === 'elevated') return '偏活跃（留意波动）';
  return '正常调仓区间';
}

export function RebalanceFrequencyChart({ analytics, onJumpToLogs }: RebalanceFrequencyChartProps) {
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);

  const dailyData = analytics?.dailyRebalances ?? [];
  const summary = analytics?.rebalanceSummary;
  const normalMax = summary?.normalMaxDaily ?? 6;
  const frequentMin = summary?.frequentMinDaily ?? 12;

  const hasAnyRebalance = dailyData.some((d) => d.rebalanceCount > 0 || d.recenterCount > 0);
  const maxVal = Math.max(frequentMin + 3, ...dailyData.map((d) => d.rebalanceCount));

  const todayCount = summary?.todayRebalances ?? 0;
  const total7d = summary?.totalRebalances7d ?? 0;
  const avg7d = summary?.avgDailyRebalances ?? 0;
  const todayZone =
    todayCount >= frequentMin ? 'frequent' : todayCount > normalMax ? 'elevated' : 'normal';

  // SVG Chart Geometry
  const width = 800;
  const height = 230;
  const padLeft = 32;
  const padRight = 100;
  const padTop = 24;
  const padBottom = 30;
  const plotW = width - padLeft - padRight;
  const plotH = height - padTop - padBottom;

  const toY = (val: number) => {
    return padTop + ((maxVal - val) / Math.max(1, maxVal)) * plotH;
  };

  const yTicks = [0, normalMax, frequentMin, Math.round(maxVal)];
  const distinctYTicks = Array.from(new Set(yTicks)).sort((a, b) => a - b);

  const barCount = dailyData.length;
  const slotWidth = barCount > 0 ? plotW / barCount : plotW;
  const barWidth = Math.min(46, Math.max(24, slotWidth * 0.52));

  const hoveredItem = hoveredIdx !== null && dailyData[hoveredIdx] ? dailyData[hoveredIdx] : null;

  return (
    <section
      id="rebalance-frequency"
      aria-label="过去 7 天每日调仓次数"
      className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-4"
    >
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-2 pb-3 border-b border-slate-800">
        <div>
          <h2 className="text-base font-semibold text-slate-100">
            过去 7 天每日调仓次数（Rebalance Count）
          </h2>
          <p className="text-xs text-slate-400 mt-1">
            统计每日实盘对冲加空/平空执行频次，结合自适应阈值辅助评估滑点损耗与策略稳定性。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs font-mono tabular-nums text-slate-300 shrink-0">
          <span>
            今日{' '}
            <strong
              className={
                todayZone === 'frequent'
                  ? 'text-rose-400'
                  : todayZone === 'elevated'
                    ? 'text-amber-400'
                    : 'text-emerald-400'
              }
            >
              {todayCount} 次
            </strong>
          </span>
          <span aria-hidden="true" className="text-slate-600">·</span>
          <span>7日累计 {total7d} 次</span>
          <span aria-hidden="true" className="text-slate-600">·</span>
          <span>日均 {avg7d.toFixed(1)} 次</span>
        </div>
      </div>

      {dailyData.length === 0 ? (
        <div className="h-56 rounded-lg border border-slate-800 bg-slate-950 flex flex-col items-center justify-center text-center px-4 gap-2">
          <p className="text-sm text-slate-300">暂无 7 日调仓记录</p>
          <p className="text-xs text-slate-500">
            启动守护机器人产生实盘或模拟对冲流水后，此处将自动绘制过去 7 天每日调仓柱状图。
          </p>
        </div>
      ) : (
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-3 relative">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
            <span>
              {hasAnyRebalance
                ? '柱高表示当日对冲下单次数，虚线对应正常上限与频繁警戒线。'
                : '近 7 天暂无对冲调仓订单记录（策略运行于静默持仓或待建仓状态）。'}
            </span>
            {onJumpToLogs && (
              <button
                type="button"
                onClick={onJumpToLogs}
                className="text-xs text-emerald-400 hover:text-emerald-300 transition-colors whitespace-nowrap shrink-0"
              >
                查看调仓流水
              </button>
            )}
          </div>

          <div
            className="w-full relative"
            data-testid="rebalance-frequency-chart"
            onMouseLeave={() => setHoveredIdx(null)}
          >
            <svg
              viewBox={`0 0 ${width} ${height}`}
              className="w-full h-auto aspect-[800/230] select-none"
              role="img"
              aria-label="过去 7 天每日调仓次数柱状图"
            >
              {/* Y轴刻度线与网格 */}
              {distinctYTicks.map((tick) => {
                const y = toY(tick);
                return (
                  <g key={tick}>
                    <line
                      x1={padLeft}
                      x2={padLeft + plotW}
                      y1={y}
                      y2={y}
                      stroke="#1e293b"
                      strokeWidth="1"
                    />
                    <text
                      x={padLeft - 8}
                      y={y + 4}
                      textAnchor="end"
                      fill="#64748b"
                      fontSize="11"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {tick}
                    </text>
                  </g>
                );
              })}

              {/* 正常上限参考虚线 (绿色) */}
              <line
                x1={padLeft}
                x2={padLeft + plotW}
                y1={toY(normalMax)}
                y2={toY(normalMax)}
                stroke="#10b981"
                strokeWidth="1.2"
                strokeDasharray="4 4"
                strokeOpacity="0.75"
              />
              <text
                x={padLeft + plotW + 8}
                y={toY(normalMax) + 4}
                fill="#34d399"
                fontSize="11"
                fontFamily="JetBrains Mono, monospace"
              >
                正常上限 {normalMax}次
              </text>

              {/* 频繁警戒参考虚线 (红色) */}
              <line
                x1={padLeft}
                x2={padLeft + plotW}
                y1={toY(frequentMin)}
                y2={toY(frequentMin)}
                stroke="#f43f5e"
                strokeWidth="1.2"
                strokeDasharray="4 4"
                strokeOpacity="0.8"
              />
              <text
                x={padLeft + plotW + 8}
                y={toY(frequentMin) + 4}
                fill="#fb7185"
                fontSize="11"
                fontFamily="JetBrains Mono, monospace"
              >
                频繁警戒 {frequentMin}次
              </text>

              {/* 柱子与柱顶数字 */}
              {dailyData.map((d, idx) => {
                const cx = padLeft + idx * slotWidth + slotWidth / 2;
                const barX = cx - barWidth / 2;
                const barH = d.rebalanceCount > 0 ? (d.rebalanceCount / maxVal) * plotH : 2;
                const barY = toY(d.rebalanceCount);
                const color = getZoneColor(d.zone);
                const isHovered = hoveredIdx === idx;

                return (
                  <g key={d.date}>
                    {/* 背景透明热区 */}
                    <rect
                      x={padLeft + idx * slotWidth}
                      y={padTop}
                      width={slotWidth}
                      height={plotH}
                      fill={isHovered ? 'rgba(255,255,255,0.04)' : 'transparent'}
                      onMouseEnter={() => setHoveredIdx(idx)}
                      onClick={() => setHoveredIdx(idx)}
                    />

                    {/* 柱状主体 */}
                    <rect
                      className="recharts-bar-rectangle"
                      x={barX}
                      y={d.rebalanceCount > 0 ? barY : padTop + plotH - 2}
                      width={barWidth}
                      height={Math.max(2, barH)}
                      rx={d.rebalanceCount > 0 ? 4 : 1}
                      ry={d.rebalanceCount > 0 ? 4 : 1}
                      fill={color}
                      fillOpacity={isHovered ? 1 : 0.88}
                      stroke={isHovered ? '#ffffff' : 'none'}
                      strokeWidth={isHovered ? 1.5 : 0}
                    />

                    {/* 柱顶数字 */}
                    {d.rebalanceCount > 0 && (
                      <text
                        x={cx}
                        y={barY - 6}
                        textAnchor="middle"
                        fill={color}
                        fontSize="11"
                        fontWeight="600"
                        fontFamily="JetBrains Mono, monospace"
                      >
                        {d.rebalanceCount}
                      </text>
                    )}

                    {/* X 轴日期 */}
                    <text
                      x={cx}
                      y={padTop + plotH + 20}
                      textAnchor="middle"
                      fill={isHovered ? '#f1f5f9' : '#94a3b8'}
                      fontSize="11"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {d.label}
                    </text>
                  </g>
                );
              })}
            </svg>

            {/* 悬停浮层 Tooltip */}
            {hoveredItem && (
              <div
                className="absolute z-20 pointer-events-none rounded-lg border border-slate-700 bg-slate-950/95 px-3 py-2.5 text-xs shadow-xl space-y-1 font-mono tabular-nums"
                style={{
                  left: `${Math.min(78, Math.max(12, ((padLeft + (hoveredIdx ?? 0) * slotWidth + slotWidth / 2) / width) * 100))}%`,
                  top: '12px',
                  transform: 'translateX(-50%)',
                }}
              >
                <div className="font-semibold text-slate-100">{hoveredItem.date}</div>
                <div className="flex items-center justify-between gap-4 text-slate-300">
                  <span>对冲调仓次数</span>
                  <span className="font-semibold" style={{ color: getZoneColor(hoveredItem.zone) }}>
                    {hoveredItem.rebalanceCount} 次
                  </span>
                </div>
                <div className="flex items-center justify-between gap-4 text-slate-400">
                  <span>区间重开次数</span>
                  <span>{hoveredItem.recenterCount} 次</span>
                </div>
                <div
                  className="pt-1 border-t border-slate-800 text-[11px]"
                  style={{ color: getZoneColor(hoveredItem.zone) }}
                >
                  {getZoneLabel(hoveredItem.zone)}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* 图表下方明确标注：正常调仓 vs 频繁调仓 区间建议 */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-3 pt-1 text-xs">
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 space-y-1">
          <div className="font-semibold text-emerald-400 font-mono tabular-nums">
            正常调仓区间：0 ~ {normalMax} 次/天
          </div>
          <p className="text-slate-400 leading-relaxed">
            自适应阈值稳态运行。仅在趋势明显位移时精准对冲，手续费收益能轻松覆盖滑点。
          </p>
        </div>

        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 space-y-1">
          <div className="font-semibold text-amber-400 font-mono tabular-nums">
            偏活跃区间：{normalMax + 1} ~ {frequentMin - 1} 次/天
          </div>
          <p className="text-slate-400 leading-relaxed">
            行情短期急涨急跌时的正常应对；系统会自动触发防锯齿阻尼并略微放宽阈值。
          </p>
        </div>

        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 space-y-1">
          <div className="font-semibold text-rose-400 font-mono tabular-nums">
            频繁调仓区间：≥ {frequentMin} 次/天
          </div>
          <p className="text-slate-400 leading-relaxed">
            连续多日触及该区间说明存在反复来回锯齿，易积累买卖价差磨损，建议检查阈值是否设为固定过窄。
          </p>
        </div>
      </div>
    </section>
  );
}
