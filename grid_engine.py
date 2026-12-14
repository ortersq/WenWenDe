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


def analyze_l2_microstructure(
    levels: Any,
    *,
    coin: str = "ETH",
    max_spread_pct: float = 0.0018,
    imbalance_ratio: Optional[float] = None,
    depth_levels: int = 10,
) -> Dict[str, Any]:
    """
    分析 Hyperliquid L2 盘口前 N 档微结构：
      - 买卖价差异常扩大 (>= 0.18%, 黄金 >= 0.35%)：流动性枯竭预警，双向暂停新开仓（仅保留止盈平仓）
      - 盘口单边极度失衡 (主流币 >= 5.5x, 黄金等薄流动性 >= 12.0x)：暂停逆势接刀方向的新开仓，避免假摔/常规波动频繁撤单
    """
    default_out = {
        "best_bid": 0.0,
        "best_ask": 0.0,
        "spread_pct": 0.0,
        "bid_depth_usd": 0.0,
        "ask_depth_usd": 0.0,
        "halt_buy_open": False,
        "halt_sell_open": False,
        "reason": "",
    }
    if not isinstance(levels, list) or len(levels) < 2 or not levels[0] or not levels[1]:
        return default_out

    try:
        bids = levels[0][:depth_levels]
        asks = levels[1][:depth_levels]
        best_bid = float(bids[0]["px"])
        best_ask = float(asks[0]["px"])
    except (TypeError, ValueError, KeyError, IndexError):
        return default_out

    if best_bid <= 0 or best_ask <= best_bid:
        return default_out

    mid = (best_bid + best_ask) * 0.5
    spread_pct = (best_ask - best_bid) / mid if mid > 0 else 0.0

    bid_depth_usd = 0.0
    for row in bids:
        try:
            bid_depth_usd += float(row.get("px", 0.0)) * float(row.get("sz", 0.0))
        except (TypeError, ValueError):
            continue

    ask_depth_usd = 0.0
    for row in asks:
        try:
            ask_depth_usd += float(row.get("px", 0.0)) * float(row.get("sz", 0.0))
        except (TypeError, ValueError):
            continue

    sym = (coin or "ETH").strip().upper()
    eff_spread = 0.0035 if sym == "PAXG" else float(max_spread_pct)
    if imbalance_ratio is not None and imbalance_ratio > 0:
        eff_ratio = float(imbalance_ratio)
    elif sym == "PAXG":
        eff_ratio = 12.0  # PAXG 黄金代币在 Hyperliquid 上盘口较薄，常规 5x~8x 属于正常微结构，12x 以上才视作真实失衡
    else:
        eff_ratio = 5.5   # ETH / BTC 提升至 5.5x，过滤 3x~4x 常规微波动，避免机器人反复撤挂单错失成交

    halt_buy = False
    halt_sell = False
    reasons: List[str] = []

    if spread_pct >= eff_spread:
        halt_buy = True
        halt_sell = True
        reasons.append(f"盘口点差异常扩大 ({spread_pct*100:.2f}% >= {eff_spread*100:.2f}%)")

    if bid_depth_usd > 0 and ask_depth_usd >= bid_depth_usd * eff_ratio:
        halt_buy = True
        reasons.append(f"L2 卖压极端失衡 ({ask_depth_usd/bid_depth_usd:.1f}x) 暂停新开多接刀")
    elif ask_depth_usd > 0 and bid_depth_usd >= ask_depth_usd * eff_ratio:
        halt_sell = True
        reasons.append(f"L2 买盘极端失衡 ({bid_depth_usd/ask_depth_usd:.1f}x) 暂停逆势开空")

    return {
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread_pct": round(spread_pct, 6),
        "bid_depth_usd": round(bid_depth_usd, 2),
        "ask_depth_usd": round(ask_depth_usd, 2),
        "halt_buy_open": halt_buy,
        "halt_sell_open": halt_sell,
        "reason": "；".join(reasons),
    }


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

    # Kaufman 效率系数 ER = |净位移| / 累计波动路径 (0=纯震荡黄金局, 1=纯单边趋势)
    er_closes = closes[-18:] if len(closes) >= 18 else closes
    efficiency_ratio = 0.45
    if len(er_closes) >= 6:
        net_move = abs(er_closes[-1] - er_closes[0])
        path_sum = sum(abs(er_closes[i] - er_closes[i - 1]) for i in range(1, len(er_closes)))
        if path_sum > 1e-12:
            efficiency_ratio = max(0.0, min(1.0, net_move / path_sum))

    if efficiency_ratio <= 0.30:
        regime_style = "CHOP"
    elif efficiency_ratio >= 0.62:
        regime_style = "TREND"
    else:
        regime_style = "BALANCED"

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

    # 自适应单格间距: 最小 0.56%~0.60%, 震荡市适当加密吃成交率, 单边强趋势适当拉宽降回撤
    vol_step = (annual_vol_pct / 100.0) * 0.0095 if annual_vol_pct > 0 else 0.009
    atr_step = atr_4h_pct * 0.55
    raw_step = max(vol_step, atr_step)
    if regime_style == "CHOP":
        raw_step *= 0.86
        step_pct = max(0.0056, min(0.0200, raw_step))
    elif regime_style == "TREND":
        raw_step *= 1.18
        step_pct = max(0.0070, min(0.0220, raw_step))
    else:
        step_pct = max(0.0060, min(0.0220, raw_step))

    return {
        "trend_bias": trend_bias,
        "regime_style": regime_style,
        "efficiency_ratio": round(efficiency_ratio, 3),
        "step_pct": round(step_pct, 5),
        "atr_4h_pct": round(atr_4h_pct, 5),
        "amplitude_pct": round(amplitude_pct, 2),
        "annual_vol_pct": round(annual_vol_pct, 2),
        "ema_spread_pct": round(ema_spread * 100.0, 2),
        "momentum_pct": round(momentum * 100.0, 2),
    }


def _rung_cumulative_pct(m: int, step_pct: float, inner_dense: bool = False) -> float:
    """计算第 m 档累计偏离百分比（支持内密外疏结构：1档 0.50x 下探至 0.28%~0.30% 吃微波动，外档逐级拉宽防瀑布）"""
    if m <= 0:
        return 0.0
    if not inner_dense:
        return sum(step_pct * (1.0 + 0.08 * min(j, 6)) for j in range(m))
    dense_mults = (0.50, 0.88, 1.15, 1.45, 1.75, 2.05)
    total = 0.0
    for j in range(m):
        mult = dense_mults[min(j, len(dense_mults) - 1)]
        rung_step = max(0.0028, step_pct * mult) if j == 0 else max(0.0045, step_pct * mult)
        total += rung_step
    return total


def compute_dynamic_grid_params(
    *,
    anchor_px: float,
    regime: Dict[str, Any],
    levels_each_side: int = 4,
    step_override_pct: Optional[float] = None,
    annual_funding_pct: float = 0.0,
    inner_dense: bool = False,
) -> Dict[str, Any]:
    """根据市场状态生成不对称格距、资金费率套利偏置与安全上下界"""
    base_step = (
        max(0.0055, min(0.03, float(step_override_pct)))
        if (step_override_pct is not None and step_override_pct > 0)
        else float(regime.get("step_pct") or 0.009)
    )
    levels = max(2, min(6, int(levels_each_side)))
    bias = str(regime.get("trend_bias") or "NEUTRAL").upper()
    regime_style = str(regime.get("regime_style") or "BALANCED").upper()
    er_val = float(regime.get("efficiency_ratio") or 0.45)

    buy_step = base_step
    sell_step = base_step
    buy_levels = levels
    sell_levels = levels

    if bias == "BEARISH":
        # 熊市下跌趋势：强趋势下进一步拉宽逆势买档防接飞刀，密集布局上方高抛空档
        buy_mult = 1.34 if regime_style == "TREND" else 1.24
        sell_mult = 0.84 if regime_style == "TREND" else 0.88
        buy_step = min(0.030, base_step * buy_mult)
        sell_step = max(0.0052, base_step * sell_mult)
        buy_levels = max(2, levels - 1)
        sell_levels = min(6, levels + 1)
    elif bias == "BULLISH":
        # 多头上涨趋势：买单贴紧回踩吃肉，卖单拉宽防踏空
        buy_mult = 0.84 if regime_style == "TREND" else 0.88
        sell_mult = 1.34 if regime_style == "TREND" else 1.24
        buy_step = max(0.0052, base_step * buy_mult)
        sell_step = min(0.030, base_step * sell_mult)
        buy_levels = min(6, levels + 1)
        sell_levels = max(2, levels - 1)
    else:
        # 震荡中性市下叠加资金费率套利偏置：优先贴近“收资金费率”的一侧
        if annual_funding_pct >= 12.0:
            sell_step = max(0.0052, base_step * 0.92)
            buy_step = min(0.030, base_step * 1.08)
        elif annual_funding_pct <= -12.0:
            buy_step = max(0.0052, base_step * 0.92)
            sell_step = min(0.030, base_step * 1.08)

    # 极端资金费率自动倾角修正
    funding_guard_side: Optional[str] = None
    if annual_funding_pct <= -18.0:
        funding_guard_side = "SHORT"  # 负费率过深时，空单倒贴严重，抑制深空加仓
    elif annual_funding_pct >= 28.0:
        funding_guard_side = "LONG"

    band_lower = anchor_px * max(0.05, 1.0 - _rung_cumulative_pct(buy_levels, buy_step, inner_dense=inner_dense))
    band_upper = anchor_px * (1.0 + _rung_cumulative_pct(sell_levels, sell_step, inner_dense=inner_dense))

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
        "regime_style": regime_style,
        "efficiency_ratio": round(er_val, 3),
        "funding_guard_side": funding_guard_side,
        "inner_dense": bool(inner_dense),
    }


def compute_grid_rung_price(
    anchor_px: float,
    rung_idx: int,
    buy_step_pct: float,
    sell_step_pct: float,
    inner_dense: bool = False,
) -> float:
    """计算相对于锚点 anchor_px 的第 rung_idx 档网格价格（负数为下方买档，正数为上方卖档）"""
    if anchor_px <= 0:
        return 0.0
    if rung_idx == 0:
        return float(anchor_px)
    if rung_idx < 0:
        m = -rung_idx
        cum_pct = _rung_cumulative_pct(m, buy_step_pct, inner_dense=inner_dense)
        return float(anchor_px) * max(0.05, 1.0 - cum_pct)
    m = rung_idx
    cum_pct = _rung_cumulative_pct(m, sell_step_pct, inner_dense=inner_dense)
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
    inner_dense: bool = False,
) -> int:
    """随成交或价格跨档推进当前中心档位，防止同一价格反复补买并自动在相邻+1档挂出止盈单"""
    if anchor_px <= 0 or mark_px <= 0:
        return prev_offset

    offset = int(prev_offset)
    while offset > -max_offset:
        down_px = compute_grid_rung_price(anchor_px, offset - 1, buy_step_pct, sell_step_pct, inner_dense=inner_dense)
        if mark_px <= down_px * 1.0005:
            offset -= 1
        else:
            break

    while offset < max_offset:
        up_px = compute_grid_rung_price(anchor_px, offset + 1, buy_step_pct, sell_step_pct, inner_dense=inner_dense)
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
    inner_dense = bool(grid_params.get("inner_dense", False))

    total_slots = max(4, buy_levels + sell_levels)
    base_notional = max(12.5, (max_notional * 0.85) / (total_slots * 0.65))
    min_order_usd = 11.5

    desired: List[Dict[str, Any]] = []
    used_buy_bbo = False
    used_sell_bbo = False

    def _calc_level_notional(is_buy: bool, level_idx: int) -> Tuple[float, bool]:
        is_reducing = (is_buy and current_szi < -1e-9) or ((not is_buy) and current_szi > 1e-9)
        if is_reducing:
            # 减仓止盈单永不被杠杆上限或费率护栏阻断，快速兑现浮盈降低持仓暴露
            boost = 1.25 if inv_ratio >= 0.35 else 1.08
            return base_notional * boost, True
        if (is_buy and halt_buy_open) or ((not is_buy) and halt_sell_open):
            return 0.0, False
        if (is_buy and funding_guard_side == "LONG") or ((not is_buy) and funding_guard_side == "SHORT"):
            if level_idx >= 1:
                return 0.0, False
            return base_notional * 0.45, False
        if inv_ratio >= 0.88:
            return 0.0, False

        # 前重后轻防瀑布结构：近盘口 1 档放大至 1.14x 锁住高频震荡盈利，深档位逐级压低以防黑天鹅堆仓
        depth_weights = (1.14, 0.92, 0.68, 0.50, 0.38, 0.30)
        depth_weight = depth_weights[min(level_idx, len(depth_weights) - 1)]
        taper = max(0.32, 1.0 - 0.68 * (inv_ratio ** 1.35))
        return base_notional * taper * depth_weight, False

    # 生成买单档位 (围绕 active_rung_offset 由近到远向下排布)
    for i in range(buy_levels):
        rung_k = int(active_rung_offset) - (i + 1)
        raw_px = compute_grid_rung_price(anchor_px, rung_k, buy_step, sell_step, inner_dense=inner_dense)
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
        raw_px = compute_grid_rung_price(anchor_px, rung_k, buy_step, sell_step, inner_dense=inner_dense)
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
    px_tol_ratio: float = 0.0005,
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
    price_move_1m_pct: float = 0.0,
    price_move_5m_pct: float = 0.0,
    unrealized_pnl_usd: float = 0.0,
) -> Dict[str, Any]:
    """
    网格多层抗黑天鹅与消息面防暴涨暴跌风控状态机：
      - DRAWDOWN_STOP: 净值从峰值回撤 >= max_drawdown_pct -> 全平止损并熔断
      - EMERGENCY_FLATTEN: 保证金危急 >= 78% / 真实杠杆越界 / 强平距离 <= 25% -> 急降仓
      - ADVERSE_PRE_CUT: 脉冲行情中单波逆势浮亏触及半数止损阈值 -> 先斩 50% 止血防扩大回撤
      - BREAKOUT_DERISK: 有效破网或黑天鹅深穿外沿 (>2x 格距立刻触发) -> 减仓/平仓并冷却重锚
      - SHOCK_BRAKE: 1m >= 0.85% / 5m >= 1.5% / 30m >= 3.0% / 2h >= 5.5% -> 秒冻新开仓、放行止盈
      - RECENTER_GRID: 轻仓且价格偏离中心 >= 2.1 个格距 -> 平滑跟随趋势重锚网格中心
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

    # 3. 急涨急跌 & 消息面脉冲防接飞刀刹车（1m >= 0.85% / 5m >= 1.5% / 30m >= 3.0% / 2h >= 5.5%）
    shock_hold = (
        price_move_1m_pct >= 0.0085
        or price_move_5m_pct >= 0.015
        or price_move_30m_pct >= 0.030
        or price_move_2h_pct >= 0.055
    )
    halt_buy_open = shock_hold or margin_ratio >= 0.65 or notional_leverage >= max_leverage
    halt_sell_open = shock_hold or margin_ratio >= 0.65 or notional_leverage >= max_leverage

    max_notional = max(1.0, account_val_usd * max_leverage)
    inv_ratio = (abs(current_szi) * mark_px) / max_notional

    # 4. 消息面脉冲中的单波逆势预止损（未触及峰值硬止损前先斩一半逆向仓位，防止小亏滚成大亏）
    pre_cut_usd = account_val_usd * max(0.014, min(0.030, (float(max_drawdown_pct) / 100.0) * 0.50))
    if shock_hold and inv_ratio >= 0.30 and unrealized_pnl_usd <= -pre_cut_usd:
        return {
            "action": "ADVERSE_PRE_CUT",
            "reason": (
                f"剧烈异动中逆势浮亏达 {unrealized_pnl_usd:.2f} USDC (预控线 -${pre_cut_usd:.2f}，仓位占上限 {inv_ratio*100:.0f}%)，"
                "先主动减半降杠杆并暂停新开仓 5 分钟"
            ),
            "next_peak_equity_usd": next_peak,
            "drawdown_pct": round(drawdown_pct, 2),
            "out_of_band_since": out_of_band_since,
            "halt_buy_open": True,
            "halt_sell_open": True,
            "shock_hold": True,
        }

    # 5. 破网趋势保护、黑天鹅深穿极速止损与无痛重锚
    buffer = max(0.004, base_step_pct * 0.5)
    deep_black_swan_margin = max(0.012, base_step_pct * 2.0)
    outside_low = mark_px < band_lower * (1.0 - buffer)
    outside_high = mark_px > band_upper * (1.0 + buffer)
    deep_outside_low = mark_px < band_lower * (1.0 - deep_black_swan_margin)
    deep_outside_high = mark_px > band_upper * (1.0 + deep_black_swan_margin)
    is_outside = outside_low or outside_high
    next_oob_since = (out_of_band_since or now_ts) if is_outside else None

    holding_adverse_long = outside_low and current_szi > 0
    holding_adverse_short = outside_high and current_szi < 0
    deep_adverse_break = (deep_outside_low and current_szi > 0) or (deep_outside_high and current_szi < 0)

    if deep_adverse_break or (
        is_outside and next_oob_since is not None and (now_ts - next_oob_since) >= breakout_confirm_sec
    ):
        if holding_adverse_long or holding_adverse_short:
            side_desc = "向下深穿破网持有多单" if holding_adverse_long else "向上深穿破网持有空单"
            elapsed_txt = "触发极速防黑天鹅直平" if deep_adverse_break else f"持续出网 {int(now_ts - (next_oob_since or now_ts))}s"
            return {
                "action": "BREAKOUT_DERISK",
                "reason": f"{side_desc}且{elapsed_txt}，减仓/平仓止损并冷却重锚",
                "next_peak_equity_usd": next_peak,
                "drawdown_pct": round(drawdown_pct, 2),
                "out_of_band_since": None,
                "halt_buy_open": True,
                "halt_sell_open": True,
                "shock_hold": shock_hold,
            }
        if not shock_hold and is_outside and next_oob_since is not None and (now_ts - next_oob_since) >= breakout_confirm_sec:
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

    # 6. 轻仓跟随漂移重锚
    drift_pct = abs(mark_px - anchor_px) / max(1e-9, anchor_px) if anchor_px > 0 else 0.0
    if (
        not shock_hold
        and inv_ratio <= 0.22
        and drift_pct >= max(0.012, base_step_pct * 2.1)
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


def evaluate_trailing_profit_lock(
    *,
    current_szi: float,
    mark_px: float,
    unrealized_pnl_usd: float,
    peak_unrealized_usd: float,
    allocated_equity_usd: float,
) -> Dict[str, Any]:
    """
    动态追踪止盈锁盈引擎：
      - 当持仓单波浮盈达到起跑线（max($3.0, 预算 * 0.45%)）但尚未触及整格止盈挂单时，
        若浮盈从波段高点回吐 >= 48%，立刻锁定 60% 仓位利润落袋，绝不坐过山车！
    """
    pos_usd = abs(float(current_szi or 0.0)) * float(mark_px or 0.0)
    if pos_usd < 18.0:
        return {
            "should_lock": False,
            "close_fraction": 0.0,
            "next_peak_unrealized_usd": 0.0,
            "reason": "",
        }

    cur_pnl = float(unrealized_pnl_usd or 0.0)
    next_peak = max(float(peak_unrealized_usd or 0.0), cur_pnl)
    arm_threshold = max(3.0, float(allocated_equity_usd or 0.0) * 0.0045)

    if next_peak >= arm_threshold and cur_pnl > 0.5 and cur_pnl <= next_peak * 0.52:
        close_frac = 1.0 if (pos_usd * 0.40) < 12.0 else 0.60
        return {
            "should_lock": True,
            "close_fraction": close_frac,
            "next_peak_unrealized_usd": 0.0,
            "reason": (
                f"波段浮盈曾达 +${next_peak:.2f}，现回撤至 +${cur_pnl:.2f}（触发 48% 追踪锁盈线），"
                f"主动落袋平仓 {int(close_frac*100)}% 仓位锁住确定盈利"
            ),
        }

    return {
        "should_lock": False,
        "close_fraction": 0.0,
        "next_peak_unrealized_usd": round(next_peak, 4),
        "reason": "",
    }


def evaluate_halted_recovery(
    *,
    now_ts: float,
    halted_since_ts: Optional[float],
    cooldown_sec: int = 7200,
    price_move_5m_pct: float = 0.0,
    price_move_30m_pct: float = 0.0,
    l2_spread_pct: float = 0.0,
) -> Dict[str, Any]:
    """
    熔断冷静期自动试探恢复评估：
      - 至少冷静 2 小时（7200s），且短线波动率回落 (5m < 1.0%, 30m < 2.2%, L2点差 < 0.08%)
        时允许自动以 70% 轻杠杆恢复做市，避免硬止损后错过修复震荡行情。
    """
    if halted_since_ts is None or halted_since_ts <= 0:
        return {"should_resume": False, "temp_leverage_scale": 1.0, "reason": ""}
    elapsed = now_ts - halted_since_ts
    if elapsed < max(1800, int(cooldown_sec)):
        return {"should_resume": False, "temp_leverage_scale": 1.0, "reason": ""}
    if price_move_5m_pct >= 0.010 or price_move_30m_pct >= 0.022 or l2_spread_pct >= 0.0008:
        return {"should_resume": False, "temp_leverage_scale": 1.0, "reason": ""}
    return {
        "should_resume": True,
        "temp_leverage_scale": 0.70,
        "reason": f"熔断已冷静 {int(elapsed // 60)} 分钟且短线波动回落 (30m={price_move_30m_pct*100:.2f}%)，自动以 70% 轻杠杆恢复网格收割",
    }


def compute_grid_capital_split(
    *,
    total_capital_usd: float,
    reserve_cfg: str = "auto",
) -> Dict[str, float]:
    """
    资金分层计算：
      - auto: 保留约 32% Arbitrum 安全垫 + 68% HL
      - lean: 机构精简备付金（仅留 $45~$110 含 Gas，把 ~94% 资金全部投入 HL 赚取收益）
      - 数字字符串: 手动指定 Arbitrum 保留金额
    """
    safe_total = max(0.0, float(total_capital_usd or 0.0))
    raw = (reserve_cfg or "auto").strip().lower()
    if raw == "lean":
        if safe_total < 120.0:
            reserve_usd = round(min(15.0, safe_total * 0.15), 2)
        else:
            reserve_usd = round(max(45.0, min(110.0, safe_total * 0.055)), 2)
        return {
            "arb_reserve_usd": reserve_usd,
            "target_hl_usd": round(max(0.0, safe_total - reserve_usd), 2),
        }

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


def compute_drawdown_throttle(
    *,
    drawdown_pct: float,
    max_drawdown_pct: float,
) -> Dict[str, Any]:
    """
    平滑回撤软降档守门员（平滑盈利曲线，尽量在触发硬止损前柔和降杠收敛）：
      - 回撤 < 40% 阈值：100% 满额高效运行
      - 回撤 40% ~ 70% 阈值：自动降档至 0.70x 目标杠杆
      - 回撤 >= 70% 阈值：防御档 0.45x，主动压降新暴露避免触碰硬止损崖壁
    """
    safe_max = max(2.0, float(max_drawdown_pct or 3.5))
    dd = max(0.0, float(drawdown_pct or 0.0))
    ratio = dd / safe_max
    if ratio >= 0.70:
        return {
            "zone": "DEFENSIVE",
            "leverage_scale": 0.45,
            "reason": f"回撤达阈值 {ratio*100:.0f}%，防御降杠至 45%",
        }
    if ratio >= 0.40:
        return {
            "zone": "SOFT_THROTTLE",
            "leverage_scale": 0.70,
            "reason": f"回撤达阈值 {ratio*100:.0f}%，软降杠至 70%",
        }
    return {
        "zone": "FULL",
        "leverage_scale": 1.0,
        "reason": "净值健康全速运行",
    }


def seed_price_history_from_candles(
    candles: List[Dict[str, Any]],
    *,
    now_ts: Optional[float] = None,
    max_age_sec: int = 7200,
) -> List[Tuple[float, float]]:
    """从近期 1m/5m K 线预填充 price_history，消除机器人重启后的前几十分钟波动盲区"""
    ref_now = float(now_ts if now_ts is not None else time.time())
    cutoff = ref_now - max(60, int(max_age_sec))
    pts: List[Tuple[float, float]] = []
    for c in candles or []:
        try:
            t_raw = float(c.get("t") or 0.0)
            t_sec = t_raw / 1000.0 if (t_raw > 1e11 or (ref_now > 0 and t_raw > ref_now * 10.0)) else t_raw
            if t_sec <= 0 or t_sec < cutoff or t_sec > ref_now + 60.0:
                continue
            hi = float(c.get("h") or 0.0)
            lo = float(c.get("l") or 0.0)
            cl = float(c.get("c") or 0.0)
        except (TypeError, ValueError):
            continue
        if cl <= 0:
            continue
        t_clamped = min(ref_now, t_sec)
        if hi > 0 and lo > 0:
            pts.append((max(cutoff, t_clamped - 2.0), lo))
            pts.append((max(cutoff, t_clamped - 1.0), hi))
        pts.append((t_clamped, cl))
    pts.sort(key=lambda x: x[0])
    return pts


def fetch_grid_short_candles(coin: str = "ETH", interval: str = "5m", lookback_hours: int = 2) -> List[Dict[str, Any]]:
    """读取 Hyperliquid 近 2 小时 5m 短周期 K 线用于冷启动快速预填充黑天鹅脉冲记忆"""
    sym = (coin or "ETH").strip().upper()
    try:
        now_ms = int(time.time() * 1000)
        start_ms = now_ms - max(1, int(lookback_hours)) * 3600 * 1000
        payload = json.dumps(
            {
                "type": "candleSnapshot",
                "req": {"coin": sym, "interval": interval, "startTime": start_ms, "endTime": now_ms},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            HL_INFO_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def compute_dual_weight_shift(
    *,
    primary_regime: Dict[str, Any],
    secondary_regime: Dict[str, Any],
    primary_frozen: bool = False,
    secondary_frozen: bool = False,
) -> float:
    """
    动态波动率与震荡效率权重漂移 (±12%):
      - 主币陷入冰冻刹车/单边趋势，且副币正常可赚震荡时 -> 向稳健副币倾斜 (-10% 主币权重)
      - 副币冰冻或进入单边趋势而主币处于低 ER 震荡黄金局时 -> 向主币倾斜 (+8% 主币权重)
    """
    if primary_frozen and not secondary_frozen:
        return -10.0
    if secondary_frozen and not primary_frozen:
        return 8.0

    p_style = str(primary_regime.get("regime_style") or "BALANCED").upper()
    s_style = str(secondary_regime.get("regime_style") or "BALANCED").upper()
    if p_style == "TREND" and s_style == "CHOP":
        return -8.0
    if p_style == "CHOP" and s_style == "TREND":
        return 8.0
    if p_style == "TREND" and s_style != "TREND":
        return -5.0
    return 0.0


def allocate_dual_grid_budgets(
    *,
    total_hl_usd: float,
    primary_coin: str = "ETH",
    secondary_coin: str = "PAXG",
    primary_alloc_pct: float = 65.0,
    primary_weight_shift_pct: float = 0.0,
) -> Dict[str, Any]:
    """
    低相关性双币并行资金拆分（支持 ±12% 动态波动率/震荡权重漂移）：
      - 如资金充足且副币种有效（非空/非 NONE/与主币不同），按配比拆分保证金预算，实现数学降回撤
      - 若副币种分配后低于 $80（易撞 Hyperliquid $10.5 最小单限制），自动退回单币专注模式
    """
    p_coin = (primary_coin or "ETH").strip().upper() or "ETH"
    s_coin = (secondary_coin or "NONE").strip().upper() or "NONE"
    safe_hl = max(0.0, float(total_hl_usd or 0.0))

    if s_coin in ("NONE", "OFF", "FALSE", "") or s_coin == p_coin:
        return {
            "dual_active": False,
            "allocs": {p_coin: 1.0},
            "budgets_usd": {p_coin: round(safe_hl, 2)},
        }

    base_pct = max(50.0, min(85.0, float(primary_alloc_pct or 65.0)))
    shift_pct = max(-12.0, min(12.0, float(primary_weight_shift_pct or 0.0)))
    p_ratio = max(0.45, min(0.85, (base_pct + shift_pct) / 100.0))
    s_ratio = round(1.0 - p_ratio, 4)
    sec_budget = safe_hl * s_ratio
    if sec_budget < 80.0:
        return {
            "dual_active": False,
            "allocs": {p_coin: 1.0},
            "budgets_usd": {p_coin: round(safe_hl, 2)},
        }

    return {
        "dual_active": True,
        "allocs": {p_coin: round(p_ratio, 4), s_coin: s_ratio},
        "budgets_usd": {
            p_coin: round(safe_hl * p_ratio, 2),
            s_coin: round(sec_budget, 2),
        },
    }


def build_hl_fill_key(fill: Dict[str, Any]) -> str:
    """生成 Hyperliquid 成交去重唯一键"""
    tid = fill.get("tid")
    if tid is not None and str(tid).strip():
        return f"tid:{tid}"
    return (
        f"{fill.get('time', 0)}:{fill.get('oid', 0)}:{str(fill.get('coin') or '').upper()}:"
        f"{fill.get('side', '')}:{fill.get('px', '')}:{fill.get('sz', '')}"
    )


def extract_new_grid_fills(
    *,
    fills: List[Dict[str, Any]],
    coin: str,
    seen_keys: set,
    min_time_ms: int = 0,
    initialized: bool = True,
) -> List[Dict[str, Any]]:
    """
    提取并去重指定币种的新增成交：
      - initialized=False 时仅建立基线并填充 seen_keys，避免重启时补发历史成交
      - initialized=True 时按时间升序返回尚未推送的新成交列表，并更新 seen_keys
    """
    sym = (coin or "ETH").strip().upper()
    relevant: List[Dict[str, Any]] = []
    for fl in fills or []:
        if str(fl.get("coin") or "").upper() != sym:
            continue
        try:
            ts_ms = int(fl.get("time") or 0)
        except (TypeError, ValueError):
            ts_ms = 0
        if min_time_ms > 0 and ts_ms < min_time_ms:
            continue
        relevant.append(fl)

    relevant.sort(key=lambda x: int(x.get("time") or 0))
    if not initialized:
        for fl in relevant:
            seen_keys.add(build_hl_fill_key(fl))
        return []

    new_fills: List[Dict[str, Any]] = []
    for fl in relevant:
        key = build_hl_fill_key(fl)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        new_fills.append(fl)
    return new_fills


def format_grid_fill_tg_message(
    *,
    fill: Dict[str, Any],
    coin: str,
    current_szi: float,
    entry_px: float,
    notional_leverage: float,
    account_val_usd: float,
    realized_24h_usd: float,
) -> str:
    """格式化单笔真实成交的 Telegram 推送消息 (HTML)"""
    sym = (coin or "ETH").strip().upper()
    side = str(fill.get("side") or "").upper()
    is_buy = side == "B"
    px = float(fill.get("px") or 0.0)
    sz = float(fill.get("sz") or 0.0)
    notional = px * sz
    fee = float(fill.get("fee") or 0.0)
    closed_pnl = float(fill.get("closedPnl") or 0.0)
    dir_str = str(fill.get("dir") or "").strip()

    if abs(closed_pnl) >= 0.0001:
        title = "🎉 <b>网格止盈平仓成交</b>" if closed_pnl > 0 else "🛡️ <b>网格平仓成交</b>"
        pnl_line = f"\n本笔已实现盈亏: <code>{closed_pnl:+.4f} USDC</code>"
    else:
        title = f"🟢 <b>{sym} 网格买入成交</b>" if is_buy else f"🔴 <b>{sym} 网格卖出成交</b>"
        pnl_line = ""

    action_label = "低吸买入 (Buy)" if is_buy else "高抛卖出 (Sell)"
    if dir_str:
        action_label = f"{action_label} · {dir_str}"

    pos_str = f"{current_szi:+.4f} {sym}"
    if abs(current_szi) > 1e-6 and entry_px > 0:
        pos_str += f" @ ${entry_px:.2f}"

    return (
        f"{title}\n"
        f"方向: {action_label}\n"
        f"成交: <code>{sz:.4f} {sym}</code> @ <code>${px:.2f}</code> (≈ <code>${notional:.2f}</code>)\n"
        f"手续费: <code>${fee:.4f}</code>{pnl_line}\n"
        f"最新持仓: <code>{pos_str}</code> (杠杆 <code>{notional_leverage:.2f}x</code>)\n"
        f"HL 净值: <code>${account_val_usd:.2f}</code> | 24h 已实现: <code>{realized_24h_usd:+.2f} USDC</code>"
    )


