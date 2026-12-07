import React, { useMemo, useState } from 'react';
import { RefreshCw, TrendingUp, TrendingDown, Minus } from 'lucide-react';
import type { MarketCoin, MarketRange, MarketTrendResponse } from '../types/terminal';
import { analyzeMarketTrend } from '../utils/marketTrend';

interface MarketTrendSectionProps {
  coin: MarketCoin;
  range: MarketRange;
  data: MarketTrendResponse | null;
  loading: boolean;
  error: string | null;
  activeEthRange?: { lower: number; upper: number; inRange: boolean } | null;
  onCoinChange: (coin: MarketCoin) => void;
  onRangeChange: (range: MarketRange) => void;
  onRefresh: () => void;
}

const COIN_OPTIONS: Array<{ value: MarketCoin; label: string }> = [
  { value: 'ETH', label: 'ETH (以太坊)' },
  { value: 'BTC', label: 'BTC (比特币)' },
];

const RANGE_OPTIONS: Array<{ value: MarketRange; label: string }> = [
  { value: '24h', label: '近 24 小时' },
  { value: '7d', label: '近 7 天' },
  { value: '30d', label: '近 30 天' },
];

function formatPrice(px: number): string {
  if (!Number.isFinite(px) || px <= 0) return '--';
  if (px >= 1000) return `$${px.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })}`;
  return `$${px.toFixed(2)}`;
}

function formatPricePrecise(px: number): string {
  if (!Number.isFinite(px) || px <= 0) return '--';
  if (px >= 10000) return `$${px.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}`;
  return `$${px.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function formatCandleTime(ts: number, range: MarketRange): string {
  const d = new Date(ts);
  if (range === '24h') {
    return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
  }
  if (range === '7d') {
    return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:00`;
  }
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

export function MarketTrendSection({
  coin,
  range,
  data,
  loading,
  error,
  activeEthRange,
  onCoinChange,
  onRangeChange,
  onRefresh,
}: MarketTrendSectionProps) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);

  const snapshot = data?.snapshots?.[coin] ?? null;
  const btcSnap = data?.snapshots?.BTC ?? null;
  const ethSnap = data?.snapshots?.ETH ?? null;
  const candles = data?.candles ?? [];

  const analysis = useMemo(
    () =>
      analyzeMarketTrend(
        candles,
        coin,
        range,
        snapshot?.annualFundingPct ?? 0,
        snapshot?.markPx,
      ),
    [candles, coin, range, snapshot?.annualFundingPct, snapshot?.markPx],
  );

  const activeCandleIndex =
    hoverIdx !== null && hoverIdx >= 0 && hoverIdx < candles.length
      ? hoverIdx
      : candles.length > 0
        ? candles.length - 1
        : null;
  const activeCandle = activeCandleIndex !== null ? candles[activeCandleIndex] : null;

  const chartGeometry = useMemo(() => {
    const width = 800;
    const height = 240;
    const padLeft = 12;
    const padRight = 72;
    const padTop = 18;
    const padBottom = 26;
    const plotW = width - padLeft - padRight;
    const plotH = height - padTop - padBottom;

    if (candles.length === 0) {
      return {
        width,
        height,
        padLeft,
        padRight,
        padTop,
        padBottom,
        plotW,
        plotH,
        minY: 0,
        maxY: 1,
        linePath: '',
        areaPath: '',
        emaPath: '',
        points: [] as Array<{ x: number; y: number; emaY: number }>,
        yTicks: [] as number[],
      };
    }

    const allValues: number[] = [];
    candles.forEach((c, idx) => {
      allValues.push(c.low, c.high, c.close);
      if (analysis.emaSlow[idx]) allValues.push(analysis.emaSlow[idx]);
    });
    if (coin === 'ETH' && activeEthRange) {
      allValues.push(activeEthRange.lower, activeEthRange.upper);
    }

    let minY = Math.min(...allValues);
    let maxY = Math.max(...allValues);
    const span = maxY - minY;
    const margin = span > 0 ? span * 0.08 : minY * 0.02 || 1;
    minY -= margin;
    maxY += margin;

    const toX = (i: number) =>
      candles.length <= 1 ? padLeft + plotW / 2 : padLeft + (i / (candles.length - 1)) * plotW;
    const toY = (v: number) =>
      maxY === minY ? padTop + plotH / 2 : padTop + ((maxY - v) / (maxY - minY)) * plotH;

    const points = candles.map((c, i) => ({
      x: toX(i),
      y: toY(c.close),
      emaY: toY(analysis.emaSlow[i] ?? c.close),
    }));

    const linePath = points
      .map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.y.toFixed(1)}`)
      .join(' ');
    const areaPath =
      points.length > 0
        ? `${linePath} L ${points[points.length - 1].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} L ${points[0].x.toFixed(1)} ${(padTop + plotH).toFixed(1)} Z`
        : '';
    const emaPath = points
      .map((p, idx) => `${idx === 0 ? 'M' : 'L'} ${p.x.toFixed(1)} ${p.emaY.toFixed(1)}`)
      .join(' ');

    const yTicks = [maxY - margin, (maxY + minY) / 2, minY + margin];

    return {
      width,
      height,
      padLeft,
      padRight,
      padTop,
      padBottom,
      plotW,
      plotH,
      minY,
      maxY,
      toY,
      linePath,
      areaPath,
      emaPath,
      points,
      yTicks,
    };
  }, [candles, analysis.emaSlow, coin, activeEthRange]);

  const regimeColor =
    analysis.regime === '上升趋势'
      ? 'text-emerald-400'
      : analysis.regime === '下跌趋势'
        ? 'text-rose-400'
        : 'text-amber-300';

  const RegimeIcon =
    analysis.regime === '上升趋势'
      ? TrendingUp
      : analysis.regime === '下跌趋势'
        ? TrendingDown
        : Minus;

  return (
    <section id="market-trend" className="scroll-mt-20 rounded-xl border border-slate-800 bg-slate-900 p-6 space-y-5">
      {/* 标题与交互切换栏 */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-4 border-b border-slate-800">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-slate-100">BTC / ETH 趋势查询与稳健策略参考</h2>
          <p className="text-xs text-slate-400 mt-1">
            实时评估近 24h / 7d / 30d 趋势与 LP 区间宽度（主源拥堵时自动切换 Binance / OKX 备用行情）。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 shrink-0">
          <div role="group" aria-label="查询币种" className="flex items-center gap-1 p-1 rounded-lg bg-slate-950 border border-slate-800">
            {COIN_OPTIONS.map((item) => (
              <button
                key={item.value}
                type="button"
                onClick={() => {
                  setHoverIdx(null);
                  onCoinChange(item.value);
                }}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                  coin === item.value
                    ? 'bg-emerald-500 text-slate-950 font-semibold'
                    : 'text-slate-300 hover:text-slate-100 hover:bg-slate-800/70'
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>

          <div role="group" aria-label="时间周期" className="flex items-center gap-1 p-1 rounded-lg bg-slate-950 border border-slate-800">
            {RANGE_OPTIONS.map((item) => (
              <button
                key={item.value}
                type="button"
                onClick={() => {
                  setHoverIdx(null);
                  onRangeChange(item.value);
                }}
                className={`px-3 py-1.5 rounded-md text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
                  range === item.value
                    ? 'bg-slate-800 text-slate-100 font-semibold'
                    : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {item.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="px-3.5 py-2 rounded-lg border border-slate-700 hover:bg-slate-800 text-slate-200 text-xs font-medium transition-colors inline-flex items-center gap-1.5 whitespace-nowrap shrink-0 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            {loading ? '查询中...' : '立即查询'}
          </button>
        </div>
      </div>

      {/* BTC 与 ETH 横向对比速览条 */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {[
          { label: 'BTC 比特币行情参照', snap: btcSnap, key: 'BTC' as MarketCoin },
          { label: 'ETH 以太坊做市主力', snap: ethSnap, key: 'ETH' as MarketCoin },
        ].map(({ label, snap, key }) => (
          <button
            key={key}
            type="button"
            onClick={() => {
              setHoverIdx(null);
              onCoinChange(key);
            }}
            className={`w-full text-left rounded-lg border px-4 py-3 flex items-center justify-between gap-4 transition-colors ${
              coin === key
                ? 'border-emerald-500/40 bg-slate-950'
                : 'border-slate-800 bg-slate-950/60 hover:border-slate-700'
            }`}
          >
            <div className="min-w-0">
              <div className="text-xs text-slate-400">{label}</div>
              <div className="font-mono tabular-nums text-lg font-semibold text-slate-100 mt-0.5">
                {snap ? formatPricePrecise(snap.markPx) : '--'}
              </div>
            </div>
            <div className="text-right font-mono tabular-nums text-xs space-y-1 shrink-0">
              <div className={snap && snap.dayChangePct >= 0 ? 'text-emerald-400' : 'text-rose-400'}>
                24h {snap ? `${snap.dayChangePct >= 0 ? '+' : ''}${snap.dayChangePct.toFixed(2)}%` : '--'}
              </div>
              <div className="text-slate-400">
                空头年化费率 {snap ? `${snap.annualFundingPct >= 0 ? '+' : ''}${snap.annualFundingPct.toFixed(2)}%` : '--'}
              </div>
            </div>
          </button>
        ))}
      </div>

      {error && (
        <div role="alert" className="rounded-lg border border-rose-500/40 bg-rose-950/30 p-3.5 flex items-center justify-between gap-4 text-xs text-rose-200">
          <span>走势查询提示：{error}</span>
          <button
            type="button"
            onClick={onRefresh}
            className="px-3 py-1 rounded bg-rose-600 hover:bg-rose-500 text-white font-medium whitespace-nowrap shrink-0"
          >
            重试查询
          </button>
        </div>
      )}

      {/* 主体：左图右分析 */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6 items-stretch">
        {/* 左侧 2/3：走势折线图 + EMA21 + 区间叠加 */}
        <div className="lg:col-span-2 rounded-lg border border-slate-800 bg-slate-950 p-4 flex flex-col justify-between space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2 font-mono tabular-nums text-slate-300">
              <span className="font-semibold text-slate-100">{coin}/USDC</span>
              <span aria-hidden="true" className="text-slate-600">·</span>
              <span>
                {activeCandle
                  ? `${formatCandleTime(activeCandle.timestamp, range)} 收盘 ${formatPricePrecise(activeCandle.close)} (高 ${formatPrice(activeCandle.high)} / 低 ${formatPrice(activeCandle.low)})`
                  : '等待走势数据'}
              </span>
            </div>
            <div className="flex items-center gap-3 text-xs text-slate-400">
              <span>实线：收盘价</span>
              <span className="text-amber-300">虚线：EMA21 均线</span>
              {coin === 'ETH' && activeEthRange && (
                <span className="text-sky-300">蓝带：当前 LP 区间</span>
              )}
            </div>
          </div>

          {loading && candles.length === 0 ? (
            <div className="h-60 flex items-center justify-center text-sm text-slate-400">
              正在获取 {coin} 最近行情走势...
            </div>
          ) : candles.length === 0 ? (
            <div className="h-60 flex flex-col items-center justify-center gap-3 text-center text-slate-400">
              <p className="text-sm">暂未获取到 {coin} 历史 K 线数据</p>
              <button
                type="button"
                onClick={onRefresh}
                className="px-3.5 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 text-xs font-medium"
              >
                重新加载走势
              </button>
            </div>
          ) : (
            <div className="w-full" onMouseLeave={() => setHoverIdx(null)}>
              <svg
                viewBox={`0 0 ${chartGeometry.width} ${chartGeometry.height}`}
                className="w-full h-auto aspect-[800/240] select-none"
                role="img"
                aria-label={`${coin} ${range} 价格走势图`}
              >
                <defs>
                  <linearGradient id="trendAreaGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor={analysis.changePct >= 0 ? '#10b981' : '#f43f5e'} stopOpacity="0.22" />
                    <stop offset="100%" stopColor={analysis.changePct >= 0 ? '#10b981' : '#f43f5e'} stopOpacity="0.01" />
                  </linearGradient>
                </defs>

                {/* Y轴网格线 */}
                {chartGeometry.yTicks.map((tick, idx) => {
                  const y = chartGeometry.toY ? chartGeometry.toY(tick) : 0;
                  return (
                    <g key={idx}>
                      <line
                        x1={chartGeometry.padLeft}
                        x2={chartGeometry.padLeft + chartGeometry.plotW}
                        y1={y}
                        y2={y}
                        stroke="#1e293b"
                        strokeWidth="1"
                      />
                      <text
                        x={chartGeometry.padLeft + chartGeometry.plotW + 8}
                        y={y + 4}
                        fill="#94a3b8"
                        fontSize="11"
                        fontFamily="JetBrains Mono, monospace"
                      >
                        {formatPrice(tick)}
                      </text>
                    </g>
                  );
                })}

                {/* 当前活跃 ETH LP 区间带（仅看 ETH 且已有仓位时叠加参考） */}
                {coin === 'ETH' && activeEthRange && chartGeometry.toY && (
                  (() => {
                    const yTop = Math.max(chartGeometry.padTop, Math.min(chartGeometry.padTop + chartGeometry.plotH, chartGeometry.toY(activeEthRange.upper)));
                    const yBot = Math.max(chartGeometry.padTop, Math.min(chartGeometry.padTop + chartGeometry.plotH, chartGeometry.toY(activeEthRange.lower)));
                    const bandH = Math.max(1, yBot - yTop);
                    return (
                      <g>
                        <rect
                          x={chartGeometry.padLeft}
                          y={yTop}
                          width={chartGeometry.plotW}
                          height={bandH}
                          fill="#38bdf8"
                          fillOpacity="0.08"
                        />
                        <line
                          x1={chartGeometry.padLeft}
                          x2={chartGeometry.padLeft + chartGeometry.plotW}
                          y1={yTop}
                          y2={yTop}
                          stroke="#38bdf8"
                          strokeOpacity="0.55"
                          strokeDasharray="4 4"
                        />
                        <line
                          x1={chartGeometry.padLeft}
                          x2={chartGeometry.padLeft + chartGeometry.plotW}
                          y1={yBot}
                          y2={yBot}
                          stroke="#38bdf8"
                          strokeOpacity="0.55"
                          strokeDasharray="4 4"
                        />
                      </g>
                    );
                  })()
                )}

                {/* 面积填充 & 价格曲线 & EMA21 */}
                <path d={chartGeometry.areaPath} fill="url(#trendAreaGrad)" />
                <path
                  d={chartGeometry.emaPath}
                  fill="none"
                  stroke="#fbbf24"
                  strokeWidth="1.5"
                  strokeDasharray="5 4"
                  strokeOpacity="0.85"
                />
                <path
                  d={chartGeometry.linePath}
                  fill="none"
                  stroke={analysis.changePct >= 0 ? '#10b981' : '#f43f5e'}
                  strokeWidth="2.2"
                  strokeLinejoin="round"
                  strokeLinecap="round"
                />

                {/* 选中/悬停十字点 */}
                {activeCandleIndex !== null && chartGeometry.points[activeCandleIndex] && (
                  <g>
                    <line
                      x1={chartGeometry.points[activeCandleIndex].x}
                      x2={chartGeometry.points[activeCandleIndex].x}
                      y1={chartGeometry.padTop}
                      y2={chartGeometry.padTop + chartGeometry.plotH}
                      stroke="#64748b"
                      strokeDasharray="3 3"
                    />
                    <circle
                      cx={chartGeometry.points[activeCandleIndex].x}
                      cy={chartGeometry.points[activeCandleIndex].y}
                      r="4"
                      fill={analysis.changePct >= 0 ? '#10b981' : '#f43f5e'}
                      stroke="#020617"
                      strokeWidth="1.5"
                    />
                  </g>
                )}

                {/* 底部时间刻度（首/中/尾） */}
                {[0, Math.floor((candles.length - 1) / 2), candles.length - 1]
                  .filter((idx, i, arr) => idx >= 0 && arr.indexOf(idx) === i)
                  .map((idx) => (
                    <text
                      key={idx}
                      x={chartGeometry.points[idx]?.x ?? chartGeometry.padLeft}
                      y={chartGeometry.height - 6}
                      textAnchor={idx === 0 ? 'start' : idx === candles.length - 1 ? 'end' : 'middle'}
                      fill="#64748b"
                      fontSize="11"
                      fontFamily="JetBrains Mono, monospace"
                    >
                      {formatCandleTime(candles[idx].timestamp, range)}
                    </text>
                  ))}

                {/* 透明交互热区 */}
                {chartGeometry.points.map((pt, idx) => {
                  const sliceW = candles.length > 1 ? chartGeometry.plotW / (candles.length - 1) : chartGeometry.plotW;
                  return (
                    <rect
                      key={idx}
                      x={Math.max(chartGeometry.padLeft, pt.x - sliceW / 2)}
                      y={chartGeometry.padTop}
                      width={sliceW}
                      height={chartGeometry.plotH}
                      fill="transparent"
                      onMouseEnter={() => setHoverIdx(idx)}
                      onClick={() => setHoverIdx(idx)}
                    />
                  );
                })}
              </svg>
            </div>
          )}

          {/* 4 项周期统计 */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-3 border-t border-slate-800/80 text-xs font-mono tabular-nums">
            <div>
              <div className="text-slate-400 font-sans">区间涨跌幅</div>
              <div className={`text-sm font-semibold mt-0.5 ${analysis.changePct >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {analysis.hasData ? `${analysis.changePct >= 0 ? '+' : ''}${analysis.changePct.toFixed(2)}%` : '--'}
              </div>
            </div>
            <div>
              <div className="text-slate-400 font-sans">区间高低振幅</div>
              <div className="text-sm font-semibold text-slate-100 mt-0.5">
                {analysis.hasData ? `${analysis.amplitudePct.toFixed(2)}%` : '--'}
              </div>
              <div className="text-[11px] text-slate-500">
                {analysis.hasData ? `${formatPrice(analysis.periodLow)} ~ ${formatPrice(analysis.periodHigh)}` : '--'}
              </div>
            </div>
            <div>
              <div className="text-slate-400 font-sans">年化波动率 / 回撤</div>
              <div className="text-sm font-semibold text-slate-100 mt-0.5">
                {analysis.hasData ? `${analysis.annualizedVolPct.toFixed(1)}% / -${analysis.maxDrawdownPct.toFixed(1)}%` : '--'}
              </div>
            </div>
            <div>
              <div className="text-slate-400 font-sans">EMA7 vs EMA21</div>
              <div className="text-sm font-semibold text-slate-100 mt-0.5">
                {analysis.hasData ? `${formatPrice(analysis.emaFastLatest)} / ${formatPrice(analysis.emaSlowLatest)}` : '--'}
              </div>
            </div>
          </div>
        </div>

        {/* 右侧 1/3：趋势判断与稳健策略建议 */}
        <div className="rounded-lg border border-slate-800 bg-slate-950 p-4 flex flex-col justify-between space-y-4">
          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2 pb-3 border-b border-slate-800">
              <span className="text-xs text-slate-400">当前趋势判断</span>
              <span className={`inline-flex items-center gap-1.5 text-sm font-semibold ${regimeColor}`}>
                <RegimeIcon className="h-4 w-4" />
                {analysis.regime}
              </span>
            </div>

            <p className="text-sm font-medium text-slate-100 leading-relaxed">
              {analysis.strategyHeadline}
            </p>

            <div className="pt-2 space-y-2 border-t border-slate-800/80">
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">建议 LP 区间宽度</span>
                <span className="font-mono tabular-nums font-semibold text-emerald-400">
                  ±{Number((analysis.recommendedRangePct * 100).toFixed(1))}%
                </span>
              </div>
              <div className="flex items-center justify-between text-xs">
                <span className="text-slate-400">按现价参考上下限</span>
                <span className="font-mono tabular-nums text-slate-200">
                  {analysis.hasData
                    ? `${formatPrice(analysis.recommendedLowerPx)} ~ ${formatPrice(analysis.recommendedUpperPx)}`
                    : '--'}
                </span>
              </div>
              {coin === 'ETH' && activeEthRange && (
                <div className="flex items-center justify-between text-xs">
                  <span className="text-slate-400">你当前实盘 LP 区间</span>
                  <span className={`font-mono tabular-nums ${activeEthRange.inRange ? 'text-sky-300' : 'text-amber-300'}`}>
                    {formatPrice(activeEthRange.lower)} ~ {formatPrice(activeEthRange.upper)} ({activeEthRange.inRange ? '区间内' : '已出圈'})
                  </span>
                </div>
              )}
            </div>

            <ul className="space-y-2 pt-2 border-t border-slate-800/80 text-xs text-slate-300 leading-relaxed">
              {analysis.strategyNotes.map((note, idx) => (
                <li key={idx} className="flex items-start gap-2">
                  <span aria-hidden="true" className="text-slate-500 font-mono shrink-0">{idx + 1}.</span>
                  <span>{note}</span>
                </li>
              ))}
            </ul>
          </div>

          <div className="pt-3 border-t border-slate-800 text-[11px] text-slate-500 font-mono">
            {data?.fetchedAt
              ? `数据更新于 ${new Date(data.fetchedAt).toLocaleTimeString('zh-CN')} · K 线周期 ${data.interval}${data.sourceLabel ? ` · ${data.sourceLabel}` : ''}`
              : '数据源：Hyperliquid 官方行情 / 自动备用镜像'}
          </div>
        </div>
      </div>
    </section>
  );
}
