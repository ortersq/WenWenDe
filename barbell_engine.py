# -*- coding: utf-8 -*-
"""
高收益杠铃策略引擎 (barbell_engine.py)
核心架构：80% 现金牛 (LP_POOL_PAIR 对冲 LP 稳健收租) + 20% 逐仓高倍趋势突破进攻腿 (单腿亏损封顶于预算内，不危及现金牛主仓)

纯函数状态机与信号层：
  1. compute_barbell_capital_split: 计算现金牛主仓与杠铃进攻腿资金配比及合并 HL 保证金需求
  2. compute_barbell_indicators: 基于 4h K 线计算唐奇安通道 (Donchian 20)、EMA(8/24) 趋势与 ATR(14) 波动幅度
  3. evaluate_barbell_signal: 严格止损 + 吊灯移动止盈 (Chandelier Exit) + 冷却保护 + 预算封顶仓位 sizing
"""

import json
import logging
import time
import urllib.request
from decimal import Decimal, ROUND_DOWN
from typing import Any, Dict, List, Optional, Tuple

from risk_engine import HL_INFO_URL, _calc_ema, normalize_external_candles

logger = logging.getLogger("BarbellEngine")

SUPPORTED_BARBELL_COINS = ("SOL", "BTC", "ETH", "PAXG", "HYPE")


def normalize_barbell_coin(raw_coin: Optional[str]) -> str:
    clean = (raw_coin or "SOL").strip().upper()
    if clean in SUPPORTED_BARBELL_COINS:
        return clean
    if clean in ("XAU", "GOLD"):
        return "PAXG"
    if clean == "WBTC":
        return "BTC"
    if clean == "WETH":
        return "ETH"
    return "SOL"


def round_barbell_sz(sz: float, sz_decimals: int) -> float:
    d = Decimal(str(max(0.0, abs(float(sz or 0.0))))).quantize(
        Decimal(10) ** (-max(0, int(sz_decimals))), rounding=ROUND_DOWN
    )
    return float(d)


def compute_barbell_capital_split(
    *,
    total_capital_usd: float,
    barbell_enabled: bool,
    barbell_alloc_pct: float = 20.0,
    cash_cow_stable_pct: float = 0.0,
    cash_cow_hedged_pct: float = 78.0,
    cash_cow_hl_pct: float = 22.0,
) -> Dict[str, float]:
    """将总资金拆分为「现金牛 LP 资金池」与「杠铃高倍趋势突破独立预算」"""
    safe_total = max(0.0, float(total_capital_usd or 0.0))
    if not barbell_enabled or barbell_alloc_pct <= 0.0:
        return {
            "barbell_enabled": 0.0,
            "barbell_alloc_pct": 0.0,
            "cash_cow_pct": 100.0,
            "cash_cow_usd": round(safe_total, 2),
            "barbell_budget_usd": 0.0,
            "effective_stable_pct": round(cash_cow_stable_pct, 2),
            "effective_hedged_lp_pct": round(cash_cow_hedged_pct, 2),
            "effective_cash_cow_hl_pct": round(cash_cow_hl_pct, 2),
            "effective_total_hl_pct": round(cash_cow_hl_pct, 2),
        }

    clamped_barbell_pct = round(max(5.0, min(35.0, float(barbell_alloc_pct))), 1)
    cash_cow_pct = round(100.0 - clamped_barbell_pct, 1)
    cash_cow_ratio = cash_cow_pct / 100.0

    # 归一化现金牛内部比例
    inner_sum = max(1e-9, float(cash_cow_stable_pct) + float(cash_cow_hedged_pct) + float(cash_cow_hl_pct))
    norm_st = float(cash_cow_stable_pct) / inner_sum * 100.0
    norm_lp = float(cash_cow_hedged_pct) / inner_sum * 100.0
    norm_hl = float(cash_cow_hl_pct) / inner_sum * 100.0

    eff_st = round(norm_st * cash_cow_ratio, 2)
    eff_lp = round(norm_lp * cash_cow_ratio, 2)
    eff_cow_hl = round(norm_hl * cash_cow_ratio, 2)
    eff_total_hl = round(eff_cow_hl + clamped_barbell_pct, 2)

    barbell_budget_usd = round(safe_total * (clamped_barbell_pct / 100.0), 2)
    cash_cow_usd = round(max(0.0, safe_total - barbell_budget_usd), 2)

    return {
        "barbell_enabled": 1.0,
        "barbell_alloc_pct": clamped_barbell_pct,
        "cash_cow_pct": cash_cow_pct,
        "cash_cow_usd": cash_cow_usd,
        "barbell_budget_usd": barbell_budget_usd,
        "effective_stable_pct": eff_st,
        "effective_hedged_lp_pct": eff_lp,
        "effective_cash_cow_hl_pct": eff_cow_hl,
        "effective_total_hl_pct": eff_total_hl,
    }


def fetch_barbell_candles_with_fallback(coin: str = "SOL") -> Tuple[List[Dict[str, Any]], str]:
    """获取杠铃进攻腿标的近 7 日 4h K 线（Hyperliquid 主源 -> Binance Vision -> OKX 备用）"""
    sym = normalize_barbell_coin(coin)
    for _ in range(2):
        try:
            now_ms = int(time.time() * 1000)
            start_ms = now_ms - 10 * 24 * 3600 * 1000
            payload = json.dumps(
                {
                    "type": "candleSnapshot",
                    "req": {"coin": sym, "interval": "4h", "startTime": start_ms, "endTime": now_ms},
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                HL_INFO_URL,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                candles = json.loads(resp.read().decode("utf-8"))
            if isinstance(candles, list) and len(candles) >= 12:
                return candles, ""
        except Exception as e:
            logger.debug(f"Hyperliquid {sym} 杠铃 K 线重试: {e}")

    try:
        req = urllib.request.Request(
            f"https://data-api.binance.vision/api/v3/klines?symbol={sym}USDT&interval=4h&limit=60",
            headers={"User-Agent": "WenWenDeBarbell/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("binance", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 12:
            return candles, "Binance镜像"
    except Exception:
        pass

    try:
        req = urllib.request.Request(
            f"https://www.okx.com/api/v5/market/candles?instId={sym}-USDT-SWAP&bar=4H&limit=60",
            headers={"User-Agent": "WenWenDeBarbell/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("okx", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 12:
            return candles, "OKX备用"
    except Exception:
        pass

    return [], ""


def compute_barbell_indicators(
    candles: List[Dict[str, Any]],
    *,
    lookback: int = 20,
    atr_period: int = 14,
) -> Dict[str, Any]:
    """计算唐奇安突破通道、EMA(8/24) 趋势与 ATR(14) 波动指标"""
    parsed: List[Tuple[float, float, float]] = []
    for c in candles or []:
        try:
            h = float(c.get("h", 0))
            l = float(c.get("l", 0))
            cl = float(c.get("c", 0))
            if h > 0 and l > 0 and cl > 0 and h >= l:
                parsed.append((h, l, cl))
        except (TypeError, ValueError):
            continue

    if len(parsed) < 6:
        return {
            "ready": False,
            "last_close": 0.0,
            "donchian_high": 0.0,
            "donchian_low": 0.0,
            "atr": 0.0,
            "atr_pct": 0.0,
            "ema8": 0.0,
            "ema24": 0.0,
            "trend_bias": "NEUTRAL",
        }

    closes = [x[2] for x in parsed]
    last_close = closes[-1]
    lb = max(6, min(len(parsed) - 1, int(lookback)))
    # 使用前 lb 根已闭合通道做真实突破判定，避免自包含导致永不突破
    channel_window = parsed[-(lb + 1):-1]
    donchian_high = max(x[0] for x in channel_window)
    donchian_low = min(x[1] for x in channel_window)

    trs: List[float] = []
    for i in range(1, len(parsed)):
        h, l, _ = parsed[i]
        prev_c = parsed[i - 1][2]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
    atr_n = max(4, min(len(trs), int(atr_period)))
    atr = sum(trs[-atr_n:]) / atr_n if trs else (last_close * 0.015)
    atr_pct = (atr / last_close * 100.0) if last_close > 0 else 0.0

    ema8 = _calc_ema(closes, 8)[-1]
    ema24 = _calc_ema(closes, 24)[-1]
    spread = ((ema8 - ema24) / ema24) if ema24 > 0 else 0.0
    trend_bias = "BULLISH" if spread >= 0.004 else ("BEARISH" if spread <= -0.004 else "NEUTRAL")

    return {
        "ready": True,
        "last_close": round(last_close, 6),
        "donchian_high": round(donchian_high, 6),
        "donchian_low": round(donchian_low, 6),
        "atr": round(atr, 6),
        "atr_pct": round(atr_pct, 2),
        "ema8": round(ema8, 6),
        "ema24": round(ema24, 6),
        "trend_bias": trend_bias,
    }


def evaluate_barbell_signal(
    *,
    enabled: bool,
    now_ts: float,
    mark_px: float,
    indicators: Dict[str, Any],
    budget_usd: float,
    leverage: float = 5.0,
    current_szi: float = 0.0,
    entry_px: float = 0.0,
    unrealized_pnl_usd: float = 0.0,
    peak_px: float = 0.0,
    trough_px: float = 0.0,
    stop_px: float = 0.0,
    cooldown_until_ts: float = 0.0,
    stop_atr_mult: float = 1.8,
    trail_atr_mult: float = 2.2,
    max_budget_loss_pct: float = 35.0,
    sz_decimals: int = 2,
    min_order_usd: float = 12.0,
) -> Dict[str, Any]:
    """
    高收益杠铃突破腿决策状态机：
      - 空仓且冷却结束：唐奇安上轨 + 多头均线共振 -> 顺势追多；唐奇安下轨 + 空头均线共振 -> 顺势追空
      - 持仓期间：单笔亏损达预算 35% 或触及 ATR 硬止损/吊灯移动止盈 -> 立即全平并进入冷却
    """
    safe_budget = max(0.0, float(budget_usd or 0.0))
    safe_lev = max(2.0, min(8.0, float(leverage or 5.0)))
    cur_sz = float(current_szi or 0.0)
    has_pos = abs(cur_sz) * max(0.0, mark_px) >= 10.5

    if not enabled or safe_budget < 12.0:
        if has_pos:
            return {
                "action": "CLOSE_DISABLED",
                "target_szi": 0.0,
                "stop_px": 0.0,
                "peak_px": 0.0,
                "trough_px": 0.0,
                "cooldown_until_ts": cooldown_until_ts,
                "status": "CLOSING",
                "reason": "杠铃进攻腿已关闭或预算低于 $12，安全平仓收回保证金",
            }
        return {
            "action": "DISABLED",
            "target_szi": 0.0,
            "stop_px": 0.0,
            "peak_px": 0.0,
            "trough_px": 0.0,
            "cooldown_until_ts": cooldown_until_ts,
            "status": "DISABLED",
            "reason": "当前仅运行 100% 现金牛 LP 对冲",
        }

    if mark_px <= 0 or not indicators.get("ready"):
        return {
            "action": "HOLD" if has_pos else "WAIT_DATA",
            "target_szi": cur_sz if has_pos else 0.0,
            "stop_px": stop_px,
            "peak_px": peak_px,
            "trough_px": trough_px,
            "cooldown_until_ts": cooldown_until_ts,
            "status": "ACTIVE_LONG" if cur_sz > 0 else ("ACTIVE_SHORT" if cur_sz < 0 else "WAIT_DATA"),
            "reason": "等待 K 线突破通道指标就绪",
        }

    atr = max(mark_px * 0.005, float(indicators.get("atr") or 0.0))
    d_high = float(indicators["donchian_high"])
    d_low = float(indicators["donchian_low"])
    bias = str(indicators.get("trend_bias") or "NEUTRAL").upper()
    stop_mult = max(1.0, min(4.0, float(stop_atr_mult or 1.8)))
    trail_mult = max(1.2, min(5.0, float(trail_atr_mult or 2.2)))

    # 1) 已有持仓：严格执行亏损封顶 + ATR 吊灯移动止损
    if has_pos:
        is_long = cur_sz > 0
        eff_entry = entry_px if entry_px > 0 else mark_px
        max_loss_usd = -(safe_budget * (max(15.0, min(60.0, float(max_budget_loss_pct))) / 100.0))

        if is_long:
            next_peak = max(float(peak_px or 0.0), eff_entry, mark_px)
            init_stop = eff_entry - atr * stop_mult
            trail_stop = next_peak - atr * trail_mult
            next_stop = max(float(stop_px or 0.0), init_stop, trail_stop)

            if float(unrealized_pnl_usd) <= max_loss_usd:
                return {
                    "action": "CLOSE_BUDGET_CAP",
                    "target_szi": 0.0,
                    "stop_px": 0.0,
                    "peak_px": 0.0,
                    "trough_px": 0.0,
                    "cooldown_until_ts": now_ts + 3600.0,
                    "status": "COOLDOWN",
                    "reason": f"触及杠铃单腿最大回撤保护 (${unrealized_pnl_usd:.2f} <= ${max_loss_usd:.2f})，锁死亏损保住现金牛",
                }
            if mark_px <= next_stop:
                hit_profit = next_stop > eff_entry
                return {
                    "action": "CLOSE_TRAIL" if hit_profit else "CLOSE_STOP",
                    "target_szi": 0.0,
                    "stop_px": 0.0,
                    "peak_px": 0.0,
                    "trough_px": 0.0,
                    "cooldown_until_ts": now_ts + (1800.0 if hit_profit else 3600.0),
                    "status": "COOLDOWN",
                    "reason": (
                        f"触发多头移动止盈 (${mark_px:.3f} <= ${next_stop:.3f}，已锁定趋势利润)"
                        if hit_profit
                        else f"触发多头 ATR 硬止损 (${mark_px:.3f} <= ${next_stop:.3f})"
                    ),
                }
            return {
                "action": "HOLD",
                "target_szi": cur_sz,
                "stop_px": round(next_stop, 4),
                "peak_px": round(next_peak, 4),
                "trough_px": 0.0,
                "cooldown_until_ts": cooldown_until_ts,
                "status": "ACTIVE_LONG",
                "reason": f"多头趋势持仓中 · 移动止损线 ${next_stop:.3f} (峰值 ${next_peak:.3f})",
            }

        # 空头持仓
        next_trough = min(trough_px, eff_entry, mark_px) if trough_px > 0 else min(eff_entry, mark_px)
        init_stop = eff_entry + atr * stop_mult
        trail_stop = next_trough + atr * trail_mult
        candidates = [s for s in (float(stop_px or 0.0), init_stop, trail_stop) if s > 0]
        next_stop = min(candidates) if candidates else init_stop

        if float(unrealized_pnl_usd) <= max_loss_usd:
            return {
                "action": "CLOSE_BUDGET_CAP",
                "target_szi": 0.0,
                "stop_px": 0.0,
                "peak_px": 0.0,
                "trough_px": 0.0,
                "cooldown_until_ts": now_ts + 3600.0,
                "status": "COOLDOWN",
                "reason": f"触及杠铃单腿最大回撤保护 (${unrealized_pnl_usd:.2f} <= ${max_loss_usd:.2f})，锁死亏损保住现金牛",
            }
        if mark_px >= next_stop:
            hit_profit = next_stop < eff_entry
            return {
                "action": "CLOSE_TRAIL" if hit_profit else "CLOSE_STOP",
                "target_szi": 0.0,
                "stop_px": 0.0,
                "peak_px": 0.0,
                "trough_px": 0.0,
                "cooldown_until_ts": now_ts + (1800.0 if hit_profit else 3600.0),
                "status": "COOLDOWN",
                "reason": (
                    f"触发空头移动止盈 (${mark_px:.3f} >= ${next_stop:.3f}，已锁定暴跌利润)"
                    if hit_profit
                    else f"触发空头 ATR 硬止损 (${mark_px:.3f} >= ${next_stop:.3f})"
                ),
            }
        return {
            "action": "HOLD",
            "target_szi": cur_sz,
            "stop_px": round(next_stop, 4),
            "peak_px": 0.0,
            "trough_px": round(next_trough, 4),
            "cooldown_until_ts": cooldown_until_ts,
            "status": "ACTIVE_SHORT",
            "reason": f"空头趋势持仓中 · 移动止损线 ${next_stop:.3f} (谷值 ${next_trough:.3f})",
        }

    # 2) 空仓状态：检查冷却期
    if cooldown_until_ts > now_ts:
        rem_min = max(1, int((cooldown_until_ts - now_ts) // 60))
        return {
            "action": "COOLDOWN",
            "target_szi": 0.0,
            "stop_px": 0.0,
            "peak_px": 0.0,
            "trough_px": 0.0,
            "cooldown_until_ts": cooldown_until_ts,
            "status": "COOLDOWN",
            "reason": f"止损/止盈冷却保护中（剩余约 {rem_min} 分钟）",
        }

    # 3) 计算可用保证金名义规模（严格保留 15% 内部缓冲防强平）
    target_notional = safe_budget * 0.85 * safe_lev
    target_sz = round_barbell_sz(target_notional / mark_px, sz_decimals)
    if target_sz * mark_px < min_order_usd:
        return {
            "action": "WAIT_BUDGET",
            "target_szi": 0.0,
            "stop_px": 0.0,
            "peak_px": 0.0,
            "trough_px": 0.0,
            "cooldown_until_ts": cooldown_until_ts,
            "status": "WAIT_BREAKOUT",
            "reason": f"杠铃进攻腿可用名义仓位 ${target_sz * mark_px:.2f} 低于最小门槛 ${min_order_usd:.0f}",
        }

    # 4) 唐奇安通道 + EMA 共振突破判定
    if mark_px > d_high and bias == "BULLISH":
        init_stop = round(mark_px - atr * stop_mult, 4)
        return {
            "action": "OPEN_LONG",
            "target_szi": target_sz,
            "stop_px": init_stop,
            "peak_px": round(mark_px, 4),
            "trough_px": 0.0,
            "cooldown_until_ts": 0.0,
            "status": "ACTIVE_LONG",
            "reason": f"向上突破 20 周期唐奇安高点 (${mark_px:.3f} > ${d_high:.3f}) 且 EMA8>EMA24，开 {safe_lev:g}x 逐仓追多",
        }

    if mark_px < d_low and bias == "BEARISH":
        init_stop = round(mark_px + atr * stop_mult, 4)
        return {
            "action": "OPEN_SHORT",
            "target_szi": -target_sz,
            "stop_px": init_stop,
            "peak_px": 0.0,
            "trough_px": round(mark_px, 4),
            "cooldown_until_ts": 0.0,
            "status": "ACTIVE_SHORT",
            "reason": f"向下跌破 20 周期唐奇安低点 (${mark_px:.3f} < ${d_low:.3f}) 且 EMA8<EMA24，开 {safe_lev:g}x 逐仓追空",
        }

    return {
        "action": "WAIT_BREAKOUT",
        "target_szi": 0.0,
        "stop_px": 0.0,
        "peak_px": 0.0,
        "trough_px": 0.0,
        "cooldown_until_ts": 0.0,
        "status": "WAIT_BREAKOUT",
        "reason": f"空仓等待趋势突破信号 (区间 [${d_low:.3f}, ${d_high:.3f}], 趋势={bias}, ATR={indicators['atr_pct']:.2f}%)",
    }
