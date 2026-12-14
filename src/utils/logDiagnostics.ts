import type {
  BotStatePayload,
  DailyNetReturnPoint,
  LogDiagnosticsReport,
  LogDiagnosticsSummary,
  RecenterDiagnosticEvent,
} from '../types/terminal';
import {
  formatLocalDateYmd,
  formatTimeLabel,
  parseHistoryJsonlLines,
  type HistoryJsonlRecord,
} from './analytics';

export const DEFAULT_ARB_ETH_RECENTER_GAS_ETH = 0.00018;
export const DEFAULT_ARB_STABLE_RECENTER_GAS_ETH = 0.00014;
const ARB_WETH_ADDR = '0x82af49447d8a07e3bd95bd0d56f35241523fbab1';
const ARB_USDC_ADDR = '0xaf88d065e77c8cc2239327c5edb34a32268e5831';
const ARB_USDT_ADDR = '0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9';

const LOG_TS_RE = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})/;
const PATROL_LOG_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[巡检\] 总资产=\$([\d.]+) \(净盈亏 ([+-]?[\d.]+) \/ ([+-]?[\d.]+)%\).*?\| HL空单=([-\d.]+) ETH \(净值=\$([\d.]+),/;
const GRID_PATROL_LOG_RE =
  /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \[INFO\] \[网格巡检[^\]]*\] 总资产=\$([\d.]+) \(净盈亏 ([+-]?[\d.]+) \/ ([+-]?[\d.]+)%\)/;
const SWAP_DONE_RE = /Swap 完成:\s*收到\s*(\d+)\s*最小单位代币\s*\((0x[a-fA-F0-9]{40})\)/;
const MINT_NFT_RE = /成功铸造 Uniswap V3 LP NFT!\s*Token ID\s*=\s*(\d+)/;
const HL_ORDER_RE =
  /发送真实订单(?:\s*\[([^\]]+)\])?:\s*(买入平空|卖出加空)[^$]*?\(\~\$([\d.]+)\)(?:[^$]*?限价=\$([\d.]+))?/;
const MAKER_FILL_RE =
  /Maker ALO 成交:\s*(买入平空|卖出加空)[^$]*?\(\~\$([\d.]+)\)[^$]*?成交价=\$([\d.]+)(?:.*?省费\s*\+\$([\d.]+))?/;
const GRID_FILL_RE =
  /\[网格成交\s*·\s*([A-Z0-9]+)\]\s*(BUY|SELL)\s+([\d.]+)\s*@\s*\$([\d.]+)/;
const COMPOUND_RE = /\[自动利滚利复投\]\s*正在领取 LP #(\d+)\s*手续费\s*\(\~\$([\d.]+)\)/;
const RECENTER_SETTLE_RE =
  /\[重开结算\]\s*NFT #(\d+)->#(\d+)\s*\|\s*领取手续费=\$([\d.]+)\s*\|\s*换币规模=\$([\d.]+)\s*\|\s*滑点与池费磨损=\$([\d.]+)\s*\|\s*Gas磨损=\$([\d.]+)\s*\(([\d.]+) ETH\)\s*\|\s*合计磨损=\$([\d.]+)/;
const RECENTER_TRIGGER_RE = /正在执行【ETH LP 重置到新台阶】\(([^)]+)\)/;
const STABLE_RECENTER_RE = /检测到稳定币底池持续偏离区间/;
const RECENTER_TG_FALLBACK_RE = /ETH LP 已全自动重开新区间/;

function round2(n: number): number {
  return Math.round(n * 100) / 100;
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

function round6(n: number): number {
  return Math.round(n * 1000000) / 1000000;
}

function parseLogTs(line: string): { ts: number; ymd: string; secStr: string } | null {
  const m = LOG_TS_RE.exec(line.trim());
  if (!m) return null;
  const ymd = `${m[1]}-${m[2]}-${m[3]}`;
  const dt = new Date(
    Number(m[1]),
    Number(m[2]) - 1,
    Number(m[3]),
    Number(m[4]),
    Number(m[5]),
    Number(m[6]),
  );
  const ts = dt.getTime();
  if (!Number.isFinite(ts)) return null;
  return { ts, ymd, secStr: `${ymd} ${m[4]}:${m[5]}:${m[6]}` };
}

function addDaysYmd(ymd: string, deltaDays: number): string {
  const [y, m, d] = ymd.split('-').map(Number);
  const dt = new Date(y, (m || 1) - 1, (d || 1) + deltaDays);
  return formatLocalDateYmd(dt);
}

export interface ParsedBotEventRecord {
  ts: number;
  type: string;
  trigger_source?: string;
  old_nft_id?: number;
  new_nft_id?: number;
  collected_fees_usd?: number;
  swap_notional_usd?: number;
  hl_align_notional_usd?: number;
  slippage_usd?: number;
  gas_eth?: number;
  gas_usd?: number;
  total_wear_usd?: number;
  fees_usd?: number;
  notional_usd?: number;
  est_fee_slip_usd?: number;
  exec_mode?: string;
  saved_vs_taker_usd?: number;
}

export function parseBotEventJsonlLines(lines: readonly string[]): ParsedBotEventRecord[] {
  const events: ParsedBotEventRecord[] = [];
  for (const raw of lines) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    try {
      const obj = JSON.parse(trimmed) as Partial<ParsedBotEventRecord>;
      if (typeof obj.ts === 'number' && Number.isFinite(obj.ts) && typeof obj.type === 'string') {
        events.push(obj as ParsedBotEventRecord);
      }
    } catch {
      // Ignore partial tail line during concurrent write
    }
  }
  return events.sort((a, b) => a.ts - b.ts);
}

interface TimelineSample {
  ts: number;
  ymd: string;
  totalPortfolio: number;
  netPnl: number;
  initialCapitalUsd?: number;
  unclaimedFeesUsd?: number;
  ethPrice?: number;
}

function isEpochResetLine(line: string): boolean {
  return (
    line.includes('一键重新开始完成') ||
    line.includes('执行模式 3：【一键重新开始') ||
    line.includes('已清空旧 NFT 绑定与初始本金基准') ||
    line.includes('已记录初始总本金 INITIAL_CAPITAL_USD=')
  );
}

function findNearestEthPrice(
  ts: number,
  pricePoints: ReadonlyArray<{ ts: number; px: number }>,
  fallbackPx: number,
): number {
  if (pricePoints.length === 0) return fallbackPx;
  let bestPx = fallbackPx;
  let bestDist = Number.POSITIVE_INFINITY;
  for (const pt of pricePoints) {
    const dist = Math.abs(pt.ts - ts);
    if (dist < bestDist) {
      bestDist = dist;
      bestPx = pt.px;
    }
  }
  return bestPx > 0 ? bestPx : fallbackPx;
}

export function analyzeBackendLogs(input: {
  rawLogLines: readonly string[];
  historyJsonlLines?: readonly string[];
  eventJsonlLines?: readonly string[];
  botState?: BotStatePayload | null;
  days?: number;
  referenceDateYmd?: string;
  includeDryRun?: boolean;
}): LogDiagnosticsReport {
  const days = Math.max(1, Math.min(30, Math.round(input.days ?? 7)));
  const rawLogLines = input.rawLogLines ?? [];
  const historyRecords = parseHistoryJsonlLines(input.historyJsonlLines ?? []);
  const structuredEvents = parseBotEventJsonlLines(input.eventJsonlLines ?? []);
  const botState = input.botState ?? null;

  // Determine endYmd of window
  let latestYmd = '';
  for (const line of rawLogLines) {
    const parsed = parseLogTs(line);
    if (parsed && parsed.ymd > latestYmd) latestYmd = parsed.ymd;
  }
  for (const rec of historyRecords) {
    const ymd = formatLocalDateYmd(new Date(rec.ts));
    if (ymd > latestYmd) latestYmd = ymd;
  }
  if (botState?.timestamp) {
    const stMs = Date.parse(botState.timestamp);
    if (Number.isFinite(stMs)) {
      const ymd = formatLocalDateYmd(new Date(stMs));
      if (ymd > latestYmd) latestYmd = ymd;
    }
  }

  let endYmd = input.referenceDateYmd || formatLocalDateYmd(new Date());
  if (!input.referenceDateYmd && latestYmd && latestYmd > endYmd) {
    endYmd = latestYmd;
  }

  const dateWindow: string[] = [];
  for (let offset = days - 1; offset >= 0; offset -= 1) {
    dateWindow.push(addDaysYmd(endYmd, -offset));
  }
  const startDate = dateWindow[0];
  const windowDateSet = new Set(dateWindow);

  // Collect reference ETH prices from HL orders, history records, and botState
  const pricePoints: Array<{ ts: number; px: number }> = [];
  for (const rec of historyRecords) {
    const anyRec = rec as unknown as { eth_price?: number };
    if (typeof anyRec.eth_price === 'number' && anyRec.eth_price > 0) {
      pricePoints.push({ ts: rec.ts, px: anyRec.eth_price });
    }
  }
  for (const line of rawLogLines) {
    const tsInfo = parseLogTs(line);
    if (!tsInfo) continue;
    const ord = HL_ORDER_RE.exec(line);
    if (ord && ord[4]) {
      const px = Number(ord[4]);
      if (Number.isFinite(px) && px > 100) {
        pricePoints.push({ ts: tsInfo.ts, px });
      }
      continue;
    }
    const mk = MAKER_FILL_RE.exec(line);
    if (mk && mk[3]) {
      const px = Number(mk[3]);
      if (Number.isFinite(px) && px > 100) {
        pricePoints.push({ ts: tsInfo.ts, px });
      }
    }
  }
  const liveEthPx =
    botState?.hyperliquid?.mark_px && botState.hyperliquid.mark_px > 0
      ? botState.hyperliquid.mark_px
      : botState?.uniswap?.eth_price && botState.uniswap.eth_price > 0
        ? botState.uniswap.eth_price
        : 1500;

  // Build parsed timeline samples & epoch resets
  const resetTimestamps: number[] = [];
  const logPatrolSamples: TimelineSample[] = [];
  const compoundEvents: Array<{ ts: number; ymd: string; feesUsd: number }> = [];
  const hlOrders: Array<{
    ts: number;
    ymd: string;
    notionalUsd: number;
    estCostUsd: number;
    isMaker: boolean;
    savedVsTakerUsd: number;
  }> = [];
  const manualRestartDates: number[] = [];

  interface PendingRecenterRaw {
    ts: number;
    ymd: string;
    secStr: string;
    kind: 'eth_recenter' | 'stable_recenter';
    triggerReason: string;
  }
  const recenterStarts: PendingRecenterRaw[] = [];
  const logSettledEvents: Array<{
    ts: number;
    oldNftId: number;
    newNftId: number;
    collectedFeesUsd: number;
    swapNotionalUsd: number;
    slippageUsd: number;
    gasUsd: number;
    gasEth: number;
    totalWearUsd: number;
  }> = [];

  for (const line of rawLogLines) {
    const tsInfo = parseLogTs(line);
    if (!tsInfo) continue;

    if (isEpochResetLine(line)) {
      resetTimestamps.push(tsInfo.ts);
    }

    if (line.includes('执行模式 3：【一键重新开始') || line.includes('一键重新开始完成')) {
      if (
        manualRestartDates.length === 0 ||
        tsInfo.ts - manualRestartDates[manualRestartDates.length - 1] > 180_000
      ) {
        if (windowDateSet.has(tsInfo.ymd)) {
          manualRestartDates.push(tsInfo.ts);
        }
      }
    }

    const patrolMatch = PATROL_LOG_RE.exec(line) || GRID_PATROL_LOG_RE.exec(line);
    if (patrolMatch) {
      const total = Number(patrolMatch[2]);
      const netPnl = Number(patrolMatch[3]);
      if (Number.isFinite(total) && Number.isFinite(netPnl)) {
        logPatrolSamples.push({
          ts: tsInfo.ts,
          ymd: tsInfo.ymd,
          totalPortfolio: total,
          netPnl,
        });
      }
      continue;
    }

    if (!windowDateSet.has(tsInfo.ymd)) {
      continue;
    }

    const recTrigger = RECENTER_TRIGGER_RE.exec(line);
    if (recTrigger) {
      recenterStarts.push({
        ts: tsInfo.ts,
        ymd: tsInfo.ymd,
        secStr: tsInfo.secStr,
        kind: 'eth_recenter',
        triggerReason: recTrigger[1].trim(),
      });
      continue;
    }

    if (STABLE_RECENTER_RE.test(line)) {
      recenterStarts.push({
        ts: tsInfo.ts,
        ymd: tsInfo.ymd,
        secStr: tsInfo.secStr,
        kind: 'stable_recenter',
        triggerReason: '稳定币池持续偏离自动重铸',
      });
      continue;
    }

    if (RECENTER_TG_FALLBACK_RE.test(line)) {
      const hasRecentStart = recenterStarts.some(
        (r) => r.kind === 'eth_recenter' && Math.abs(tsInfo.ts - r.ts) <= 180_000,
      );
      if (!hasRecentStart) {
        recenterStarts.push({
          ts: tsInfo.ts,
          ymd: tsInfo.ymd,
          secStr: tsInfo.secStr,
          kind: 'eth_recenter',
          triggerReason: '自动重开新区间',
        });
      }
      continue;
    }

    const settleMatch = RECENTER_SETTLE_RE.exec(line);
    if (settleMatch) {
      logSettledEvents.push({
        ts: tsInfo.ts,
        oldNftId: Number(settleMatch[1]),
        newNftId: Number(settleMatch[2]),
        collectedFeesUsd: Number(settleMatch[3]),
        swapNotionalUsd: Number(settleMatch[4]),
        slippageUsd: Number(settleMatch[5]),
        gasUsd: Number(settleMatch[6]),
        gasEth: Number(settleMatch[7]),
        totalWearUsd: Number(settleMatch[8]),
      });
      continue;
    }

    const compMatch = COMPOUND_RE.exec(line);
    if (compMatch) {
      const feeUsd = Number(compMatch[2]);
      if (Number.isFinite(feeUsd) && feeUsd > 0) {
        compoundEvents.push({ ts: tsInfo.ts, ymd: tsInfo.ymd, feesUsd: feeUsd });
      }
      continue;
    }

    const makerMatch = MAKER_FILL_RE.exec(line);
    if (makerMatch) {
      const notional = Number(makerMatch[2]);
      const saved = makerMatch[4] ? Number(makerMatch[4]) : notional * 0.0003;
      if (Number.isFinite(notional) && notional > 0) {
        hlOrders.push({
          ts: tsInfo.ts,
          ymd: tsInfo.ymd,
          notionalUsd: notional,
          estCostUsd: notional * 0.00015,
          isMaker: true,
          savedVsTakerUsd: Number.isFinite(saved) ? saved : notional * 0.0003,
        });
      }
      continue;
    }

    const orderMatch = HL_ORDER_RE.exec(line);
    if (orderMatch) {
      const modeTag = (orderMatch[1] || '').toUpperCase();
      const notional = Number(orderMatch[3]);
      if (Number.isFinite(notional) && notional > 0) {
        const isMaker = modeTag === 'MAKER_ALO';
        hlOrders.push({
          ts: tsInfo.ts,
          ymd: tsInfo.ymd,
          notionalUsd: notional,
          estCostUsd: notional * (isMaker ? 0.00015 : 0.00045),
          isMaker,
          savedVsTakerUsd: isMaker ? notional * 0.0003 : 0,
        });
      }
      continue;
    }

    const gridFillMatch = GRID_FILL_RE.exec(line);
    if (gridFillMatch) {
      const sz = Number(gridFillMatch[3]);
      const px = Number(gridFillMatch[4]);
      const notional = sz * px;
      if (Number.isFinite(notional) && notional > 0) {
        hlOrders.push({
          ts: tsInfo.ts,
          ymd: tsInfo.ymd,
          notionalUsd: notional,
          estCostUsd: notional * 0.00015,
          isMaker: true,
          savedVsTakerUsd: notional * 0.0003,
        });
      }
    }
  }

  // Merge structured compound & hl_order events without double-counting
  for (const evt of structuredEvents) {
    const ymd = formatLocalDateYmd(new Date(evt.ts));
    if (!windowDateSet.has(ymd)) continue;
    if (evt.type === 'compound' && typeof evt.fees_usd === 'number' && evt.fees_usd > 0) {
      const dup = compoundEvents.some((c) => Math.abs(c.ts - evt.ts) <= 45_000);
      if (!dup) {
        compoundEvents.push({ ts: evt.ts, ymd, feesUsd: evt.fees_usd });
      }
    } else if (evt.type === 'hl_order' && typeof evt.notional_usd === 'number' && evt.notional_usd > 0) {
      const isMakerEvt = (evt.exec_mode || '').toUpperCase() === 'MAKER_ALO';
      const dupIdx = hlOrders.findIndex((o) => Math.abs(o.ts - evt.ts) <= 30_000 && o.isMaker === isMakerEvt);
      if (dupIdx < 0) {
        hlOrders.push({
          ts: evt.ts,
          ymd,
          notionalUsd: evt.notional_usd,
          estCostUsd:
            typeof evt.est_fee_slip_usd === 'number'
              ? evt.est_fee_slip_usd
              : evt.notional_usd * (isMakerEvt ? 0.00015 : 0.00045),
          isMaker: isMakerEvt,
          savedVsTakerUsd:
            typeof evt.saved_vs_taker_usd === 'number'
              ? evt.saved_vs_taker_usd
              : isMakerEvt
                ? evt.notional_usd * 0.0003
                : 0,
        });
      }
    }
  }

  // Pre-collect swap & mint lines inside window to match legacy recenters
  const swapLines: Array<{ ts: number; tokenAddr: string; rawAmt: number }> = [];
  const mintLines: Array<{ ts: number; nftId: number }> = [];
  for (const line of rawLogLines) {
    const tsInfo = parseLogTs(line);
    if (!tsInfo || !windowDateSet.has(tsInfo.ymd)) continue;
    const sw = SWAP_DONE_RE.exec(line);
    if (sw) {
      swapLines.push({ ts: tsInfo.ts, rawAmt: Number(sw[1]), tokenAddr: sw[2].toLowerCase() });
      continue;
    }
    const mt = MINT_NFT_RE.exec(line);
    if (mt) {
      mintLines.push({ ts: tsInfo.ts, nftId: Number(mt[1]) });
    }
  }

  // Build normalized RecenterDiagnosticEvent list
  const recenterEvents: RecenterDiagnosticEvent[] = [];
  const matchedOrderIndices = new Set<number>();

  // First use structured bot_events.jsonl eth_recenter records
  for (const evt of structuredEvents) {
    if (evt.type !== 'eth_recenter') continue;
    const ymd = formatLocalDateYmd(new Date(evt.ts));
    if (!windowDateSet.has(ymd)) continue;
    recenterEvents.push({
      ts: evt.ts,
      timeLabel: formatTimeLabel(evt.ts),
      date: ymd,
      kind: 'eth_recenter',
      triggerReason: evt.trigger_source || '自动重开区间',
      oldNftId: typeof evt.old_nft_id === 'number' ? evt.old_nft_id : null,
      newNftId: typeof evt.new_nft_id === 'number' ? evt.new_nft_id : null,
      swapNotionalUsd: round2(evt.swap_notional_usd ?? 0),
      hlAlignNotionalUsd: round2(evt.hl_align_notional_usd ?? 0),
      collectedFeesUsd: round4(evt.collected_fees_usd ?? 0),
      gasUsd: round4(evt.gas_usd ?? 0),
      gasEth: round6(evt.gas_eth ?? 0),
      slippageUsd: round4(evt.slippage_usd ?? 0),
      totalWearUsd: round4(evt.total_wear_usd ?? (evt.gas_usd ?? 0) + (evt.slippage_usd ?? 0)),
      isEstimated: false,
    });
  }

  for (const start of recenterStarts) {
    // Skip if already covered by structured event
    const coveredByStructured = recenterEvents.some(
      (ev) => ev.kind === start.kind && Math.abs(ev.ts - start.ts) <= 180_000,
    );
    if (coveredByStructured) {
      // Tag HL alignment orders that happened inside recenter window so we don't double-count hedge cost
      hlOrders.forEach((o, idx) => {
        if (o.ts >= start.ts && o.ts <= start.ts + 180_000) {
          matchedOrderIndices.add(idx);
        }
      });
      continue;
    }

    // Check [重开结算] log line within +180s
    const settled = logSettledEvents.find((s) => s.ts >= start.ts && s.ts <= start.ts + 180_000);
    let swapUsd = 0;
    let hlAlignUsd = 0;
    let newNftId: number | null = settled ? settled.newNftId : null;
    const oldNftId: number | null = settled ? settled.oldNftId : null;
    const ethPx = findNearestEthPrice(start.ts, pricePoints, liveEthPx);

    for (const sw of swapLines) {
      if (sw.ts >= start.ts && sw.ts <= start.ts + 150_000) {
        if (sw.tokenAddr === ARB_WETH_ADDR) {
          swapUsd += (sw.rawAmt / 1e18) * ethPx;
        } else if (sw.tokenAddr === ARB_USDC_ADDR || sw.tokenAddr === ARB_USDT_ADDR) {
          swapUsd += sw.rawAmt / 1e6;
        }
      }
    }

    if (!newNftId) {
      const mt = mintLines.find((m) => m.ts >= start.ts && m.ts <= start.ts + 150_000);
      if (mt) newNftId = mt.nftId;
    }

    hlOrders.forEach((o, idx) => {
      if (o.ts >= start.ts && o.ts <= start.ts + 180_000) {
        hlAlignUsd += o.notionalUsd;
        matchedOrderIndices.add(idx);
      }
    });

    if (settled) {
      recenterEvents.push({
        ts: start.ts,
        timeLabel: start.secStr,
        date: start.ymd,
        kind: start.kind,
        triggerReason: start.triggerReason,
        oldNftId,
        newNftId,
        swapNotionalUsd: round2(settled.swapNotionalUsd || swapUsd),
        hlAlignNotionalUsd: round2(hlAlignUsd),
        collectedFeesUsd: round4(settled.collectedFeesUsd),
        gasUsd: round4(settled.gasUsd),
        gasEth: round6(settled.gasEth),
        slippageUsd: round4(settled.slippageUsd),
        totalWearUsd: round4(settled.totalWearUsd),
        isEstimated: false,
      });
    } else {
      // Legacy historical recenter without explicit [重开结算] line
      const estGasEth =
        start.kind === 'eth_recenter'
          ? DEFAULT_ARB_ETH_RECENTER_GAS_ETH
          : DEFAULT_ARB_STABLE_RECENTER_GAS_ETH;
      const estGasUsd = estGasEth * ethPx;
      const estSlippageUsd =
        start.kind === 'eth_recenter'
          ? swapUsd * 0.0008 + hlAlignUsd * 0.0005
          : swapUsd * 0.0002;

      // Try to recover unclaimed fees collected during legacy recenter from historyJsonl drop
      let recoveredCollectedFee = 0;
      if (historyRecords.length > 0) {
        const beforeSnap = [...historyRecords]
          .reverse()
          .find((h) => h.ts <= start.ts && start.ts - h.ts <= 600_000 && (h.unclaimed_fees_usd ?? 0) > 0);
        const afterSnap = historyRecords.find(
          (h) => h.ts > start.ts && h.ts - start.ts <= 600_000 && h.unclaimed_fees_usd !== undefined,
        );
        if (beforeSnap?.unclaimed_fees_usd !== undefined && afterSnap?.unclaimed_fees_usd !== undefined) {
          const drop = beforeSnap.unclaimed_fees_usd - afterSnap.unclaimed_fees_usd;
          const hadCompoundNearby = compoundEvents.some((c) => Math.abs(c.ts - start.ts) <= 600_000);
          if (drop > 0.05 && !hadCompoundNearby) {
            recoveredCollectedFee = drop;
          }
        }
      }

      recenterEvents.push({
        ts: start.ts,
        timeLabel: start.secStr,
        date: start.ymd,
        kind: start.kind,
        triggerReason: start.triggerReason,
        oldNftId: null,
        newNftId,
        swapNotionalUsd: round2(swapUsd),
        hlAlignNotionalUsd: round2(hlAlignUsd),
        collectedFeesUsd: round4(recoveredCollectedFee),
        gasUsd: round4(estGasUsd),
        gasEth: round6(estGasEth),
        slippageUsd: round4(estSlippageUsd),
        totalWearUsd: round4(estGasUsd + estSlippageUsd),
        isEstimated: true,
      });
    }
  }

  recenterEvents.sort((a, b) => a.ts - b.ts);

  // Build unified TimelineSample list for epoch-aware daily net PnL calculation
  const mergedSamples: TimelineSample[] = [];
  const earliestHistTs = historyRecords.length > 0 ? historyRecords[0].ts : Number.POSITIVE_INFINITY;

  for (const s of logPatrolSamples) {
    if (s.ts < earliestHistTs - 30_000) {
      mergedSamples.push(s);
    }
  }
  for (const h of historyRecords) {
    mergedSamples.push({
      ts: h.ts,
      ymd: formatLocalDateYmd(new Date(h.ts)),
      totalPortfolio: h.total_portfolio_usd,
      netPnl: h.net_pnl_usd,
      initialCapitalUsd: h.initial_capital_usd,
      unclaimedFeesUsd: h.unclaimed_fees_usd,
    });
  }
  if (botState?.pnl) {
    const liveTs = botState.timestamp ? Date.parse(botState.timestamp) : Date.now();
    const safeTs = Number.isFinite(liveTs) ? liveTs : Date.now();
    const liveYmd = formatLocalDateYmd(new Date(safeTs));
    if (liveYmd <= endYmd) {
      const lastSample = mergedSamples[mergedSamples.length - 1];
      if (!lastSample || safeTs - lastSample.ts >= 5_000) {
        mergedSamples.push({
          ts: safeTs,
          ymd: liveYmd,
          totalPortfolio: botState.pnl.total_portfolio_usd,
          netPnl: botState.pnl.net_pnl_usd,
          initialCapitalUsd: botState.pnl.initial_capital_usd,
          unclaimedFeesUsd: botState.pnl.total_unclaimed_fees_usd,
        });
      } else {
        mergedSamples[mergedSamples.length - 1] = {
          ts: safeTs,
          ymd: liveYmd,
          totalPortfolio: botState.pnl.total_portfolio_usd,
          netPnl: botState.pnl.net_pnl_usd,
          initialCapitalUsd: botState.pnl.initial_capital_usd,
          unclaimedFeesUsd: botState.pnl.total_unclaimed_fees_usd,
        };
      }
    }
  }

  mergedSamples.sort((a, b) => a.ts - b.ts);

  // Assign capital epoch IDs across mergedSamples so capital top-ups / restarts don't distort daily net return
  interface EpochSample extends TimelineSample {
    epochId: number;
  }
  const epochSamples: EpochSample[] = [];
  let currentEpoch = 1;
  let prevSample: EpochSample | null = null;
  let resetCursor = 0;
  resetTimestamps.sort((a, b) => a - b);

  for (const s of mergedSamples) {
    while (resetCursor < resetTimestamps.length && resetTimestamps[resetCursor] <= s.ts) {
      if (prevSample && resetTimestamps[resetCursor] > prevSample.ts) {
        currentEpoch += 1;
      }
      resetCursor += 1;
    }

    if (prevSample) {
      const capChanged =
        typeof s.initialCapitalUsd === 'number' &&
        typeof prevSample.initialCapitalUsd === 'number' &&
        prevSample.initialCapitalUsd > 0 &&
        Math.abs(s.initialCapitalUsd - prevSample.initialCapitalUsd) / prevSample.initialCapitalUsd > 0.1;
      const portfolioJumped =
        prevSample.totalPortfolio > 0 &&
        Math.abs(s.totalPortfolio - prevSample.totalPortfolio) / prevSample.totalPortfolio > 0.25;
      if (capChanged || portfolioJumped) {
        currentEpoch += 1;
      }
    }

    const tagged: EpochSample = { ...s, epochId: currentEpoch };
    epochSamples.push(tagged);
    prevSample = tagged;
  }

  // Group by (epochId, ymd) keeping closing sample of each segment
  const epochSegmentsByDate = new Map<string, Array<{ epochId: number; endSample: EpochSample }>>();
  const epochLastClosingNet = new Map<number, number>();
  const epochFirstSeenYmd = new Map<number, string>();

  for (const s of epochSamples) {
    if (!epochFirstSeenYmd.has(s.epochId)) {
      epochFirstSeenYmd.set(s.epochId, s.ymd);
    }
    let list = epochSegmentsByDate.get(s.ymd);
    if (!list) {
      list = [];
      epochSegmentsByDate.set(s.ymd, list);
    }
    const existing = list.find((item) => item.epochId === s.epochId);
    if (existing) {
      existing.endSample = s;
    } else {
      list.push({ epochId: s.epochId, endSample: s });
    }
  }

  const allDatesSorted = [...epochSegmentsByDate.keys()].sort();
  const dailyNetDeltaByDate = new Map<string, number>();
  const closingSnapshotByDate = new Map<string, EpochSample>();

  for (const ymd of allDatesSorted) {
    const segs = epochSegmentsByDate.get(ymd) ?? [];
    let dayDelta = 0;
    for (const seg of segs) {
      const baseline = epochLastClosingNet.has(seg.epochId)
        ? (epochLastClosingNet.get(seg.epochId) ?? 0)
        : 0;
      dayDelta += seg.endSample.netPnl - baseline;
      epochLastClosingNet.set(seg.epochId, seg.endSample.netPnl);
      closingSnapshotByDate.set(ymd, seg.endSample);
    }
    dailyNetDeltaByDate.set(ymd, round2(dayDelta));
  }

  // Active live unclaimed fees (added cleanly on latest active day)
  const latestSample = epochSamples.length > 0 ? epochSamples[epochSamples.length - 1] : null;
  const activeUnclaimedFeesUsd = round4(
    botState?.pnl?.total_unclaimed_fees_usd ?? latestSample?.unclaimedFeesUsd ?? 0,
  );

  let latestDataDateInWindow = '';
  for (const ymd of dateWindow) {
    if (closingSnapshotByDate.has(ymd)) {
      latestDataDateInWindow = ymd;
    }
  }
  const unclaimedTargetDate = latestDataDateInWindow || endYmd;

  // Build dailySeries across window
  let runningCumulativeNet = 0;
  const dailySeries: DailyNetReturnPoint[] = dateWindow.map((ymd) => {
    const segClosing = closingSnapshotByDate.get(ymd) ?? null;
    const hasActivityOnDate =
      segClosing !== null ||
      recenterEvents.some((r) => r.date === ymd) ||
      compoundEvents.some((c) => c.ymd === ymd) ||
      hlOrders.some((o) => o.ymd === ymd);

    const dailyNetPnlUsd = dailyNetDeltaByDate.get(ymd) ?? 0;
    runningCumulativeNet = round2(runningCumulativeNet + dailyNetPnlUsd);

    const dayRecenters = recenterEvents.filter((r) => r.date === ymd);
    const dayCompounds = compoundEvents.filter((c) => c.ymd === ymd);
    const dayOrders = hlOrders.filter((o) => o.ymd === ymd);

    const claimedDayFee =
      dayCompounds.reduce((acc, c) => acc + c.feesUsd, 0) +
      dayRecenters.reduce((acc, r) => acc + r.collectedFeesUsd, 0);
    const dayFeeIncome =
      claimedDayFee + (ymd === unclaimedTargetDate ? activeUnclaimedFeesUsd : 0);

    const dayGasUsd = dayRecenters.reduce((acc, r) => acc + r.gasUsd, 0);
    const daySlipUsd = dayRecenters.reduce((acc, r) => acc + r.slippageUsd, 0);

    return {
      date: ymd,
      label: `${ymd.slice(5, 7)}/${ymd.slice(8, 10)}`,
      dailyNetPnlUsd: round2(dailyNetPnlUsd),
      cumulativeNetPnlUsd: runningCumulativeNet,
      activeEpochNetPnlUsd: segClosing ? round2(segClosing.netPnl) : null,
      endingPortfolioUsd: segClosing ? round2(segClosing.totalPortfolio) : null,
      feeIncomeUsd: round2(dayFeeIncome),
      recenterCount: dayRecenters.length,
      rebalanceCount: dayOrders.length,
      recenterGasUsd: round4(dayGasUsd),
      recenterSlippageUsd: round4(daySlipUsd),
      recenterWearUsd: round4(dayGasUsd + daySlipUsd),
      hasData: hasActivityOnDate,
    };
  });

  // Aggregate summary metrics
  const ethRecenters = recenterEvents.filter((r) => r.kind === 'eth_recenter').length;
  const stableRecenters = recenterEvents.filter((r) => r.kind === 'stable_recenter').length;
  const totalRecenters = recenterEvents.length;
  const avgDailyRecenters = round2(totalRecenters / days);

  let avgRecenterIntervalHours: number | null = null;
  if (recenterEvents.length >= 2) {
    const spanHours = (recenterEvents[recenterEvents.length - 1].ts - recenterEvents[0].ts) / 3_600_000;
    avgRecenterIntervalHours = round2(spanHours / (recenterEvents.length - 1));
  }

  const activeDaysCount = Math.max(1, dailySeries.filter((d) => d.hasData).length);
  const effectiveDailyRecenterRate = totalRecenters / activeDaysCount;
  const recenterFrequencyLevel: 'low' | 'optimal' | 'high' =
    effectiveDailyRecenterRate > 2.5
      ? 'high'
      : effectiveDailyRecenterRate >= 0.4
        ? 'optimal'
        : 'low';

  const claimedCompoundFeesUsd = round4(compoundEvents.reduce((acc, c) => acc + c.feesUsd, 0));
  const recenterCollectedFeesUsd = round4(recenterEvents.reduce((acc, r) => acc + r.collectedFeesUsd, 0));
  const totalFeeIncomeUsd = round2(
    claimedCompoundFeesUsd + recenterCollectedFeesUsd + activeUnclaimedFeesUsd,
  );

  const totalRecenterGasUsd = round4(recenterEvents.reduce((acc, r) => acc + r.gasUsd, 0));
  const totalRecenterGasEth = round6(recenterEvents.reduce((acc, r) => acc + r.gasEth, 0));
  const totalRecenterSlippageUsd = round4(recenterEvents.reduce((acc, r) => acc + r.slippageUsd, 0));
  const totalRecenterWearUsd = round4(totalRecenterGasUsd + totalRecenterSlippageUsd);
  const measuredRecenterCount = recenterEvents.filter((r) => !r.isEstimated).length;
  const estimatedRecenterCount = recenterEvents.filter((r) => r.isEstimated).length;

  const estimatedHedgeCostUsd = round4(
    hlOrders.reduce((acc, o, idx) => (matchedOrderIndices.has(idx) ? acc : acc + o.estCostUsd), 0),
  );
  const makerOrderCount = hlOrders.filter((o) => o.isMaker).length;
  const takerOrderCount = hlOrders.length - makerOrderCount;
  const makerSharePct = hlOrders.length > 0 ? round2((makerOrderCount / hlOrders.length) * 100) : null;
  const totalSavedVsTakerUsd = round4(hlOrders.reduce((acc, o) => acc + o.savedVsTakerUsd, 0));

  const periodNetPnlUsd = round2(dailySeries.reduce((acc, d) => acc + d.dailyNetPnlUsd, 0));
  const activeEpochNetPnlUsd =
    botState?.pnl?.net_pnl_usd !== undefined
      ? round2(botState.pnl.net_pnl_usd)
      : latestSample
        ? round2(latestSample.netPnl)
        : null;

  const feeMinusRecenterWearUsd = round2(totalFeeIncomeUsd - totalRecenterWearUsd);
  const feeToWearRatio =
    totalRecenterWearUsd > 0 ? round2(totalFeeIncomeUsd / totalRecenterWearUsd) : null;

  const summary: LogDiagnosticsSummary = {
    days,
    startDate,
    endDate: endYmd,
    totalLogLines: rawLogLines.length,
    totalRecenters,
    ethRecenters,
    stableRecenters,
    manualRestarts: manualRestartDates.length,
    avgDailyRecenters,
    avgRecenterIntervalHours,
    recenterFrequencyLevel,
    totalFeeIncomeUsd,
    claimedCompoundFeesUsd,
    recenterCollectedFeesUsd,
    activeUnclaimedFeesUsd,
    compoundCount: compoundEvents.length,
    totalRecenterGasUsd,
    totalRecenterGasEth,
    totalRecenterSlippageUsd,
    totalRecenterWearUsd,
    measuredRecenterCount,
    estimatedRecenterCount,
    totalHedgeTrades: hlOrders.length,
    estimatedHedgeCostUsd,
    makerOrderCount,
    takerOrderCount,
    makerSharePct,
    totalSavedVsTakerUsd,
    periodNetPnlUsd,
    activeEpochNetPnlUsd,
    feeMinusRecenterWearUsd,
    feeToWearRatio,
  };

  // Build plain-Chinese diagnostic findings
  const insights: string[] = [];
  if (totalRecenters === 0) {
    insights.push(
      `近 ${days} 天无自动重开记录（区间内持续稳定收租，零重开 Gas 与换币滑点损耗）。`,
    );
  } else {
    const intervalHint =
      avgRecenterIntervalHours !== null ? `，平均间隔 ${avgRecenterIntervalHours.toFixed(1)} 小时` : '';
    const freqAssessment =
      recenterFrequencyLevel === 'high'
        ? '重开偏频繁，需留意窄区间边缘反复出圈磨损'
        : '重开节奏处于合理健康范围';
    insights.push(
      `近 ${days} 天共自动重开 ${totalRecenters} 次（日均 ${avgDailyRecenters.toFixed(2)} 次${intervalHint}），${freqAssessment}。`,
    );
    const gasShare = totalRecenterWearUsd > 0 ? (totalRecenterGasUsd / totalRecenterWearUsd) * 100 : 0;
    const slipShare = totalRecenterWearUsd > 0 ? (totalRecenterSlippageUsd / totalRecenterWearUsd) * 100 : 0;
    insights.push(
      `重开累计磨损 $${totalRecenterWearUsd.toFixed(2)}（Gas 占 ${gasShare.toFixed(0)}% / 约 $${totalRecenterGasUsd.toFixed(2)}，换币滑点与池费占 ${slipShare.toFixed(0)}% / 约 $${totalRecenterSlippageUsd.toFixed(2)}${
        estimatedRecenterCount > 0 ? '；旧版本重开已按实际换币成交额估算' : ''
      }）。`,
    );
  }

  if (totalFeeIncomeUsd > 0) {
    const coverText =
      feeToWearRatio !== null
        ? `手续费对重开磨损覆盖率为 ${feeToWearRatio.toFixed(1)}x（净留存 ${feeMinusRecenterWearUsd >= 0 ? '+' : '-'}$${Math.abs(feeMinusRecenterWearUsd).toFixed(2)}）`
        : `手续费全部净留存 +$${totalFeeIncomeUsd.toFixed(2)}`;
    insights.push(
      `近 ${days} 天累计手续费收入 $${totalFeeIncomeUsd.toFixed(2)}（含复投落袋 $${claimedCompoundFeesUsd.toFixed(2)} + 重开领取 $${recenterCollectedFeesUsd.toFixed(2)} + 当前待领 $${activeUnclaimedFeesUsd.toFixed(2)}），${coverText}。`,
    );
  }

  if (hlOrders.length > 0) {
    const makerNote =
      makerOrderCount > 0 && makerSharePct !== null
        ? `；其中 Maker ALO 被动挂单成交 ${makerOrderCount} 笔 (${makerSharePct.toFixed(0)}%)，累计省费 +$${totalSavedVsTakerUsd.toFixed(3)}`
        : '';
    insights.push(
      `近 ${days} 天共执行 ${hlOrders.length} 次合约对冲调仓，估算 HL 手续费与点差约 $${estimatedHedgeCostUsd.toFixed(2)}（已启用震荡防锯齿缓冲${makerNote}）。`,
    );
  }

  return {
    generatedAt: new Date().toISOString(),
    summary,
    dailySeries,
    recenterEvents: [...recenterEvents].reverse().slice(0, 25),
    insights,
  };
}

export function formatDiagnosticsCliReport(report: LogDiagnosticsReport): string {
  const s = report.summary;
  const lines: string[] = [
    '============================================================',
    `WenWenDe 后端日志诊断报告 (${s.startDate} ~ ${s.endDate} · 共 ${s.days} 天)`,
    `扫描日志行数: ${s.totalLogLines} | 生成时间: ${report.generatedAt}`,
    '============================================================',
    `1. 自动重开频率: 共 ${s.totalRecenters} 次 (ETH池 ${s.ethRecenters} / 稳定池 ${s.stableRecenters}) | 日均 ${s.avgDailyRecenters.toFixed(2)} 次/天${
      s.avgRecenterIntervalHours !== null ? ` | 平均间隔 ${s.avgRecenterIntervalHours.toFixed(1)} 小时` : ''
    }`,
    `2. 手续费收入总额: $${s.totalFeeIncomeUsd.toFixed(2)} (自动复投 $${s.claimedCompoundFeesUsd.toFixed(2)} [${s.compoundCount}次] + 重开领取 $${s.recenterCollectedFeesUsd.toFixed(2)} + 当前待领 $${s.activeUnclaimedFeesUsd.toFixed(2)})`,
    `3. 重开磨损拆解: 合计 $${s.totalRecenterWearUsd.toFixed(2)} (Gas $${s.totalRecenterGasUsd.toFixed(2)} [${s.totalRecenterGasEth.toFixed(5)} ETH] + 滑点与池费 $${s.totalRecenterSlippageUsd.toFixed(2)}) [实测 ${s.measuredRecenterCount} / 推算 ${s.estimatedRecenterCount}]`,
    `4. 净收益汇总: 统计期日净收益合计 ${s.periodNetPnlUsd >= 0 ? '+' : '-'}$${Math.abs(s.periodNetPnlUsd).toFixed(2)} | 当前周期实时净盈亏 ${
      s.activeEpochNetPnlUsd !== null
        ? `${s.activeEpochNetPnlUsd >= 0 ? '+' : '-'}$${Math.abs(s.activeEpochNetPnlUsd).toFixed(2)}`
        : '--'
    } | 费损差 ${s.feeMinusRecenterWearUsd >= 0 ? '+' : '-'}$${Math.abs(s.feeMinusRecenterWearUsd).toFixed(2)}`,
    `5. 合约对冲流水: ${s.totalHedgeTrades} 笔 (非重开对冲预估费用 ~$${s.estimatedHedgeCostUsd.toFixed(2)} | Maker ALO ${s.makerOrderCount} 笔 / 省费 +$${s.totalSavedVsTakerUsd.toFixed(3)})`,
    '',
    '--- 每日明细 ---',
    '日期        | 当日净收益 | 累计净收益 | 手续费收入 | 重开 | 调仓 | 重开磨损(Gas+滑点)',
    ...report.dailySeries.map(
      (d) =>
        `${d.date} | ${`${d.dailyNetPnlUsd >= 0 ? '+' : '-'}$${Math.abs(d.dailyNetPnlUsd).toFixed(2)}`.padStart(10)} | ${`${d.cumulativeNetPnlUsd >= 0 ? '+' : '-'}$${Math.abs(d.cumulativeNetPnlUsd).toFixed(2)}`.padStart(10)} | ${`$${d.feeIncomeUsd.toFixed(2)}`.padStart(10)} | ${String(d.recenterCount).padStart(4)} | ${String(d.rebalanceCount).padStart(4)} | $${d.recenterWearUsd.toFixed(2)} ($${d.recenterGasUsd.toFixed(2)}+$${d.recenterSlippageUsd.toFixed(2)})`,
    ),
  ];

  if (report.insights.length > 0) {
    lines.push('', '--- 自动诊断结论 ---', ...report.insights.map((msg) => `* ${msg}`));
  }

  return lines.join('\n');
}
