# -*- coding: utf-8 -*-
"""
纯 Maker 动态波动网格量化引擎 (grid_engine.py)
专为高波动震荡市设计，内置 7 层降损风控：
  1. Pure-Maker ALO 挂单：全网格挂在 BBO 后方，免吃单滑点、只付 0.015% Maker 费（零链上 Gas）
  2. 波动率自适应间距：随 7 日年化波动率与 ATR 动态缩放格距 (0.60%~2.20%)，单格净利润 >= 20x 手续费
  3. EMA 趋势偏置网格：空头趋势减缓买单、增配高空档；多头趋势减缓空单；震荡市中性双向收割
  4. 库存倾斜降仓保护：持仓接近上限时指数级缩减顺势加仓单，同时加速减仓平仓回笼保证金
  5. 硬杠杆封顶 (默认 1.5x, 严格 <= 2.0x)：强平线极远 (>60%)，杜绝高倍爆仓归零
  6. 移动峰值回撤熔断 (默认 6.0%) + 突破趋势止损 + 急跌急涨刹车：单边行情果断认小亏保本金
  7. 资金费率偏置护栏：避开长期倒贴高额负/正费率方向的重仓持单
"""

import json
import math
import time
import urllib.request
import logging
from decimal import Decimal, ROUND_DOWN
from typing import Any, Dict, List, Optional, Tuple

from risk_engine import (
    HL_INFO_URL,
    _calc_ema,
    _compute_vol_stats_from_candles,
    format_hl_px_value,
    normalize_external_candles,
)

logger = logging.getLogger("GridEngine")


def round_hl_sz(sz: float, sz_decimals: int) -> float:
    d = Decimal(str(max(0.0, abs(float(sz or 0.0))))).quantize(
        Decimal(10) ** (-max(0, int(sz_decimals))), rounding=ROUND_DOWN
    )
    return float(d)


def compute_hl_tick(ref_px: float, sz_decimals: int = 4) -> float:
    if ref_px <= 0:
        return 0.01
    decimals = max(0, 6 - int(sz_decimals))
    mag = int(math.floor(math.log10(ref_px)))
    return max(10 ** (-decimals), 10 ** (mag - 4))


def fetch_grid_candles_with_fallback(coin: str = "ETH") -> Tuple[List[Dict[str, Any]], str]:
    """依次尝试 Hyperliquid / Binance Vision / OKX 获取近 7 日 4h K 线"""
    sym = (coin or "ETH").strip().upper()
    for _ in range(2):
        try:
            now_ms = int(time.time() * 1000)
            start_ms = now_ms - 7 * 24 * 3600 * 1000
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
            if isinstance(candles, list) and len(candles) >= 6:
                return candles, ""
        except Exception as e:
            logger.debug(f"Hyperliquid {sym} K 线读取重试: {e}")

    try:
        req = urllib.request.Request(
            f"https://data-api.binance.vision/api/v3/klines?symbol={sym}USDT&interval=4h&limit=42",
            headers={"User-Agent": "WenWenDeGrid/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("binance", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            return candles, "Binance镜像"
    except Exception:
        pass

    try:
        req = urllib.request.Request(
            f"https://www.okx.com/api/v5/market/candles?instId={sym}-USDT-SWAP&bar=4H&limit=42",
            headers={"User-Agent": "WenWenDeGrid/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("okx", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            return candles, "OKX备用"
    except Exception:
        pass

    return [], ""


def analyze_grid_regime(candles: List[Dict[str, Any]]) -> Dict[str, Any]:
    """分析近期波动率、4h ATR 与 EMA(8/24) 趋势状态，输出网格安全参数"""
    amplitude_pct, annual_vol_pct = _compute_vol_stats_from_candles(candles)
    closes: List[float] = []
    ranges_pct: List[float] = []
    for c in candles or []:
        try:
            h = float(c.get("h", 0))
            l = float(c.get("l", 0))
            cl = float(c.get("c", 0))
            if h > 0 and l > 0 and cl > 0:
                closes.append(cl)
                ranges_pct.append((h - l) / cl)
        except (TypeError, ValueError):
            continue

    recent_ranges = ranges_pct[-12:] if len(ranges_pct) >= 12 else ranges_pct
    atr_4h_pct = (sum(recent_ranges) / len(recent_ranges)) if recent_ranges else 0.014

    trend_bias = "NEUTRAL"
    ema_spread = 0.0
    momentum = 0.0
    if len(closes) >= 12:
        ema8 = _calc_ema(closes, 8)[-1]
        ema24 = _calc_ema(closes, 24)[-1]
        cur_close = closes[-1]
        if ema24 > 0 and ema8 > 0:
            ema_spread = (ema8 - ema24) / ema24
            momentum = (cur_close - ema8) / ema8
            if ema_spread <= -0.010 and momentum <= 0.004:
                trend_bias = "BEARISH"
            elif ema_spread >= 0.010 and momentum >= -0.004:
                trend_bias = "BULLISH"

    # 自适应单格间距: 最小 0.60% (净利润 >20x Maker 费), 最大 2.20%
    vol_step = (annual_vol_pct / 100.0) * 0.0095 if annual_vol_pct > 0 else 0.009
    atr_step = atr_4h_pct * 0.55
    step_pct = max(0.0060, min(0.0220, max(vol_step, atr_step)))

    return {
        "trend_bias": trend_bias,
        "step_pct": round(step_pct, 5),
        "atr_4h_pct": round(atr_4h_pct, 5),
        "amplitude_pct": round(amplitude_pct, 2),
        "annual_vol_pct": round(annual_vol_pct, 2),
        "ema_spread_pct": round(ema_spread * 100.0, 2),
        "momentum_pct": round(momentum * 100.0, 2),
    }


def compute_dynamic_grid_params(
    *,
    anchor_px: float,
    regime: Dict[str, Any],
    levels_each_side: int = 4,
    step_override_pct: Optional[float] = None,
    annual_funding_pct: float = 0.0,
) -> Dict[str, Any]:
    """根据市场状态生成不对称格距与安全上下界"""
    base_step = (
        max(0.0055, min(0.03, float(step_override_pct)))
        if (step_override_pct is not None and step_override_pct > 0)
        else float(regime.get("step_pct") or 0.009)
    )
    levels = max(2, min(6, int(levels_each_side)))
    bias = str(regime.get("trend_bias") or "NEUTRAL").upper()

    buy_step = base_step
    sell_step = base_step
    buy_levels = levels
    sell_levels = levels

    if bias == "BEARISH":
        # 熊市下跌趋势：拉宽买单间距防接飞刀，密集布局上方卖单高抛做空
        buy_step = min(0.030, base_step * 1.24)
        sell_step = max(0.0055, base_step * 0.88)
        buy_levels = max(2, levels - 1)
        sell_levels = min(6, levels + 1)
    elif bias == "BULLISH":
        # 多头上涨趋势：买单贴紧回踩吃肉，卖单拉宽防踏空
        buy_step = max(0.0055, base_step * 0.88)
        sell_step = min(0.030, base_step * 1.24)
        buy_levels = min(6, levels + 1)
        sell_levels = max(2, levels - 1)

    # 极端资金费率自动倾角修正
    funding_guard_side: Optional[str] = None
    if annual_funding_pct <= -18.0:
        funding_guard_side = "SHORT"  # 负费率过深时，空单倒贴严重，抑制深空加仓
    elif annual_funding_pct >= 28.0:
        funding_guard_side = "LONG"

    band_lower = anchor_px * (1.0 - sum(buy_step * (1.0 + 0.08 * i) for i in range(buy_levels)))
    band_upper = anchor_px * (1.0 + sum(sell_step * (1.0 + 0.08 * i) for i in range(sell_levels)))

    return {
        "anchor_px": round(anchor_px, 4),
        "base_step_pct": round(base_step, 5),
        "buy_step_pct": round(buy_step, 5),
        "sell_step_pct": round(sell_step, 5),
        "buy_levels": buy_levels,
        "sell_levels": sell_levels,
        "band_lower": round(max(0.01, band_lower), 4),
        "band_upper": round(band_upper, 4),
        "trend_bias": bias,
        "funding_guard_side": funding_guard_side,
    }


def compute_grid_rung_price(
    anchor_px: float,
    rung_idx: int,
    buy_step_pct: float,
    sell_step_pct: float,
) -> float:
    """计算相对于锚点 anchor_px 的第 rung_idx 档网格价格（负数为下方买档，正数为上方卖档）"""
    if anchor_px <= 0:
        return 0.0
    if rung_idx == 0:
        return float(anchor_px)
    if rung_idx < 0:
        m = -rung_idx
        cum_pct = sum(buy_step_pct * (1.0 + 0.08 * min(j, 6)) for j in range(m))
        return float(anchor_px) * max(0.05, 1.0 - cum_pct)
    m = rung_idx
    cum_pct = sum(sell_step_pct * (1.0 + 0.08 * min(j, 6)) for j in range(m))
    return float(anchor_px) * (1.0 + cum_pct)


def advance_active_rung_offset(
    *,
    prev_offset: int,
    anchor_px: float,
    buy_step_pct: float,
    sell_step_pct: float,
    mark_px: float,
    prev_szi: Optional[float] = None,
    current_szi: float = 0.0,
    min_szi_delta: float = 0.002,
    max_offset: int = 8,
) -> int:
    """随成交或价格跨档推进当前中心档位，防止同一价格反复补买并自动在相邻+1档挂出止盈单"""
    if anchor_px <= 0 or mark_px <= 0:
        return prev_offset

    offset = int(prev_offset)
    while offset > -max_offset:
        down_px = compute_grid_rung_price(anchor_px, offset - 1, buy_step_pct, sell_step_pct)
        if mark_px <= down_px * 1.0005:
            offset -= 1
        else:
            break

    while offset < max_offset:
        up_px = compute_grid_rung_price(anchor_px, offset + 1, buy_step_pct, sell_step_pct)
        if mark_px >= up_px * 0.9995:
            offset += 1
        else:
            break

    if offset == prev_offset and prev_szi is not None:
        szi_delta = float(current_szi) - float(prev_szi)
        if szi_delta >= min_szi_delta:
            offset = max(-max_offset, prev_offset - 1)
        elif szi_delta <= -min_szi_delta:
            offset = min(max_offset, prev_offset + 1)

    return offset


def build_desired_grid_orders(
    *,
    account_val_usd: float,
    mark_px: float,
    best_bid: float,
    best_ask: float,
    current_szi: float,
    grid_params: Dict[str, Any],
    sz_decimals: int = 4,
    max_leverage: float = 1.5,
    halt_buy_open: bool = False,
    halt_sell_open: bool = False,
    active_rung_offset: int = 0,
) -> List[Dict[str, Any]]:
    """
    生成严格的 Pure-Maker (ALO) 目标网格挂单列表：
      - 硬杠杆封顶 <= 2.0x
      - 持仓越高，顺向加仓仓位自动衰减；反向止盈优先平仓
      - 价格严格钳制在盘口后方 (buy < best_ask, sell > best_bid)，且绝不在当前已成交档位重复补挂
    """
    if account_val_usd <= 0 or mark_px <= 0 or best_bid <= 0 or best_ask <= best_bid:
        return []

    safe_lev = max(0.5, min(2.0, float(max_leverage or 1.5)))
    max_notional = account_val_usd * safe_lev
    pos_notional = abs(current_szi) * mark_px
    inv_ratio = pos_notional / max(1.0, max_notional)

    anchor_px = float(grid_params["anchor_px"])
    buy_step = float(grid_params["buy_step_pct"])
    sell_step = float(grid_params["sell_step_pct"])
    buy_levels = int(grid_params["buy_levels"])
    sell_levels = int(grid_params["sell_levels"])
    funding_guard_side = grid_params.get("funding_guard_side")

    total_slots = max(4, buy_levels + sell_levels)
    base_notional = max(12.5, (max_notional * 0.85) / (total_slots * 0.65))
    min_order_usd = 11.5

    desired: List[Dict[str, Any]] = []
    used_buy_bbo = False
    used_sell_bbo = False

    def _calc_level_notional(is_buy: bool, level_idx: int) -> Tuple[float, bool]:
        is_reducing = (is_buy and current_szi < -1e-9) or ((not is_buy) and current_szi > 1e-9)
        if is_reducing:
            # 减仓止盈单永不被杠杆上限或费率护栏阻断
            boost = 1.25 if inv_ratio >= 0.45 else 1.0
            return base_notional * boost, True

        if (is_buy and halt_buy_open) or ((not is_buy) and halt_sell_open):
            return 0.0, False
        if (is_buy and funding_guard_side == "LONG") or ((not is_buy) and funding_guard_side == "SHORT"):
            if level_idx >= 1:
                return 0.0, False
            return base_notional * 0.45, False
        if inv_ratio >= 0.88:
            return 0.0, False

        taper = max(0.35, 1.0 - 0.65 * (inv_ratio ** 1.35))
        return base_notional * taper, False

    # 生成买单档位 (围绕 active_rung_offset 由近到远向下排布)
    for i in range(buy_levels):
        rung_k = int(active_rung_offset) - (i + 1)
        raw_px = compute_grid_rung_price(anchor_px, rung_k, buy_step, sell_step)
        px = format_hl_px_value(raw_px, sz_decimals)
        if px <= 0:
            continue

        if px >= best_ask:
            if not used_buy_bbo and (px - best_bid) / best_bid <= buy_step * 0.65:
                px = format_hl_px_value(best_bid, sz_decimals)
                if px >= best_ask:
                    px = format_hl_px_value(best_bid - compute_hl_tick(best_bid, sz_decimals), sz_decimals)
                used_buy_bbo = True
            else:
                continue

        if px <= 0 or px >= best_ask:
            continue

        order_usd, is_reducing = _calc_level_notional(True, i)
        if order_usd < min_order_usd:
            continue
        sz = round_hl_sz(order_usd / px, sz_decimals)
        reduce_only = bool(is_reducing and (halt_buy_open or inv_ratio >= 0.72))
        if reduce_only:
            sz = min(sz, round_hl_sz(abs(current_szi), sz_decimals))
        if sz <= 0 or sz * px < 10.5:
            continue
        desired.append(
            {
                "side": "B",
                "is_buy": True,
                "px": px,
                "sz": sz,
                "notional_usd": round(sz * px, 2),
                "reduce_only": reduce_only,
                "level_idx": i + 1,
                "rung_idx": rung_k,
            }
        )

    # 生成卖单档位 (围绕 active_rung_offset 由近到远向上排布)
    for i in range(sell_levels):
        rung_k = int(active_rung_offset) + (i + 1)
        raw_px = compute_grid_rung_price(anchor_px, rung_k, buy_step, sell_step)
        px = format_hl_px_value(raw_px, sz_decimals)
        if px <= 0:
            continue

        if px <= best_bid:
            if not used_sell_bbo and (best_ask - px) / best_ask <= sell_step * 0.65:
                px = format_hl_px_value(best_ask, sz_decimals)
                if px <= best_bid:
                    px = format_hl_px_value(best_ask + compute_hl_tick(best_ask, sz_decimals), sz_decimals)
                used_sell_bbo = True
            else:
                continue

        if px <= best_bid:
            continue

        order_usd, is_reducing = _calc_level_notional(False, i)
        if order_usd < min_order_usd:
            continue
        sz = round_hl_sz(order_usd / px, sz_decimals)
        reduce_only = bool(is_reducing and (halt_sell_open or inv_ratio >= 0.72))
        if reduce_only:
            sz = min(sz, round_hl_sz(abs(current_szi), sz_decimals))
        if sz <= 0 or sz * px < 10.5:
            continue
        desired.append(
            {
                "side": "A",
                "is_buy": False,
                "px": px,
                "sz": sz,
                "notional_usd": round(sz * px, 2),
                "reduce_only": reduce_only,
                "level_idx": i + 1,
                "rung_idx": rung_k,
            }
        )

    return desired


def reconcile_grid_orders(
    *,
    existing_orders: List[Dict[str, Any]],
    desired_orders: List[Dict[str, Any]],
    px_tol_ratio: float = 0.0012,
    sz_tol_ratio: float = 0.12,
) -> Dict[str, List[Dict[str, Any]]]:
    """对比 Hyperliquid 现有挂单与目标网格，仅撤掉偏离旧单、补齐缺失新单，避免无意义撤挂"""
    remaining_desired = list(desired_orders)
    to_cancel: List[Dict[str, Any]] = []
    matched: List[Dict[str, Any]] = []

    for ex in existing_orders or []:
        ex_side = str(ex.get("side") or "").upper()
        try:
            ex_px = float(ex.get("limitPx") or ex.get("px") or 0.0)
            ex_sz = float(ex.get("sz") or 0.0)
            ex_oid = int(ex.get("oid"))
        except (TypeError, ValueError):
            continue
        if ex_px <= 0 or ex_sz <= 0:
            continue

        best_idx = -1
        best_diff = float("inf")
        for idx, d in enumerate(remaining_desired):
            if d["side"] != ex_side:
                continue
            px_diff = abs(ex_px - d["px"]) / max(1e-9, d["px"])
            sz_diff = abs(ex_sz - d["sz"]) / max(1e-9, d["sz"])
            if px_diff <= px_tol_ratio and sz_diff <= sz_tol_ratio and px_diff < best_diff:
                best_diff = px_diff
                best_idx = idx

        if best_idx >= 0:
            matched.append({"oid": ex_oid, "side": ex_side, "px": ex_px, "sz": ex_sz})
            remaining_desired.pop(best_idx)
        else:
            to_cancel.append({"oid": ex_oid, "side": ex_side, "px": ex_px, "sz": ex_sz})

    return {
        "matched": matched,
        "to_cancel": to_cancel,
        "to_place": remaining_desired,
    }


def evaluate_grid_risk(
    *,
    now_ts: float,
    mark_px: float,
    account_val_usd: float,
    peak_equity_usd: float,
    margin_ratio: float,
    notional_leverage: float,
    liq_distance_pct: Optional[float],
    current_szi: float,
    anchor_px: float,
    band_lower: float,
    band_upper: float,
    base_step_pct: float,
    price_move_30m_pct: float,
    price_move_2h_pct: float,
    out_of_band_since: Optional[float],
    last_recenter_ts: float,
    max_drawdown_pct: float = 6.0,
    max_leverage: float = 1.5,
    breakout_confirm_sec: int = 180,
) -> Dict[str, Any]:
    """
    网格 7 层防大亏风控状态机：
      - DRAWDOWN_STOP: 净值从峰值回撤 >= max_drawdown_pct (默认 6%) -> 全平止损并熔断
      - EMERGENCY_FLATTEN: 保证金危急 >= 78% / 真实杠杆越界 / 强平距离 <= 25% -> 急降仓
      - BREAKOUT_DERISK: 有效跌破/涨破网格外沿 + 持续确认 -> 平掉逆向仓位防死扛爆仓，冷却后重锚
      - SHOCK_BRAKE: 30分钟急涨急跌 >= 5.5% 或 2小时 >= 9.5% -> 暂停顺逆加仓接飞刀
      - RECENTER_GRID: 轻仓且价格偏离中心 >= 2.2 个格距 -> 平滑跟随趋势重锚网格中心
    """
    next_peak = max(float(peak_equity_usd or 0.0), float(account_val_usd or 0.0))
    drawdown_pct = ((next_peak - account_val_usd) / next_peak * 100.0) if next_peak > 0 else 0.0

    # 1. 峰值回撤硬止损线（直接锁定最大可承受亏损）
    if next_peak > 50.0 and drawdown_pct >= max(2.0, float(max_drawdown_pct)):
        return {
            "action": "DRAWDOWN_STOP",
            "reason": f"触发峰值回撤硬止损 (-{drawdown_pct:.2f}% >= -{max_drawdown_pct:.1f}%，从峰值 ${next_peak:.2f} 回撤至 ${account_val_usd:.2f})",
            "next_peak_equity_usd": next_peak,
            "drawdown_pct": round(drawdown_pct, 2),
            "out_of_band_since": None,
            "halt_buy_open": True,
            "halt_sell_open": True,
            "shock_hold": True,
        }

    # 2. 保证金 / 杠杆安全阀
    if (
        margin_ratio >= 0.78
        or notional_leverage >= max(2.2, max_leverage * 1.45)
        or (liq_distance_pct is not None and liq_distance_pct <= 0.25)
    ):
        return {
            "action": "EMERGENCY_FLATTEN",
            "reason": f"保证金/强平高危 (占保={margin_ratio*100:.1f}%, 杠杆={notional_leverage:.2f}x)",
            "next_peak_equity_usd": next_peak,
            "drawdown_pct": round(drawdown_pct, 2),
            "out_of_band_since": out_of_band_since,
            "halt_buy_open": True,
            "halt_sell_open": True,
            "shock_hold": True,
        }

    # 3. 急涨急跌防接飞刀刹车
    shock_hold = price_move_30m_pct >= 0.055 or price_move_2h_pct >= 0.095
    halt_buy_open = shock_hold or margin_ratio >= 0.65 or notional_leverage >= max_leverage
    halt_sell_open = shock_hold or margin_ratio >= 0.65 or notional_leverage >= max_leverage

    # 4. 破网趋势保护与无痛重锚
    buffer = max(0.004, base_step_pct * 0.5)
    outside_low = mark_px < band_lower * (1.0 - buffer)
    outside_high = mark_px > band_upper * (1.0 + buffer)
    is_outside = outside_low or outside_high
    next_oob_since = (out_of_band_since or now_ts) if is_outside else None

    if is_outside and next_oob_since is not None and (now_ts - next_oob_since) >= breakout_confirm_sec:
        holding_adverse_long = outside_low and current_szi > 0
        holding_adverse_short = outside_high and current_szi < 0
        if holding_adverse_long or holding_adverse_short:
            side_desc = "向下破网持有多单" if holding_adverse_long else "向上破网持有空单"
            return {
                "action": "BREAKOUT_DERISK",
                "reason": f"{side_desc}且持续出网 {int(now_ts - next_oob_since)}s，减半/平仓止损并冷却重锚",
                "next_peak_equity_usd": next_peak,
                "drawdown_pct": round(drawdown_pct, 2),
                "out_of_band_since": None,
                "halt_buy_open": True,
                "halt_sell_open": True,
                "shock_hold": shock_hold,
            }
        if not shock_hold:
            return {
                "action": "RECENTER_GRID",
                "reason": f"价格顺向脱离网格区间（无逆向套牢仓位），平滑重锚至 ${mark_px:.2f}",
                "next_peak_equity_usd": next_peak,
                "drawdown_pct": round(drawdown_pct, 2),
                "out_of_band_since": None,
                "halt_buy_open": False,
                "halt_sell_open": False,
                "shock_hold": False,
            }

    # 5. 轻仓跟随漂移重锚
    max_notional = max(1.0, account_val_usd * max_leverage)
    inv_ratio = (abs(current_szi) * mark_px) / max_notional
    drift_pct = abs(mark_px - anchor_px) / max(1e-9, anchor_px) if anchor_px > 0 else 0.0
    if (
        not shock_hold
        and inv_ratio <= 0.22
        and drift_pct >= max(0.018, base_step_pct * 2.2)
        and (now_ts - last_recenter_ts) >= 900.0
    ):
        return {
            "action": "RECENTER_GRID",
            "reason": f"轻仓状态且市价偏离锚点 {drift_pct*100:.2f}%，重锚网格中心追随震荡重心",
            "next_peak_equity_usd": next_peak,
            "drawdown_pct": round(drawdown_pct, 2),
            "out_of_band_since": None,
            "halt_buy_open": halt_buy_open,
            "halt_sell_open": halt_sell_open,
            "shock_hold": False,
        }

    return {
        "action": "RUN",
        "reason": "急涨急跌防飞刀刹车中（仅允许止盈平仓）" if shock_hold else "网格正常运行",
        "next_peak_equity_usd": next_peak,
        "drawdown_pct": round(drawdown_pct, 2),
        "out_of_band_since": next_oob_since,
        "halt_buy_open": halt_buy_open,
        "halt_sell_open": halt_sell_open,
        "shock_hold": shock_hold,
    }


def compute_grid_capital_split(
    *,
    total_capital_usd: float,
    reserve_cfg: str = "auto",
) -> Dict[str, float]:
    """三层资金分层：自动将约 32% 本金留作 Arbitrum 链上冷备安全垫 (USDC)，约 68% 投入 Hyperliquid 网格"""
    safe_total = max(0.0, float(total_capital_usd or 0.0))
    raw = (reserve_cfg or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            manual = max(0.0, float(raw))
            reserve_usd = round(min(manual, max(0.0, safe_total - 25.0)) if safe_total > 25.0 else 0.0, 2)
            return {
                "arb_reserve_usd": reserve_usd,
                "target_hl_usd": round(max(0.0, safe_total - reserve_usd), 2),
            }
        except ValueError:
            pass

    if safe_total < 80.0:
        reserve_usd = round(min(10.0, safe_total * 0.20), 2)
    else:
        reserve_usd = round(max(15.0, min(600.0, safe_total * 0.32)), 2)

    return {
        "arb_reserve_usd": reserve_usd,
        "target_hl_usd": round(max(0.0, safe_total - reserve_usd), 2),
    }

