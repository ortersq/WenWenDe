import type {
  BotStatePayload,
  DailyRebalancePoint,
  PnlAttributionPoint,
  RebalanceZone,
  TerminalAnalyticsPayload,
} from '../types/terminal';

export const NORMAL_REBALANCE_MAX_DAILY = 6;
export const FREQUENT_REBALANCE_MIN_DAILY = 12;

const LOG_TS_RE = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/;
const PATROL_LOG_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[巡检\] 总资产=\$([\d.]+) \(净盈亏 ([+-]?[\d.]+) \/ ([+-]?[\d.]+)%\).*\| HL空单=([-\d.]+) ETH \(净值=\$([\d.]+),/;
const GRID_PATROL_LOG_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[网格巡检[^\]]*\] 总资产=\$([\d.]+) \(净盈亏 ([+-]?[\d.]+) \/ ([+-]?[\d.]+)%\)/;

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

export function formatLocalDateYmd(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export function formatTimeLabel(tsMs: number): string {
  const d = new Date(tsMs);
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${m}/${day} ${hh}:${mm}`;
}

function parseLogTimestampMs(tsStr: string): number | null {
  const m = LOG_TS_RE.exec(tsStr.trim());
  if (!m) return null;
  const dt = new Date(
    Number(m[1]),
    Number(m[2]) - 1,
    Number(m[3]),
    Number(m[4]),
    Number(m[5]),
    Number(m[6]),
  );
  const ms = dt.getTime();
  return Number.isFinite(ms) ? ms : null;
}

export function classifyRebalanceZone(count: number): RebalanceZone {
  if (count >= FREQUENT_REBALANCE_MIN_DAILY) return 'frequent';
  if (count > NORMAL_REBALANCE_MAX_DAILY) return 'elevated';
  return 'normal';
}

export function parseDailyRebalancesFromLogs(
  rawLines: readonly string[],
  options?: { days?: number; referenceDateYmd?: string; includeDryRun?: boolean },
): DailyRebalancePoint[] {
  const days = Math.max(1, Math.min(30, options?.days ?? 7));
  const includeDryRun = Boolean(options?.includeDryRun);

  let latestLogYmd = '';
  const rebalanceByDate = new Map<string, number>();
  const recenterByDate = new Map<string, number>();

  for (const line of rawLines) {
    const m = LOG_TS_RE.exec(line);
    if (!m) continue;
    const ymd = `${m[1]}-${m[2]}-${m[3]}`;
    if (!latestLogYmd || ymd > latestLogYmd) {
      latestLogYmd = ymd;
    }

    const isLiveOrder = line.includes('发送真实订单:') || line.includes('[网格成交');
    const isDryRunOrder =
      includeDryRun && (line.includes('[DRY_RUN] 将执行:') || line.includes('[DRY_RUN · '));
    if (isLiveOrder || isDryRunOrder) {
      rebalanceByDate.set(ymd, (rebalanceByDate.get(ymd) ?? 0) + 1);
      continue;
    }

    if (
      line.includes('ETH LP 已全自动重开新区间') ||
      line.includes('全自动重开 ETH LP') ||
      line.includes('重开新区间') ||
      line.includes('一键重新开始完成')
    ) {
      recenterByDate.set(ymd, (recenterByDate.get(ymd) ?? 0) + 1);
    }
  }

  let endYmd = options?.referenceDateYmd || formatLocalDateYmd(new Date());
  if (latestLogYmd && latestLogYmd > endYmd) {
    endYmd = latestLogYmd;
  }

  const [ey, em, ed] = endYmd.split('-').map(Number);
  const endDate = new Date(ey, (em || 1) - 1, ed || 1);

  const result: DailyRebalancePoint[] = [];
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    const cur = new Date(endDate.getFullYear(), endDate.getMonth(), endDate.getDate() - offset);
    const ymd = formatLocalDateYmd(cur);
    const label = `${String(cur.getMonth() + 1).padStart(2, '0')}/${String(cur.getDate()).padStart(2, '0')}`;
    const rebalanceCount = rebalanceByDate.get(ymd) ?? 0;
    const recenterCount = recenterByDate.get(ymd) ?? 0;
    const totalCount = rebalanceCount + recenterCount;
    result.push({
      date: ymd,
      label,
      rebalanceCount,
      recenterCount,
      totalCount,
      zone: classifyRebalanceZone(rebalanceCount),
    });
  }

  return result;
}

export interface HistoryJsonlRecord {
  ts: number;
  initial_capital_usd?: number;
  total_portfolio_usd: number;
  net_pnl_usd: number;
  hl_unrealized_pnl_usd: number;
  lp_realized_pnl_usd?: number;
  unclaimed_fees_usd?: number;
}

export function parseHistoryJsonlLines(lines: readonly string[]): HistoryJsonlRecord[] {
  const out: HistoryJsonlRecord[] = [];
  for (const raw of lines) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    try {
      const obj = JSON.parse(trimmed) as Partial<HistoryJsonlRecord>;
      if (
        typeof obj.ts === 'number' &&
        Number.isFinite(obj.ts) &&
        typeof obj.total_portfolio_usd === 'number' &&
        Number.isFinite(obj.total_portfolio_usd) &&
        typeof obj.net_pnl_usd === 'number' &&
        Number.isFinite(obj.net_pnl_usd) &&
        typeof obj.hl_unrealized_pnl_usd === 'number' &&
        Number.isFinite(obj.hl_unrealized_pnl_usd)
      ) {
        out.push({
          ts: obj.ts,
          initial_capital_usd:
            typeof obj.initial_capital_usd === 'number' && Number.isFinite(obj.initial_capital_usd)
              ? obj.initial_capital_usd
              : undefined,
          total_portfolio_usd: obj.total_portfolio_usd,
          net_pnl_usd: obj.net_pnl_usd,
          hl_unrealized_pnl_usd: obj.hl_unrealized_pnl_usd,
          lp_realized_pnl_usd:
            typeof obj.lp_realized_pnl_usd === 'number' && Number.isFinite(obj.lp_realized_pnl_usd)
              ? obj.lp_realized_pnl_usd
              : round2(obj.net_pnl_usd - obj.hl_unrealized_pnl_usd),
          unclaimed_fees_usd:
            typeof obj.unclaimed_fees_usd === 'number' && Number.isFinite(obj.unclaimed_fees_usd)
              ? obj.unclaimed_fees_usd
              : undefined,
        });
      }
    } catch {
      // Ignore partial or malformed tail line during concurrent write
    }
  }
  return out.sort((a, b) => a.ts - b.ts);
}

interface ParsedPatrolSample {
  ts: number;
  totalPortfolio: number;
  netPnl: number;
  hlAccountVal: number | null;
}

function extractLatestEpochPatrolSamples(rawLogLines: readonly string[]): ParsedPatrolSample[] {
  let samples: ParsedPatrolSample[] = [];
  let prevTotal: number | null = null;

  for (const line of rawLogLines) {
    if (
      line.includes('一键重新开始完成') ||
      line.includes('已清空旧 NFT 绑定与初始本金基准')
    ) {
      samples = [];
      prevTotal = null;
      continue;
    }

    const lpMatch = PATROL_LOG_RE.exec(line);
    const gridMatch = lpMatch ? null : GRID_PATROL_LOG_RE.exec(line);
    const m = lpMatch || gridMatch;
    if (!m) continue;
    const ts = parseLogTimestampMs(m[1]);
    const total = Number(m[2]);
    const netPnl = Number(m[3]);
    const hlAccountVal = lpMatch ? Number(lpMatch[6]) : null;
    if (
      !ts ||
      !Number.isFinite(total) ||
      !Number.isFinite(netPnl) ||
      (hlAccountVal !== null && !Number.isFinite(hlAccountVal))
    ) {
      continue;
    }

    // Start a clean epoch if capital jumps >30% (topup/reset)
    if (prevTotal !== null && prevTotal > 0 && Math.abs(total - prevTotal) / prevTotal > 0.3) {
      samples = [];
    }

    prevTotal = total;
    samples.push({ ts, totalPortfolio: total, netPnl, hlAccountVal });
  }

  return samples;
}

export function downsamplePnlPoints(
  points: readonly PnlAttributionPoint[],
  maxPoints = 96,
): PnlAttributionPoint[] {
  if (points.length <= maxPoints || maxPoints < 4) {
    return [...points];
  }
  const result: PnlAttributionPoint[] = [points[0]];
  const innerCount = maxPoints - 2;
  const span = points.length - 2;
  let lastIdx = 0;

  for (let i = 0; i < innerCount; i += 1) {
    const idx = 1 + Math.round((i * (span - 1)) / Math.max(1, innerCount - 1));
    if (idx > lastIdx && idx < points.length - 1) {
      result.push(points[idx]);
      lastIdx = idx;
    }
  }

  result.push(points[points.length - 1]);
  return result;
}

export function buildPnlAttributionSeries(input: {
  historyRecords: readonly HistoryJsonlRecord[];
  rawLogLines: readonly string[];
  botState: BotStatePayload | null;
  maxPoints?: number;
}): PnlAttributionPoint[] {
  const { historyRecords, rawLogLines, botState, maxPoints = 96 } = input;

  // 1. Filter history records to the latest capital epoch
  let epochHistory: HistoryJsonlRecord[] = [];
  let prevHistCap: number | null = null;
  for (const rec of historyRecords) {
    const capRef = rec.initial_capital_usd ?? rec.total_portfolio_usd;
    if (prevHistCap !== null && prevHistCap > 0 && Math.abs(capRef - prevHistCap) / prevHistCap > 0.25) {
      epochHistory = [];
    }
    prevHistCap = capRef;
    epochHistory.push(rec);
  }

  const points: PnlAttributionPoint[] = epochHistory.map((rec) => ({
    ts: rec.ts,
    timeLabel: formatTimeLabel(rec.ts),
    lpRealizedPnl: round2(rec.lp_realized_pnl_usd ?? rec.net_pnl_usd - rec.hl_unrealized_pnl_usd),
    hlUnrealizedPnl: round2(rec.hl_unrealized_pnl_usd),
    netPnl: round2(rec.net_pnl_usd),
    totalPortfolio: round2(rec.total_portfolio_usd),
    unclaimedFees: rec.unclaimed_fees_usd !== undefined ? round2(rec.unclaimed_fees_usd) : null,
  }));

  // 2. Backfill earlier points in the active epoch from bot.log [巡检] lines if needed
  const earliestHistoryTs = points.length > 0 ? points[0].ts : Number.POSITIVE_INFINITY;
  const patrolSamples = extractLatestEpochPatrolSamples(rawLogLines);

  if (patrolSamples.length > 0) {
    const hlEquityNow = botState?.hyperliquid?.account_val;
    const hlUnrNow = botState?.hyperliquid?.unrealized_pnl ?? botState?.pnl?.hl_unrealized_pnl_usd;
    const totalNow = botState?.pnl?.total_portfolio_usd;
    const lastPatrol = patrolSamples[patrolSamples.length - 1];
    const sameEpochAsBotState =
      typeof totalNow === 'number' &&
      totalNow > 0 &&
      Math.abs(lastPatrol.totalPortfolio - totalNow) / totalNow <= 0.2;

    const hlCashBase =
      sameEpochAsBotState && typeof hlEquityNow === 'number' && typeof hlUnrNow === 'number'
        ? hlEquityNow - hlUnrNow
        : null;

    const backfill: PnlAttributionPoint[] = [];
    let lastSampleTs = 0;
    for (const s of patrolSamples) {
      if (s.ts >= earliestHistoryTs - 30_000) continue;
      // Keep ~3 min spacing for backfill
      if (s.ts - lastSampleTs < 150_000 && s !== lastPatrol) continue;
      lastSampleTs = s.ts;

      const estHlUnr =
        hlCashBase !== null && s.hlAccountVal !== null ? round2(s.hlAccountVal - hlCashBase) : 0;
      const estLpPnl = round2(s.netPnl - estHlUnr);
      backfill.push({
        ts: s.ts,
        timeLabel: formatTimeLabel(s.ts),
        lpRealizedPnl: estLpPnl,
        hlUnrealizedPnl: estHlUnr,
        netPnl: round2(s.netPnl),
        totalPortfolio: round2(s.totalPortfolio),
        unclaimedFees: null,
      });
    }

    if (backfill.length > 0) {
      points.unshift(...backfill);
    }
  }

  // 3. Always anchor/append current live botState snapshot so latest curve end matches KPI cards
  if (botState?.pnl) {
    const liveTs = botState.timestamp ? Date.parse(botState.timestamp) : Date.now();
    const safeTs = Number.isFinite(liveTs) ? liveTs : Date.now();
    const liveNet = round2(botState.pnl.net_pnl_usd);
    const liveHl = round2(
      botState.pnl.hl_unrealized_pnl_usd ?? botState.hyperliquid?.unrealized_pnl ?? 0,
    );
    const liveLp = round2(botState.pnl.lp_realized_pnl_usd ?? liveNet - liveHl);
    const livePoint: PnlAttributionPoint = {
      ts: safeTs,
      timeLabel: formatTimeLabel(safeTs),
      lpRealizedPnl: liveLp,
      hlUnrealizedPnl: liveHl,
      netPnl: liveNet,
      totalPortfolio: round2(botState.pnl.total_portfolio_usd),
      unclaimedFees: round2(botState.pnl.total_unclaimed_fees_usd),
    };

    const lastPt = points[points.length - 1];
    if (!lastPt || safeTs - lastPt.ts >= 15_000) {
      points.push(livePoint);
    } else {
      points[points.length - 1] = livePoint;
    }
  }

  return downsamplePnlPoints(points, maxPoints);
}

export function buildTerminalAnalytics(input: {
  rawLogLines: readonly string[];
  historyJsonlLines: readonly string[];
  botState: BotStatePayload | null;
  includeDryRun?: boolean;
  referenceDateYmd?: string;
}): TerminalAnalyticsPayload {
  const dailyRebalances = parseDailyRebalancesFromLogs(input.rawLogLines, {
    days: 7,
    includeDryRun: input.includeDryRun,
    referenceDateYmd: input.referenceDateYmd,
  });

  const totalRebalances7d = dailyRebalances.reduce((acc, d) => acc + d.rebalanceCount, 0);
  const totalRecenters7d = dailyRebalances.reduce((acc, d) => acc + d.recenterCount, 0);
  const todayRebalances = dailyRebalances[dailyRebalances.length - 1]?.rebalanceCount ?? 0;

  const historyRecords = parseHistoryJsonlLines(input.historyJsonlLines);
  const pnlHistory = buildPnlAttributionSeries({
    historyRecords,
    rawLogLines: input.rawLogLines,
    botState: input.botState,
    maxPoints: 96,
  });

  return {
    dailyRebalances,
    rebalanceSummary: {
      days: dailyRebalances.length,
      totalRebalances7d,
      totalRecenters7d,
      avgDailyRebalances: round2(totalRebalances7d / Math.max(1, dailyRebalances.length)),
      todayRebalances,
      normalMaxDaily: NORMAL_REBALANCE_MAX_DAILY,
      frequentMinDaily: FREQUENT_REBALANCE_MIN_DAILY,
    },
    pnlHistory,
  };
}
