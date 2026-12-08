import React from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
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

interface CustomTooltipProps {
  active?: boolean;
  payload?: Array<{ payload: DailyRebalancePoint }>;
}

function RebalanceTooltip({ active, payload }: CustomTooltipProps) {
  if (!active || !payload || payload.length === 0) return null;
  const item = payload[0].payload;
  const color = getZoneColor(item.zone);

  return (
    <div className="rounded-lg border border-slate-700 bg-slate-950/95 px-3 py-2.5 text-xs shadow-lg space-y-1 font-mono tabular-nums">
      <div className="font-semibold text-slate-100">{item.date}</div>
      <div className="flex items-center justify-between gap-4 text-slate-300">
        <span>对冲调仓次数</span>
        <span className="font-semibold" style={{ color }}>
          {item.rebalanceCount} 次
        </span>
      </div>
      <div className="flex items-center justify-between gap-4 text-slate-400">
        <span>区间重开次数</span>
        <span>{item.recenterCount} 次</span>
      </div>
      <div className="pt-1 border-t border-slate-800 text-[11px]" style={{ color }}>
        {getZoneLabel(item.zone)}
      </div>
    </div>
  );
}

export function RebalanceFrequencyChart({ analytics, onJumpToLogs }: RebalanceFrequencyChartProps) {
  const dailyData = analytics?.dailyRebalances ?? [];
  const summary = analytics?.rebalanceSummary;
  const normalMax = summary?.normalMaxDaily ?? 6;
  const frequentMin = summary?.frequentMinDaily ?? 12;

  const hasAnyRebalance = dailyData.some((d) => d.rebalanceCount > 0 || d.recenterCount > 0);
  const maxBarVal = Math.max(
    frequentMin + 2,
    ...dailyData.map((d) => d.rebalanceCount),
  );

  const todayCount = summary?.todayRebalances ?? 0;
  const total7d = summary?.totalRebalances7d ?? 0;
  const avg7d = summary?.avgDailyRebalances ?? 0;
  const todayZone =
    todayCount >= frequentMin ? 'frequent' : todayCount > normalMax ? 'elevated' : 'normal';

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
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-3">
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

          <div className="h-56 w-full min-w-0" data-testid="rebalance-frequency-chart">
            <ResponsiveContainer width="100%" height="100%">
              <BarChart
                data={dailyData}
                margin={{ top: 20, right: 20, left: -8, bottom: 4 }}
                barCategoryGap="26%"
              >
                <CartesianGrid stroke="#1e293b" strokeDasharray="3 3" vertical={false} />
                <XAxis
                  dataKey="label"
                  stroke="#64748b"
                  tick={{ fill: '#94a3b8', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={{ stroke: '#1e293b' }}
                  tickLine={false}
                />
                <YAxis
                  allowDecimals={false}
                  domain={[0, maxBarVal]}
                  tickCount={5}
                  stroke="#64748b"
                  tick={{ fill: '#94a3b8', fontSize: 11, fontFamily: 'JetBrains Mono, monospace' }}
                  axisLine={false}
                  tickLine={false}
                />
                <Tooltip
                  cursor={{ fill: 'rgba(148, 163, 184, 0.08)' }}
                  content={<RebalanceTooltip />}
                />
                <ReferenceLine
                  y={normalMax}
                  stroke="#10b981"
                  strokeDasharray="4 4"
                  strokeOpacity={0.65}
                  label={{
                    value: `正常上限 ${normalMax}次`,
                    position: 'insideTopRight',
                    fill: '#34d399',
                    fontSize: 10,
                  }}
                />
                <ReferenceLine
                  y={frequentMin}
                  stroke="#f43f5e"
                  strokeDasharray="4 4"
                  strokeOpacity={0.7}
                  label={{
                    value: `频繁警戒 ${frequentMin}次`,
                    position: 'insideTopRight',
                    fill: '#fb7185',
                    fontSize: 10,
                  }}
                />
                <Bar dataKey="rebalanceCount" name="日调仓次数" radius={[4, 4, 0, 0]} maxBarSize={44}>
                  {dailyData.map((entry) => (
                    <Cell key={entry.date} fill={getZoneColor(entry.zone)} fillOpacity={0.9} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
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
