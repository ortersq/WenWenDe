# -*- coding: utf-8 -*-
"""
纯量化风控与自适应参数决策引擎 (risk_engine.py)
负责：
  1. 根据近期 Hyperliquid 7 日 K 线振幅与年化波动率，自动选择稳健 ETH LP 区间宽度 (±12% / ±15% / ±20%)
  2. 全自动无人值守风控状态机：
     - 突发大额偏差即时纠偏通道（绕过 5 分钟普通冷却，仅留 45 秒防重锁）
     - 出圈持续确认后自动重开区间（防假突破反复磨损）
     - 稳定币池出圈自愈判断
     - 暴涨保证金高危自动跨链追保（含 5 分钟防重复充值冷却）
     - 黑天鹅极端行情全自动平仓避险（稳定币严重脱锚 / 保证金濒危 >= 85% / 极端价差持续脱轨）
"""

import math
import time
import json
import urllib.request
import logging
from typing import Dict, Any, List, Tuple, Optional

logger = logging.getLogger("RiskEngine")

HL_INFO_URL = "https://api.hyperliquid.xyz/info"


def compute_adaptive_eth_range_from_candles(
    candles: List[Dict[str, Any]], config_value: str = "auto"
) -> Tuple[float, str]:
    """根据配置或近期 7 日 4h K 线波动率自动计算 ETH LP 单边区间宽度"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            val = float(raw)
            if val > 1.0:
                val = val / 100.0
            clamped = max(0.06, min(0.35, val))
            return clamped, f"固定配置 ±{clamped * 100:.0f}%"
        except ValueError:
            pass

    if not candles or len(candles) < 6:
        return 0.15, "默认稳健 ±15%（K 线样本不足）"

    highs = []
    lows = []
    closes = []
    for c in candles:
        try:
            h = float(c.get("h", 0))
            l = float(c.get("l", 0))
            cl = float(c.get("c", 0))
            if h > 0 and l > 0 and cl > 0:
                highs.append(h)
                lows.append(l)
                closes.append(cl)
        except (TypeError, ValueError):
            continue

    if len(closes) < 6 or min(lows) <= 0:
        return 0.15, "默认稳健 ±15%"

    max_high = max(highs)
    min_low = min(lows)
    amplitude_pct = ((max_high - min_low) / min_low) * 100.0

    log_rets = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            log_rets.append(math.log(closes[i] / closes[i - 1]))

    annual_vol_pct = 0.0
    if len(log_rets) >= 2:
        mean_r = sum(log_rets) / len(log_rets)
        var = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
        # 默认以 4h K 线折算年化波动率 (365 * 6 = 2190 根/年)
        annual_vol_pct = math.sqrt(var) * math.sqrt(365.0 * 6.0) * 100.0

    if amplitude_pct >= 16.0 or annual_vol_pct >= 75.0:
        return 0.20, f"高波动自动放宽至 ±20% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"
    if amplitude_pct <= 9.0 and annual_vol_pct < 55.0:
        return 0.12, f"温和震荡自动收窄至 ±12% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"
    return 0.15, f"常规行情自动匹配 ±15% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"


def normalize_external_candles(source: str, payload: Any) -> List[Dict[str, Any]]:
    """将 Binance Vision 或 OKX K 线响应统一转换为 {h, l, c} 列表"""
    rows: List[Any] = []
    if source == "binance" and isinstance(payload, list):
        rows = payload
    elif source == "okx" and isinstance(payload, dict) and isinstance(payload.get("data"), list):
        # OKX 返回逆序，反转按时间正序
        rows = list(reversed(payload["data"]))
    else:
        return []

    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        try:
            h = float(row[2])
            l = float(row[3])
            c = float(row[4])
            if h > 0 and l > 0 and c > 0:
                out.append({"h": h, "l": l, "c": c})
        except (TypeError, ValueError):
            continue
    return out


def fetch_adaptive_eth_range_pct(config_value: str = "auto") -> Tuple[float, str]:
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        return compute_adaptive_eth_range_from_candles([], config_value)

    # 1. 主源 Hyperliquid (含 1 次快速重试)
    for _ in range(2):
        try:
            now_ms = int(time.time() * 1000)
            start_ms = now_ms - 7 * 24 * 3600 * 1000
            payload = json.dumps(
                {
                    "type": "candleSnapshot",
                    "req": {"coin": "ETH", "interval": "4h", "startTime": start_ms, "endTime": now_ms},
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
                return compute_adaptive_eth_range_from_candles(candles, "auto")
        except Exception as e:
            logger.warning(f"Hyperliquid 7 日 K 线获取重试中: {e}")

    # 2. 备用源 Binance Vision
    try:
        req = urllib.request.Request(
            "https://data-api.binance.vision/api/v3/klines?symbol=ETHUSDT&interval=4h&limit=42",
            headers={"User-Agent": "WenWenDeBot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("binance", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            pct, reason = compute_adaptive_eth_range_from_candles(candles, "auto")
            return pct, f"{reason} [Binance镜像]"
    except Exception as e:
        logger.warning(f"Binance 镜像 K 线获取失败: {e}")

    # 3. 备用源 OKX
    try:
        req = urllib.request.Request(
            "https://www.okx.com/api/v5/market/candles?instId=ETH-USDT-SWAP&bar=4H&limit=42",
            headers={"User-Agent": "WenWenDeBot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("okx", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            pct, reason = compute_adaptive_eth_range_from_candles(candles, "auto")
            return pct, f"{reason} [OKX备用]"
    except Exception as e:
        logger.warning(f"OKX 备用 K 线获取失败，回退默认 ±15%: {e}")

    return 0.15, "回退稳健 ±15%"


def evaluate_autonomous_risk(
    *,
    now_ts: float,
    lp_in_range: bool,
    lp_val_usd: float,
    delta_usd: float,
    effective_threshold_usd: float,
    stable_present: bool,
    stable_in_range: bool,
    stable_price: float,
    price_divergence: float,
    margin_ratio: float,
    arb_idle_usdc: float,
    out_of_range_since: Optional[float],
    stable_oor_since: Optional[float],
    severe_depeg_streak: int,
    severe_div_since: Optional[float],
    last_recenter_ts: float,
    recenter_count_24h: int,
    last_trade_ts: float,
    trades_24h_count: int,
    last_margin_rescue_ts: float = 0.0,
    auto_recenter_enabled: bool = True,
    auto_black_swan_enabled: bool = True,
    out_of_range_confirm_sec: int = 900,
    stable_oor_confirm_sec: int = 1800,
    recenter_cooldown_sec: int = 7200,
    max_daily_recenters: int = 3,
    cooldown_seconds: int = 300,
    max_daily_trades: int = 24,
    max_price_divergence: float = 0.015,
    extreme_divergence_ratio: float = 0.035,
    extreme_div_confirm_sec: int = 300,
    margin_rescue_ratio: float = 0.78,
    margin_emergency_ratio: float = 0.85,
) -> Dict[str, Any]:
    """根据当前持仓、价差、保证金、稳定币锚定情况返回全自动决策指令"""

    # 1. 稳定币脱锚跟踪（连续 3 次偏离 >= 1.5%）
    if stable_present and stable_price > 0 and abs(stable_price - 1.0) >= 0.015:
        next_depeg_streak = severe_depeg_streak + 1
    else:
        next_depeg_streak = 0

    # 2. 极端价差持续脱轨跟踪 (> 3.5%)
    if price_divergence > extreme_divergence_ratio:
        next_severe_div_since = severe_div_since if severe_div_since is not None else now_ts
    else:
        next_severe_div_since = None

    # 3. 超级黑天鹅自动避险判定（最高优先级）
    emergency_reason: Optional[str] = None
    if auto_black_swan_enabled:
        if next_depeg_streak >= 3:
            emergency_reason = f"STABLECOIN_DEPEG (USDC/USDT0={stable_price:.4f})"
        elif margin_ratio >= margin_emergency_ratio:
            emergency_reason = f"MARGIN_CRITICAL ({margin_ratio * 100:.1f}% >= {margin_emergency_ratio * 100:.0f}%)"
        elif next_severe_div_since is not None and (now_ts - next_severe_div_since) >= extreme_div_confirm_sec:
            emergency_reason = f"EXTREME_DIVERGENCE ({price_divergence * 100:.2f}% 持续超过 {extreme_div_confirm_sec}s)"

    # 4. 出圈持续时间跟踪
    if not lp_in_range:
        next_oor_since = out_of_range_since if out_of_range_since is not None else now_ts
    else:
        next_oor_since = None

    if stable_present and not stable_in_range:
        next_stable_oor_since = stable_oor_since if stable_oor_since is not None else now_ts
    else:
        next_stable_oor_since = None

    # 若即将触发一键紧急撤出，无需做任何救仓或重开动作
    if emergency_reason is not None:
        return {
            "emergency_reason": emergency_reason,
            "rescue_deposit_usdc": 0.0,
            "recenter_eth": False,
            "recenter_stable": False,
            "hedge_action": "NONE",
            "out_of_range_since": next_oor_since,
            "stable_oor_since": next_stable_oor_since,
            "severe_depeg_streak": next_depeg_streak,
            "severe_div_since": next_severe_div_since,
        }

    # 5. 自动跨链追保（保证金率 >= 78% 且距离上次跨链 >= 5 分钟，且钱包有 >= 10 USDC）
    rescue_deposit_usdc = 0.0
    if (
        margin_ratio >= margin_rescue_ratio
        and arb_idle_usdc >= 10.0
        and (last_margin_rescue_ts <= 0.0 or (now_ts - last_margin_rescue_ts) >= 300)
    ):
        # 留 $2 缓冲并至少转入 $10，最高转可用闲置的 85%
        rescue_deposit_usdc = round(min(max(10.0, arb_idle_usdc * 0.85), max(0.0, arb_idle_usdc - 1.5)), 2)
        if rescue_deposit_usdc < 10.0:
            rescue_deposit_usdc = 0.0

    # 6. 自动重开判断（ETH 池 & 稳定币池）
    recenter_cooldown_ok = last_recenter_ts <= 0.0 or (now_ts - last_recenter_ts) >= recenter_cooldown_sec
    recenter_eth = False
    if (
        auto_recenter_enabled
        and next_oor_since is not None
        and (now_ts - next_oor_since) >= out_of_range_confirm_sec
        and price_divergence <= max_price_divergence
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
    ):
        recenter_eth = True

    recenter_stable = False
    if (
        auto_recenter_enabled
        and stable_present
        and next_stable_oor_since is not None
        and (now_ts - next_stable_oor_since) >= stable_oor_confirm_sec
        and 0.994 <= stable_price <= 1.006
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
    ):
        recenter_stable = True

    # 7. 常规对冲 vs 突发快速通道（大偏差时绕过 300s 普通冷却，保留 45s 防重锁）
    hedge_action = "NONE"
    if not recenter_eth and price_divergence <= max_price_divergence and delta_usd >= effective_threshold_usd:
        emergency_delta_trigger = max(effective_threshold_usd * 2.5, lp_val_usd * 0.12)
        is_urgent = delta_usd >= emergency_delta_trigger
        elapsed = float("inf") if last_trade_ts <= 0.0 else (now_ts - last_trade_ts)

        if is_urgent:
            # 突发急涨急跌允许 45 秒后快速纠偏，并给予紧急额度上限 (+6)
            if elapsed >= 45 and trades_24h_count < (max_daily_trades + 6):
                hedge_action = "EMERGENCY_FAST"
        else:
            if elapsed >= cooldown_seconds and trades_24h_count < max_daily_trades:
                hedge_action = "NORMAL"

    return {
        "emergency_reason": None,
        "rescue_deposit_usdc": rescue_deposit_usdc,
        "recenter_eth": recenter_eth,
        "recenter_stable": recenter_stable,
        "hedge_action": hedge_action,
        "out_of_range_since": next_oor_since,
        "stable_oor_since": next_stable_oor_since,
        "severe_depeg_streak": next_depeg_streak,
        "severe_div_since": next_severe_div_since,
    }
