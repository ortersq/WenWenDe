# -*- coding: utf-8 -*-
"""
纯量化风控与自适应参数决策引擎 (risk_engine.py)
负责：
  1. 根据近期 7 日 4h K 线振幅与年化波动率，自动选择 ETH LP 区间宽度：
     - 极速集中模式 profile=turbo (默认)：温和 ±5% / 常规 ±6% / 高波动 ±7%（高集中度收益翻倍，配合出圈自动重开与防锯齿缓冲）
     - 均衡增效模式 profile=yield：温和 ±6% / 常规 ±9% / 高波动 ±14%
     - 保守防出圈模式 profile=conservative：温和 ±12% / 常规 ±15% / 高波动 ±20%
     （主源 Hyperliquid 拥堵时自动切换 Binance / OKX 备用 K 线）
  2. 震荡防锯齿缓冲 + 全自动无人值守风控状态机：
     - 窄区间 Gamma 自适应阈值抬升 + 4 小时反向对冲 1.35x 迟滞 + 90 秒连续确认去插针毛刺
     - 剧烈急跌/暴涨冲击刹车（30 分钟振幅 >= 8% 时暂停重开 LP，锁死 1:1 零无常损失对冲态）
     - 突发大额偏差即时纠偏通道（绕过 5 分钟冷却与缓冲，仅留 45 秒防重锁；平空降仓永不被日限额阻断）
     - 出圈持续确认后自动重开区间（全自动撤旧池、换币与对齐空单）
     - 暴涨保证金高危自动跨链追保（含 5 分钟防重复充值冷却）
     - 黑天鹅极端行情全自动平仓避险（稳定币脱锚 >= 1.2% 连续2次 / 保证金危急 >= 78% / 真实杠杆 >= 2.6x / 强平距离 <= 22% / 极端价差持续脱轨）
"""

import math
import time
import json
import urllib.request
import logging
from typing import Dict, Any, List, Tuple, Optional

logger = logging.getLogger("RiskEngine")

HL_INFO_URL = "https://api.hyperliquid.xyz/info"


def get_lp_pool_spec(pool_pair: Optional[str] = None) -> Dict[str, Any]:
    """返回标准化的主策略池配置（ETH_USDC | WBTC_USDC | WBTC_ETH）"""
    raw = (pool_pair or "ETH_USDC").strip().upper().replace("/", "_").replace("-", "_")
    if raw in ("WETH_USDC", "ETH_USDC", "ETH"):
        return {
            "pair_id": "ETH_USDC",
            "label": "WETH / USDC 0.05%",
            "fee": 500,
            "base_coin": "ETH",
            "quote_coin": "USDC",
            "hedge_coins": ("ETH",),
            "is_dual_volatile": False,
        }
    if raw in ("WBTC_USDC", "BTC_USDC", "WBTC", "BTC"):
        return {
            "pair_id": "WBTC_USDC",
            "label": "WBTC / USDC 0.05%",
            "fee": 500,
            "base_coin": "BTC",
            "quote_coin": "USDC",
            "hedge_coins": ("BTC",),
            "is_dual_volatile": False,
        }
    if raw in ("WBTC_ETH", "WBTC_WETH", "BTC_ETH", "ETH_BTC", "ETH_WBTC"):
        return {
            "pair_id": "WBTC_ETH",
            "label": "WBTC / WETH 0.05%",
            "fee": 500,
            "base_coin": "BTC",
            "quote_coin": "ETH",
            "hedge_coins": ("BTC", "ETH"),
            "is_dual_volatile": True,
        }
    return {
        "pair_id": "ETH_USDC",
        "label": "WETH / USDC 0.05%",
        "fee": 500,
        "base_coin": "ETH",
        "quote_coin": "USDC",
        "hedge_coins": ("ETH",),
        "is_dual_volatile": False,
    }


def compute_adaptive_eth_range_from_candles(
    candles: List[Dict[str, Any]], config_value: str = "auto", profile: str = "turbo"
) -> Tuple[float, str]:
    """根据配置或近期 7 日 4h K 线波动率自动计算 LP 单边区间宽度"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            val = float(raw)
            if val > 1.0:
                val = val / 100.0
            clamped = max(0.025, min(0.35, val))
            return clamped, f"固定配置 ±{round(clamped * 100, 1):g}%"
        except ValueError:
            pass

    prof = (profile or "turbo").strip().lower()
    if prof == "conservative":
        calm_w, normal_w, wide_w, storm_w, prof_tag = 0.12, 0.15, 0.20, 0.20, "保守"
    elif prof == "yield":
        calm_w, normal_w, wide_w, storm_w, prof_tag = 0.06, 0.09, 0.14, 0.14, "均衡增效"
    elif prof == "dual_pair":
        calm_w, normal_w, wide_w, storm_w, prof_tag = 0.04, 0.05, 0.065, 0.085, "双币相关集中"
    else:
        calm_w, normal_w, wide_w, storm_w, prof_tag = 0.05, 0.06, 0.07, 0.10, "极速集中"

    if not candles or len(candles) < 6:
        return normal_w, f"默认{prof_tag} ±{round(normal_w * 100, 1):g}%（K 线样本不足）"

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
        return normal_w, f"默认{prof_tag} ±{normal_w * 100:.0f}%"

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

    if storm_w > wide_w and (annual_vol_pct >= 105.0 or (amplitude_pct >= 30.0 and annual_vol_pct >= 65.0)):
        return storm_w, f"极端风暴护盾({prof_tag})临时放宽至 ±{round(storm_w * 100, 1):g}% 降LVR与重开损耗 (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"
    if amplitude_pct >= 16.0 or annual_vol_pct >= 75.0:
        return wide_w, f"高波动({prof_tag})放宽至 ±{round(wide_w * 100, 1):g}% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"
    if amplitude_pct <= 9.0 and annual_vol_pct < 55.0:
        return calm_w, f"温和震荡({prof_tag})收窄提效至 ±{round(calm_w * 100, 1):g}% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"
    return normal_w, f"常规行情({prof_tag})匹配 ±{round(normal_w * 100, 1):g}% (7d振幅 {amplitude_pct:.1f}% / 年化波动 {annual_vol_pct:.0f}%)"


def normalize_external_candles(source: str, payload: Any) -> List[Dict[str, Any]]:
    """将 Binance Vision 或 OKX K 线响应统一转换为 {h, l, c} 列表"""
    rows: List[Any] = []
    if source == "binance" and isinstance(payload, list):
        rows = payload
    elif source == "okx" and isinstance(payload, dict) and isinstance(payload.get("data"), list):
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


def _compute_vol_stats_from_candles(candles: List[Dict[str, Any]]) -> Tuple[float, float]:
    """返回 (7日振幅%, 年化波动率%)"""
    highs: List[float] = []
    lows: List[float] = []
    closes: List[float] = []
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
        return 0.0, 0.0

    amplitude_pct = ((max(highs) - min(lows)) / min(lows)) * 100.0
    log_rets: List[float] = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0 and closes[i] > 0:
            log_rets.append(math.log(closes[i] / closes[i - 1]))

    annual_vol_pct = 0.0
    if len(log_rets) >= 2:
        mean_r = sum(log_rets) / len(log_rets)
        var = sum((r - mean_r) ** 2 for r in log_rets) / (len(log_rets) - 1)
        annual_vol_pct = math.sqrt(var) * math.sqrt(365.0 * 6.0) * 100.0
    return amplitude_pct, annual_vol_pct


def _calc_ema(values: List[float], period: int) -> List[float]:
    if not values or period <= 1:
        return list(values)
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1.0 - alpha) * out[-1])
    return out


def compute_asymmetric_eth_range_from_candles(
    candles: List[Dict[str, Any]], config_value: str = "auto", profile: str = "turbo"
) -> Dict[str, Any]:
    """根据波动率与短期趋势偏度计算不对称上下界（总带宽稳健，降低顺势秒出圈频率）"""
    sym_w, base_reason = compute_adaptive_eth_range_from_candles(candles, config_value=config_value, profile=profile)
    amplitude_pct, annual_vol_pct = _compute_vol_stats_from_candles(candles)

    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        return {
            "lower_pct": round(sym_w, 4),
            "upper_pct": round(sym_w, 4),
            "sym_pct": round(sym_w, 4),
            "trend_bias": "NEUTRAL",
            "amplitude_pct": round(amplitude_pct, 2),
            "annual_vol_pct": round(annual_vol_pct, 2),
            "reason": base_reason,
        }

    closes: List[float] = []
    for c in candles:
        try:
            cl = float(c.get("c", 0))
            if cl > 0:
                closes.append(cl)
        except (TypeError, ValueError):
            continue

    lower_pct = sym_w
    upper_pct = sym_w
    trend_bias = "NEUTRAL"
    bias_note = ""

    if annual_vol_pct >= 105.0:
        bias_note = " | 极端风暴维持对称宽区间"
    elif len(closes) >= 12:
        ema8 = _calc_ema(closes, 8)
        ema24 = _calc_ema(closes, 24)
        cur_close = closes[-1]
        cur_ema8 = ema8[-1]
        cur_ema24 = ema24[-1]
        if cur_ema24 > 0 and cur_ema8 > 0:
            ema_spread = (cur_ema8 - cur_ema24) / cur_ema24
            momentum = (cur_close - cur_ema8) / cur_ema8
            if ema_spread >= 0.008 and momentum >= -0.004:
                trend_bias = "BULLISH"
                lower_pct = max(0.035, round(sym_w * 0.82, 4))
                upper_pct = min(0.35, round(sym_w * 1.18, 4))
                bias_note = f" | 偏多趋势微偏 (-{lower_pct*100:.1f}% / +{upper_pct*100:.1f}%)"
            elif ema_spread <= -0.008 and momentum <= 0.004:
                trend_bias = "BEARISH"
                lower_pct = min(0.35, round(sym_w * 1.18, 4))
                upper_pct = max(0.035, round(sym_w * 0.82, 4))
                bias_note = f" | 偏空趋势微偏 (-{lower_pct*100:.1f}% / +{upper_pct*100:.1f}%)"

    return {
        "lower_pct": round(lower_pct, 4),
        "upper_pct": round(upper_pct, 4),
        "sym_pct": round(sym_w, 4),
        "trend_bias": trend_bias,
        "amplitude_pct": round(amplitude_pct, 2),
        "annual_vol_pct": round(annual_vol_pct, 2),
        "reason": f"{base_reason}{bias_note}",
    }


def _fetch_coin_candles_with_fallback(coin: str = "ETH") -> Tuple[List[Dict[str, Any]], str]:
    """依次尝试 Hyperliquid / Binance Vision / OKX 获取最近 7 日 4h K 线"""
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
            logger.warning(f"Hyperliquid {sym} 7 日 K 线获取重试中: {e}")

    try:
        req = urllib.request.Request(
            f"https://data-api.binance.vision/api/v3/klines?symbol={sym}USDT&interval=4h&limit=42",
            headers={"User-Agent": "WenWenDeBot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("binance", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            return candles, "Binance镜像"
    except Exception as e:
        logger.warning(f"Binance 镜像 {sym} K 线获取失败: {e}")

    try:
        req = urllib.request.Request(
            f"https://www.okx.com/api/v5/market/candles?instId={sym}-USDT-SWAP&bar=4H&limit=42",
            headers={"User-Agent": "WenWenDeBot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=6) as resp:
            candles = normalize_external_candles("okx", json.loads(resp.read().decode("utf-8")))
        if len(candles) >= 6:
            return candles, "OKX备用"
    except Exception as e:
        logger.warning(f"OKX 备用 {sym} K 线获取失败: {e}")

    return [], ""


def _fetch_eth_candles_with_fallback() -> Tuple[List[Dict[str, Any]], str]:
    """保持向后兼容：默认读取 ETH 7日4h K线"""
    return _fetch_coin_candles_with_fallback("ETH")


def build_ratio_candles(
    base_candles: List[Dict[str, Any]], quote_candles: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """由 BTC 与 ETH 的 K 线合成 BTC/ETH 相对汇率 K 线（用于 WBTC/WETH 双币相关池区间计算）"""
    n = min(len(base_candles or []), len(quote_candles or []))
    if n < 6:
        return []
    b_tail = base_candles[-n:]
    q_tail = quote_candles[-n:]
    out: List[Dict[str, Any]] = []
    for bc, qc in zip(b_tail, q_tail):
        try:
            bh, bl, bcl = float(bc.get("h", 0)), float(bc.get("l", 0)), float(bc.get("c", 0))
            qh, ql, qcl = float(qc.get("h", 0)), float(qc.get("l", 0)), float(qc.get("c", 0))
            if bcl > 0 and qcl > 0:
                c_rat = bcl / qcl
                h_rat = max(c_rat, (bh / ql) if ql > 0 else c_rat)
                l_rat = min(c_rat, (bl / qh) if qh > 0 else c_rat)
                # 保守限制单根跨资产极值毛刺，贴近真实同步相关性
                h_rat = min(h_rat, c_rat * 1.03)
                l_rat = max(l_rat, c_rat * 0.97)
                out.append({"h": h_rat, "l": l_rat, "c": c_rat})
        except (TypeError, ValueError):
            continue
    return out


def fetch_adaptive_eth_range_bounds(
    config_value: str = "auto",
    profile: str = "turbo",
    annual_funding_pct: Optional[float] = None,
    funding_guard_enabled: bool = True,
    pool_pair: str = "ETH_USDC",
) -> Dict[str, Any]:
    """获取包含波动率、趋势偏度与深度负资金费率护栏的自适应 LP 上下界配置（支持 ETH_USDC / WBTC_USDC / WBTC_ETH）"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        return compute_asymmetric_eth_range_from_candles([], config_value, profile=profile)

    spec = get_lp_pool_spec(pool_pair)
    prof = (profile or "turbo").strip().lower()
    if spec["is_dual_volatile"] and prof != "conservative":
        prof = "dual_pair"

    funding_guard_note = ""
    if (
        funding_guard_enabled
        and prof == "turbo"
        and annual_funding_pct is not None
        and float(annual_funding_pct) <= -18.0
    ):
        prof = "yield"
        funding_guard_note = f" [深负费率护栏({float(annual_funding_pct):.1f}%): 切至均衡宽带降磨损]"

    if spec["is_dual_volatile"]:
        btc_candles, src_b = _fetch_coin_candles_with_fallback("BTC")
        eth_candles, _ = _fetch_eth_candles_with_fallback()
        candles = build_ratio_candles(btc_candles, eth_candles)
        src_tag = src_b or ""
    elif spec["base_coin"] == "BTC":
        candles, src_tag = _fetch_coin_candles_with_fallback("BTC")
    else:
        candles, src_tag = _fetch_eth_candles_with_fallback()

    if len(candles) >= 6:
        res = compute_asymmetric_eth_range_from_candles(candles, "auto", profile=prof)
        if (
            funding_guard_enabled
            and prof == "turbo"
            and annual_funding_pct is not None
            and float(annual_funding_pct) <= -10.0
            and float(res.get("annual_vol_pct", 0.0)) >= 90.0
        ):
            res = compute_asymmetric_eth_range_from_candles(candles, "auto", profile="yield")
            funding_guard_note = (
                f" [高波+负费率双防({float(annual_funding_pct):.1f}% / Vol {res['annual_vol_pct']:.0f}%): 自动切均衡宽带保利润]"
            )
        suffix = f" [{src_tag}]" if src_tag else ""
        res["reason"] = f"[{spec['pair_id']}] {res['reason']}{suffix}{funding_guard_note}"
        return res

    fallback_w = 0.05 if prof == "dual_pair" else (0.15 if prof == "conservative" else (0.09 if prof == "yield" else 0.06))
    return {
        "lower_pct": fallback_w,
        "upper_pct": fallback_w,
        "sym_pct": fallback_w,
        "trend_bias": "NEUTRAL",
        "amplitude_pct": 0.0,
        "annual_vol_pct": 0.0,
        "reason": f"[{spec['pair_id']}] 回退默认 ±{round(fallback_w * 100, 1):g}%{funding_guard_note}",
    }


def fetch_adaptive_eth_range_pct(config_value: str = "auto", profile: str = "turbo") -> Tuple[float, str]:
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        return compute_adaptive_eth_range_from_candles([], config_value, profile=profile)

    prof = (profile or "turbo").strip().lower()
    fallback_w = 0.15 if prof == "conservative" else (0.09 if prof == "yield" else 0.06)
    candles, src_tag = _fetch_eth_candles_with_fallback()
    if len(candles) >= 6:
        pct, reason = compute_adaptive_eth_range_from_candles(candles, "auto", profile=prof)
        return (pct, f"{reason} [{src_tag}]") if src_tag else (pct, reason)

    return fallback_w, f"回退默认 ±{round(fallback_w * 100, 1):g}%"


LEGACY_REBALANCE_THRESHOLD_DEFAULTS = {15.0, 28.0}


def resolve_rebalance_threshold_config(raw_value: Optional[str]) -> Tuple[str, bool]:
    """标准化 REBALANCE_THRESHOLD_USD：将空值或历史模板默认值 (15.0 / 28.0) 自动升级为 auto"""
    raw = (raw_value or "").strip()
    if not raw or raw.lower() == "auto":
        return "auto", False
    try:
        val = float(raw)
        if val <= 0:
            return "auto", False
        if val in LEGACY_REBALANCE_THRESHOLD_DEFAULTS:
            return "auto", True
        return raw, False
    except ValueError:
        return "auto", False


def compute_adaptive_rebalance_threshold(
    *,
    total_portfolio_usd: float,
    lp_val_usd: float,
    config_value: Optional[str] = "auto",
    lp_range_width_pct: Optional[float] = None,
    trades_24h: int = 0,
    annual_funding_pct: Optional[float] = None,
) -> Tuple[float, str]:
    """根据当前总资产、ETH LP 规模、区间宽窄 (Gamma 灵敏度)、近 24h 调仓频率与负资金费率阻尼自适应计算防磨损对冲阈值"""
    safe_total = max(0.0, float(total_portfolio_usd or 0.0))
    safe_lp = max(0.0, float(lp_val_usd or 0.0))
    raw = (config_value or "auto").strip().lower()

    if raw and raw != "auto":
        try:
            manual_val = float(raw)
            if manual_val > 0:
                lp_cap = max(11.0, safe_lp * 0.16) if safe_lp > 0 else manual_val
                effective = round(max(11.0, min(manual_val, lp_cap)), 2)
                return effective, f"固定配置 ${effective:.2f} (设定值 ${manual_val:g})"
        except ValueError:
            pass

    if lp_range_width_pct is not None and lp_range_width_pct > 0:
        clamped_w = max(0.035, min(0.25, float(lp_range_width_pct)))
        # 区间越窄 Gamma 越陡，调仓门槛同步收紧 (~5.0%~6.1% LP) 防止单边扛单放大 LVR；
        # 风暴/宽区间 (±10%~±14%) 适度放宽至 ~7.8%~9.5% LP，过滤极端波动下的低卖高买锯齿磨损
        lp_pct_ratio = max(0.050, min(0.095, 0.050 + (clamped_w - 0.05) * 0.55))
        has_width = True
    else:
        lp_pct_ratio = 0.085
        has_width = False

    damping = 1.0
    if trades_24h >= 6:
        damping = 1.0 + min(0.35, (trades_24h - 5) * 0.05)

    funding_damping = 1.0
    if annual_funding_pct is not None and float(annual_funding_pct) < -5.0:
        funding_damping = 1.0 + min(0.25, (-float(annual_funding_pct) - 5.0) / 80.0)

    base_auto = max(10.5 + safe_total * 0.015, safe_lp * lp_pct_ratio * damping * funding_damping)
    if safe_lp > 0:
        if has_width:
            max_cap_ratio = 0.13 if funding_damping > 1.0 else 0.11
        else:
            max_cap_ratio = 0.19 if funding_damping > 1.0 else 0.17
        lp_cap = max(11.0, safe_lp * max_cap_ratio)
        effective = round(max(11.0, min(base_auto, lp_cap)), 2)
    else:
        effective = round(max(11.0, base_auto), 2)

    width_tag = f", 区间±{lp_range_width_pct * 100:.1f}%" if lp_range_width_pct and lp_range_width_pct > 0 else ""
    damp_tag = f", 震荡阻尼×{damping:.2f}" if damping > 1.0 else ""
    fund_tag = f", 负费率阻尼×{funding_damping:.2f}" if funding_damping > 1.0 else ""
    return effective, f"防锯齿自适应 ${effective:.2f} (总资产=${safe_total:.0f}, ETH池=${safe_lp:.0f}{width_tag}{damp_tag}{fund_tag})"


def evaluate_recenter_economics(
    *,
    lp_val_usd: float,
    cur_width_pct: float,
    target_width_pct: float,
    est_swap_notional_usd: Optional[float] = None,
    est_hl_align_usd: Optional[float] = None,
    est_gas_usd: float = 0.35,
    baseline_daily_fee_bps: float = 45.0,
    max_payback_hours: float = 48.0,
) -> Dict[str, Any]:
    """评估主动收窄旧区间重开的经济账：只有预期手续费增量能在合理回本周期内覆盖磨损才批准执行"""
    safe_lp = max(0.0, float(lp_val_usd or 0.0))
    safe_cur = max(0.01, float(cur_width_pct or 0.10))
    safe_target = max(0.02, float(target_width_pct or 0.06))

    swap_notional = est_swap_notional_usd if est_swap_notional_usd is not None else safe_lp * 0.35
    hl_align = est_hl_align_usd if est_hl_align_usd is not None else safe_lp * 0.12
    est_wear_usd = round(max(0.0, swap_notional * 0.0006 + hl_align * 0.0002 + max(0.0, est_gas_usd)), 4)

    uplift_ratio = max(0.0, (safe_cur / safe_target) - 1.0)
    cur_daily_fee_usd = safe_lp * (baseline_daily_fee_bps / 10000.0)
    est_daily_gain_usd = round(cur_daily_fee_usd * uplift_ratio, 4)

    if uplift_ratio <= 0.05 or est_daily_gain_usd <= 0.01:
        payback_hours = 999.0
    else:
        payback_hours = round((est_wear_usd / est_daily_gain_usd) * 24.0, 1)

    worth_it = safe_lp >= 80.0 and uplift_ratio >= 0.35 and payback_hours <= max_payback_hours
    reason = (
        f"收窄增效比 +{uplift_ratio*100:.0f}% · 预估日增收 +${est_daily_gain_usd:.2f} vs 磨损 ${est_wear_usd:.2f}"
        f" (回本约 {payback_hours:.1f}h)"
    )
    return {
        "worth_it": worth_it,
        "est_wear_usd": est_wear_usd,
        "est_daily_gain_usd": est_daily_gain_usd,
        "payback_hours": payback_hours,
        "reason": reason,
    }


DEFAULT_ALLOC_PCTS = (0.0, 68.0, 32.0)


def resolve_auto_compound_min_config(raw_value: Optional[str]) -> Tuple[float, bool]:
    """标准化 AUTO_COMPOUND_MIN_USD：将空值或旧版小额默认值 (3.0) 自动升级为 8.0，减少小额复投滑点损耗"""
    raw = (raw_value or "").strip()
    if not raw:
        return 8.0, True
    try:
        val = float(raw)
        if val <= 0:
            return 8.0, True
        if abs(val - 3.0) < 1e-6:
            return 8.0, True
        return max(1.0, val), False
    except ValueError:
        return 8.0, True


def resolve_hl_cross_leverage(raw_value: Optional[str]) -> int:
    """解析 Hyperliquid 全仓杠杆倍数设置（默认/auto 起始 3x，固定模式范围 2~5）"""
    raw = (raw_value or "").strip().lower()
    if not raw or raw == "auto":
        return 3
    try:
        val = int(round(float(raw)))
        return max(2, min(5, val))
    except ValueError:
        return 3


def compute_adaptive_hl_cross_leverage(
    config_value: Optional[str] = "auto",
    *,
    hedged_pct: float = 60.0,
    margin_pct: float = 30.0,
    notional_leverage: float = 0.0,
    is_dual_volatile: bool = False,
) -> Tuple[int, str]:
    """根据当前分配比例（LP/HL 保证金占比）与真实杠杆自适应选择 HL 全仓上限（不改变强平价，仅防占保率误报）"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            val = max(2, min(5, int(round(float(raw)))))
            return val, f"固定 {val}x 全仓"
        except ValueError:
            pass

    worst_case_lev = float(hedged_pct) / max(1.0, float(margin_pct))
    factor = 1.0 if is_dual_volatile else 0.72
    peak_lev = max(float(notional_leverage or 0.0), worst_case_lev * factor)

    if peak_lev >= 2.05 or float(notional_leverage or 0.0) >= 1.95:
        return 5, f"比例/杠杆自适应 5x 全仓 (预期峰值杠杆 {peak_lev:.2f}x，释放占保避免误报警)"
    if peak_lev >= 1.60 or float(notional_leverage or 0.0) >= 1.65:
        return 4, f"比例/杠杆自适应 4x 全仓 (预期峰值杠杆 {peak_lev:.2f}x)"
    return 3, f"标准稳健 3x 全仓 (预期峰值杠杆 {peak_lev:.2f}x)"


def resolve_alloc_pcts_config(
    raw_stable: Optional[str],
    raw_hedged_lp: Optional[str],
    raw_hl_margin: Optional[str],
    efficiency_mode: str = "standard",
    pool_pair: str = "ETH_USDC",
) -> Tuple[float, float, float, bool]:
    """标准化资金分配比例：将空值或含稳健池的旧版默认自动升级；high 压缩模式支持 0/78/22 (单币) 与 0/72/28 (双币)"""
    eff = (efficiency_mode or "standard").strip().lower()
    spec = get_lp_pool_spec(pool_pair)
    default_lp, default_hl = (
        (72.0, 28.0) if (eff == "high" and spec["is_dual_volatile"])
        else (78.0, 22.0) if eff == "high"
        else (DEFAULT_ALLOC_PCTS[1], DEFAULT_ALLOC_PCTS[2])
    )

    def _parse(val: Optional[str], default: float) -> float:
        s = (val or "").strip()
        if not s:
            return default
        try:
            return float(s)
        except ValueError:
            return default

    st = _parse(raw_stable, DEFAULT_ALLOC_PCTS[0])
    lp = _parse(raw_hedged_lp, default_lp)
    hl = _parse(raw_hl_margin, default_hl)

    is_legacy_tight = abs(st - 10.0) < 1e-6 and abs(lp - 65.0) < 1e-6 and abs(hl - 25.0) < 1e-6
    is_legacy_stable = abs(st - 10.0) < 1e-6 and abs(lp - 60.0) < 1e-6 and abs(hl - 30.0) < 1e-6
    if is_legacy_tight or is_legacy_stable:
        return 0.0, default_lp, default_hl, True

    return st, lp, hl, False


def validate_and_balance_alloc_pcts(
    stable_pct: float,
    hedged_pct: float,
    margin_pct: float,
    efficiency_mode: str = "standard",
    pool_pair: str = "ETH_USDC",
) -> Tuple[float, float, float, Optional[str]]:
    """校验用户修改后的策略比例：归一化到 100%，并在标准/高压缩效率模式下确保 HL 保证金安全边际"""
    st = max(0.0, float(stable_pct or 0.0))
    lp = max(0.0, float(hedged_pct or 0.0))
    hl = max(0.0, float(margin_pct or 0.0))
    eff = (efficiency_mode or "standard").strip().lower()
    spec = get_lp_pool_spec(pool_pair)
    total = st + lp + hl
    if total <= 0:
        if eff == "high":
            def_lp, def_hl = (72.0, 28.0) if spec["is_dual_volatile"] else (78.0, 22.0)
            return 0.0, def_lp, def_hl, f"分配比例无效（总和为 0），已自动恢复压缩高效默认 0/{def_lp:g}/{def_hl:g}"
        return 0.0, 68.0, 32.0, "分配比例无效（总和为 0），已自动恢复集中高收益默认 0/68/32"

    notes: List[str] = []
    if abs(total - 100.0) > 0.1:
        st = round(st / total * 100.0, 1)
        lp = round(lp / total * 100.0, 1)
        hl = round(100.0 - st - lp, 1)
        notes.append(f"原比例总和≠100%，已等比归一化为 {st:g}/{lp:g}/{hl:g}")

    if lp > 0:
        if eff == "high":
            min_safe_hl = round(max(20.0, min(45.0, lp * (0.36 if spec["is_dual_volatile"] else 0.28))), 1)
        else:
            # 标准稳健模式：防止最坏情况下 LP 100% 转成裸币时 HL 真实杠杆突破 2.3x
            min_safe_hl = round(max(18.0, min(45.0, lp * 0.44)), 1)
        if hl < min_safe_hl:
            need_extra = min_safe_hl - hl
            take_lp = min(max(0.0, lp - 20.0), need_extra)
            lp = round(lp - take_lp, 1)
            rem = need_extra - take_lp
            if rem > 0 and st > 0:
                take_st = min(st, rem)
                st = round(st - take_st, 1)
                rem -= take_st
            hl = round(100.0 - st - lp, 1)
            notes.append(
                f"检测到 HL 保证金占比过低（易在急跌时触发高杠杆撤离），已自动校准安全配比为 {st:g}/{lp:g}/{hl:g}"
            )

    return st, lp, hl, ("；".join(notes) if notes else None)


def resolve_idle_reserve_config(raw_value: Optional[str]) -> Tuple[str, bool]:
    """标准化 IDLE_USDC_RESERVE_USD：空值或历史固定值 40/40.0 自动升级为 auto（按本金缩放 $25~$250）"""
    raw = (raw_value or "").strip()
    if not raw or raw.lower() == "auto":
        return "auto", False
    try:
        val = float(raw)
        if val <= 0:
            return "auto", False
        if abs(val - 40.0) < 1e-6:
            return "auto", True
        return raw, False
    except ValueError:
        return "auto", False


def compute_adaptive_idle_reserve_usd(
    total_portfolio_usd: float,
    config_value: Optional[str] = "auto",
) -> Tuple[float, str]:
    """根据当前总资产自适应计算追保备用金：$180 以下 $0，280U ~$25，1575U ~$39.4，5000U $125，封顶 $250"""
    safe_total = max(0.0, float(total_portfolio_usd or 0.0))
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            manual_val = max(0.0, float(raw))
            return round(manual_val, 2), f"固定备用金 ${manual_val:.2f}"
        except ValueError:
            pass

    if safe_total >= 400.0:
        res_usd = round(max(25.0, min(250.0, safe_total * 0.025)), 2)
    elif safe_total >= 180.0:
        res_usd = round(min(25.0, (safe_total - 140.0) * 0.25), 2)
    else:
        res_usd = 0.0
    return res_usd, f"按总资金自适应 ${res_usd:.2f} (总资产=${safe_total:.0f})"


def compute_waterfill_topup_allocation(
    *,
    cur_stable_usd: float,
    cur_eth_lp_usd: float,
    cur_hl_usd: float,
    deployable_usd: float,
    stable_pct: float,
    hedged_pct: float,
    margin_pct: float,
) -> Dict[str, float]:
    """缺口优先（Waterfill）追加分配：优先把新投入资金补给占比落后的策略腿，无需拆旧 LP 即可自动拉齐比例"""
    safe_deploy = max(0.0, float(deployable_usd or 0.0))
    if safe_deploy <= 0:
        return {"add_stable_usd": 0.0, "add_eth_usd": 0.0, "add_hl_usd": 0.0}

    cur_st = max(0.0, float(cur_stable_usd or 0.0))
    cur_lp = max(0.0, float(cur_eth_lp_usd or 0.0))
    cur_hl = max(0.0, float(cur_hl_usd or 0.0))
    target_total = cur_st + cur_lp + cur_hl + safe_deploy

    def_st = max(0.0, target_total * (stable_pct / 100.0) - cur_st)
    def_lp = max(0.0, target_total * (hedged_pct / 100.0) - cur_lp)
    def_hl = max(0.0, target_total * (margin_pct / 100.0) - cur_hl)
    def_sum = def_st + def_lp + def_hl

    if def_sum <= 1e-6:
        w_st, w_lp, w_hl = stable_pct / 100.0, hedged_pct / 100.0, margin_pct / 100.0
    else:
        w_st, w_lp, w_hl = def_st / def_sum, def_lp / def_sum, def_hl / def_sum

    add_hl = round(safe_deploy * w_hl, 2)
    add_st = round(safe_deploy * w_st, 2)
    add_lp = round(max(0.0, safe_deploy - add_hl - add_st), 2)
    return {
        "add_stable_usd": add_st,
        "add_eth_usd": add_lp,
        "add_hl_usd": add_hl,
    }


def compute_capital_reserves(
    *,
    total_capital_est_usd: float,
    available_usdc_usd: float,
    arb_gas_usd: float,
    is_topup: bool = False,
    auto_gas_topup: bool = True,
    gas_min_usd: float = 5.0,
    gas_target_usd: float = 8.0,
    idle_usdc_reserve_target: float = 40.0,
) -> Dict[str, float]:
    """计算全自动部署或加仓前的【Arbitrum ETH Gas 预留】与【追保备用闲置 USDC 预留】"""
    if total_capital_est_usd >= 500.0:
        reserve_usdc_usd = max(0.0, idle_usdc_reserve_target)
    elif total_capital_est_usd >= 180.0:
        reserve_usdc_usd = round(min(idle_usdc_reserve_target, (total_capital_est_usd - 140.0) * 0.25), 2)
    else:
        reserve_usdc_usd = 0.0

    gas_topup_usd = 0.0
    if auto_gas_topup and arb_gas_usd < gas_min_usd:
        desired_gas = max(0.0, gas_target_usd - arb_gas_usd)
        if desired_gas >= 1.5:
            if is_topup:
                max_spend = max(0.0, available_usdc_usd - reserve_usdc_usd)
                if arb_gas_usd < 2.5 and available_usdc_usd >= 12.0:
                    max_spend = max(max_spend, desired_gas)
            else:
                max_spend = max(0.0, total_capital_est_usd - reserve_usdc_usd - 45.0)
            gas_topup_usd = round(min(desired_gas, max_spend), 2)
            if gas_topup_usd < 1.5:
                gas_topup_usd = 0.0

    base_for_deploy = available_usdc_usd if is_topup else total_capital_est_usd
    deployable_usd = round(max(0.0, base_for_deploy - reserve_usdc_usd - gas_topup_usd), 2)

    return {
        "gas_topup_usd": gas_topup_usd,
        "reserve_usdc_usd": round(reserve_usdc_usd, 2),
        "deployable_usd": deployable_usd,
    }


def compute_idle_sweep_plan(
    *,
    arb_idle_usdc: float,
    arb_idle_usdt: float,
    arb_idle_weth: float,
    eth_mark_px: float,
    idle_usdc_reserve_target: float = 40.0,
    min_sweep_usd: float = 10.0,
    arb_idle_wbtc: float = 0.0,
    btc_mark_px: float = 0.0,
) -> Dict[str, float]:
    """计算钱包内超出追保应急金的零钱闲置余额（仅归集溢出部分进活跃 LP 生息，绝不触碰应急备用金）"""
    surplus_usdc = round(max(0.0, arb_idle_usdc - max(0.0, idle_usdc_reserve_target)), 2)
    surplus_usdt = round(max(0.0, arb_idle_usdt), 2)
    surplus_weth_usd = round(max(0.0, arb_idle_weth * max(0.0, eth_mark_px)), 2)
    surplus_wbtc_usd = round(max(0.0, arb_idle_wbtc * max(0.0, btc_mark_px)), 2)

    eth_lp_sweep_usd = round(surplus_usdc + surplus_weth_usd + surplus_wbtc_usd, 2)
    if eth_lp_sweep_usd < min_sweep_usd:
        surplus_usdc = 0.0
        surplus_weth_usd = 0.0
        surplus_wbtc_usd = 0.0
        eth_lp_sweep_usd = 0.0

    stable_lp_sweep_usd = surplus_usdt if surplus_usdt >= 5.0 else 0.0
    return {
        "sweep_usdc_usd": surplus_usdc,
        "sweep_weth_usd": surplus_weth_usd,
        "sweep_wbtc_usd": surplus_wbtc_usd,
        "sweep_usdt_usd": round(stable_lp_sweep_usd, 2),
        "eth_lp_sweep_usd": eth_lp_sweep_usd,
        "stable_lp_sweep_usd": round(stable_lp_sweep_usd, 2),
    }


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
    notional_leverage: float = 0.0,
    liq_distance_pct: Optional[float] = None,
    price_move_30m_pct: float = 0.0,
    is_reducing_short: bool = False,
    proposed_trade_side: Optional[str] = None,
    last_trade_side: Optional[str] = None,
    pending_hedge_since: Optional[float] = None,
    reversal_window_sec: int = 21600,
    reversal_multiplier: float = 1.45,
    hedge_confirm_sec: int = 180,
    auto_recenter_enabled: bool = True,
    auto_black_swan_enabled: bool = True,
    out_of_range_confirm_sec: int = 600,
    stable_oor_confirm_sec: int = 600,
    recenter_cooldown_sec: int = 3600,
    max_daily_recenters: int = 5,
    cooldown_seconds: int = 300,
    max_daily_trades: int = 36,
    max_price_divergence: float = 0.02,
    extreme_divergence_ratio: float = 0.035,
    extreme_div_confirm_sec: int = 180,
    margin_rescue_ratio: float = 0.68,
    margin_emergency_ratio: float = 0.78,
    shock_freeze_move_pct: float = 0.08,
    price_move_2h_pct: float = 0.0,
    shock_freeze_2h_move_pct: float = 0.12,
    oor_edge_distance_pct: Optional[float] = None,
    oor_hysteresis_pct: float = 0.003,
    oor_direction: Optional[str] = None,
    downside_oor_confirm_sec: Optional[int] = None,
    max_notional_leverage: float = 2.6,
) -> Dict[str, Any]:
    """根据当前持仓、价差、实际杠杆、强平距离、出圈边缘迟滞、下破锁死防磨损与防抵消锁返回全自动保本决策"""

    # 1. 稳定币脱锚跟踪（连续 2 次偏离 >= 1.2% 约 60 秒即触发）
    if stable_present and stable_price > 0 and abs(stable_price - 1.0) >= 0.012:
        next_depeg_streak = severe_depeg_streak + 1
    else:
        next_depeg_streak = 0

    # 2. 极端价差持续脱轨跟踪 (> 3.5%)
    if price_divergence > extreme_divergence_ratio:
        next_severe_div_since = severe_div_since if severe_div_since is not None else now_ts
    else:
        next_severe_div_since = None

    # 3. 超级黑天鹅自动避险判定（最高优先级：保本防爆仓/防脱锚）
    emergency_reason: Optional[str] = None
    safe_lev_cap = max(2.2, float(max_notional_leverage or 2.6))
    if auto_black_swan_enabled:
        if next_depeg_streak >= 2:
            emergency_reason = f"STABLECOIN_DEPEG (USDC/USDT0={stable_price:.4f})"
        elif margin_ratio >= margin_emergency_ratio:
            emergency_reason = f"MARGIN_CRITICAL ({margin_ratio * 100:.1f}% >= {margin_emergency_ratio * 100:.0f}%)"
        elif notional_leverage >= safe_lev_cap:
            emergency_reason = f"LEVERAGE_CRITICAL ({notional_leverage:.2f}x >= {safe_lev_cap:.2f}x)"
        elif liq_distance_pct is not None and liq_distance_pct <= 0.22:
            emergency_reason = f"LIQ_DISTANCE_CRITICAL (强平距离仅 {liq_distance_pct * 100:.1f}%)"
        elif next_severe_div_since is not None and (now_ts - next_severe_div_since) >= extreme_div_confirm_sec:
            emergency_reason = f"EXTREME_DIVERGENCE ({price_divergence * 100:.2f}% 持续超过 {extreme_div_confirm_sec}s)"

    # 4. 出圈边缘迟滞与持续时间跟踪（防止价格在区间边界 ±0.3% 内来回摩擦误触重开）
    oor_hysteresis_hold = False
    if not lp_in_range:
        if oor_edge_distance_pct is not None and oor_edge_distance_pct < oor_hysteresis_pct:
            if out_of_range_since is None:
                next_oor_since = None
                oor_hysteresis_hold = True
            else:
                # 已开始倒计时但又飘回贴边 (<0.15%)，先暂缓触发重开
                next_oor_since = out_of_range_since
                if oor_edge_distance_pct < (oor_hysteresis_pct * 0.5):
                    oor_hysteresis_hold = True
        else:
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
            "anti_whipsaw_hold": False,
            "anti_whipsaw_reason": "",
            "oor_hysteresis_hold": False,
            "pre_recenter_hold": False,
            "downside_lock_hold": False,
            "effective_oor_confirm_sec": out_of_range_confirm_sec,
            "required_threshold_usd": round(effective_threshold_usd, 2),
            "pending_hedge_since": None,
            "shock_hold": False,
            "out_of_range_since": next_oor_since,
            "stable_oor_since": next_stable_oor_since,
            "severe_depeg_streak": next_depeg_streak,
            "severe_div_since": next_severe_div_since,
        }

    # 5. 自动跨链追保（保证金率 >= 68% 或 实际杠杆接近上限 且钱包有 >= 10 USDC）
    rescue_lev_trigger = max(2.0, safe_lev_cap - 0.55)
    rescue_deposit_usdc = 0.0
    if (
        (margin_ratio >= margin_rescue_ratio or notional_leverage >= rescue_lev_trigger)
        and arb_idle_usdc >= 10.0
        and (last_margin_rescue_ts <= 0.0 or (now_ts - last_margin_rescue_ts) >= 300)
    ):
        rescue_deposit_usdc = round(min(max(10.0, arb_idle_usdc * 0.85), max(0.0, arb_idle_usdc - 1.5)), 2)
        if rescue_deposit_usdc < 10.0:
            rescue_deposit_usdc = 0.0

    # 6. 暴涨暴跌剧烈冲击刹车：30分钟振幅 >= 8% 或 2小时振幅 >= 12% 时暂停重开 LP，锁死零无常损失对冲态
    shock_hold = (
        price_move_30m_pct >= shock_freeze_move_pct
        or price_move_2h_pct >= shock_freeze_2h_move_pct
    )

    # 7. 自动重开判断（单边币池下破锁死零 IL 延后重开防割肉磨损；上破空仓 U 本位则快速重开恢复收租）
    is_downside_break = (not lp_in_range) and str(oor_direction or "").upper() == "DOWN"
    effective_oor_confirm_sec = (
        max(out_of_range_confirm_sec, int(downside_oor_confirm_sec))
        if (is_downside_break and downside_oor_confirm_sec is not None and int(downside_oor_confirm_sec) > 0)
        else out_of_range_confirm_sec
    )
    downside_lock_hold = bool(
        is_downside_break
        and next_oor_since is not None
        and (now_ts - next_oor_since) < effective_oor_confirm_sec
        and effective_oor_confirm_sec > out_of_range_confirm_sec
    )

    recenter_cooldown_ok = last_recenter_ts <= 0.0 or (now_ts - last_recenter_ts) >= recenter_cooldown_sec
    recenter_eth = False
    if (
        auto_recenter_enabled
        and not shock_hold
        and not oor_hysteresis_hold
        and next_oor_since is not None
        and (now_ts - next_oor_since) >= effective_oor_confirm_sec
        and price_divergence <= max_price_divergence
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
    ):
        recenter_eth = True

    recenter_stable = False
    if (
        auto_recenter_enabled
        and not shock_hold
        and stable_present
        and next_stable_oor_since is not None
        and (now_ts - next_stable_oor_since) >= stable_oor_confirm_sec
        and 0.994 <= stable_price <= 1.006
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
    ):
        recenter_stable = True

    # 8. 震荡防锯齿缓冲 + 重开前瞻期防抵消锁 + 常规/突发对冲通道
    hedge_action = "NONE"
    anti_whipsaw_hold = False
    anti_whipsaw_reason = ""
    pre_recenter_hold = False
    next_pending_hedge_since: Optional[float] = None

    effective_div_limit = (
        extreme_divergence_ratio
        if is_reducing_short
        else max(max_price_divergence, 0.025 if delta_usd >= lp_val_usd * 0.14 else max_price_divergence)
    )

    is_reversal = bool(
        lp_in_range
        and last_trade_side
        and proposed_trade_side
        and last_trade_side != proposed_trade_side
        and last_trade_ts > 0.0
        and (now_ts - last_trade_ts) < reversal_window_sec
    )
    required_threshold_usd = round(
        effective_threshold_usd * (reversal_multiplier if is_reversal else 1.0), 2
    )
    emergency_delta_trigger = max(effective_threshold_usd * 2.0, lp_val_usd * 0.14)
    is_urgent = delta_usd >= emergency_delta_trigger

    oor_elapsed_sec = (now_ts - next_oor_since) if next_oor_since is not None else 0.0
    oor_remaining_sec = max(0.0, effective_oor_confirm_sec - oor_elapsed_sec) if next_oor_since is not None else float("inf")
    recenter_imminent = bool(
        auto_recenter_enabled
        and not lp_in_range
        and not shock_hold
        and not oor_hysteresis_hold
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
        and next_oor_since is not None
        and oor_elapsed_sec >= 180
        and oor_remaining_sec <= 420
        and margin_ratio < margin_rescue_ratio
        and (liq_distance_pct is None or liq_distance_pct > 0.32)
    )

    oor_defer_cap_usd = max(effective_threshold_usd * 1.45, lp_val_usd * 0.085)
    if not recenter_eth and price_divergence <= effective_div_limit:
        if delta_usd >= required_threshold_usd or is_urgent:
            if recenter_imminent and not is_urgent and delta_usd < oor_defer_cap_usd:
                pre_recenter_hold = True
                anti_whipsaw_hold = True
                anti_whipsaw_reason = (
                    f"即将自动重开新区间（剩 {int(oor_remaining_sec)}s），暂缓小额对冲避免重开时反向平仓双重磨损"
                )
            else:
                next_pending_hedge_since = pending_hedge_since if pending_hedge_since is not None else now_ts
                held_sec = max(0.0, now_ts - next_pending_hedge_since)
                elapsed = float("inf") if last_trade_ts <= 0.0 else (now_ts - last_trade_ts)

                if is_urgent:
                    if elapsed >= 45 and (is_reducing_short or trades_24h_count < (max_daily_trades + 12)):
                        hedge_action = "EMERGENCY_FAST"
                elif held_sec < hedge_confirm_sec and lp_in_range:
                    anti_whipsaw_hold = True
                    anti_whipsaw_reason = f"插针去噪连续确认中 ({int(held_sec)}s/{hedge_confirm_sec}s)"
                elif is_reducing_short:
                    if elapsed >= cooldown_seconds:
                        hedge_action = "NORMAL"
                else:
                    if elapsed >= cooldown_seconds and trades_24h_count < max_daily_trades:
                        hedge_action = "NORMAL"
        elif is_reversal and delta_usd >= effective_threshold_usd:
            anti_whipsaw_hold = True
            anti_whipsaw_reason = f"反向震荡防锯齿缓冲中 (偏差 ${delta_usd:.2f} < 反向门槛 ${required_threshold_usd:.2f})"

    return {
        "emergency_reason": None,
        "rescue_deposit_usdc": rescue_deposit_usdc,
        "recenter_eth": recenter_eth,
        "recenter_stable": recenter_stable,
        "hedge_action": hedge_action,
        "anti_whipsaw_hold": anti_whipsaw_hold,
        "anti_whipsaw_reason": anti_whipsaw_reason,
        "oor_hysteresis_hold": oor_hysteresis_hold,
        "pre_recenter_hold": pre_recenter_hold,
        "downside_lock_hold": downside_lock_hold,
        "effective_oor_confirm_sec": effective_oor_confirm_sec,
        "required_threshold_usd": required_threshold_usd,
        "pending_hedge_since": next_pending_hedge_since,
        "shock_hold": shock_hold,
        "out_of_range_since": next_oor_since,
        "stable_oor_since": next_stable_oor_since,
        "severe_depeg_streak": next_depeg_streak,
        "severe_div_since": next_severe_div_since,
    }


def compute_topup_capital_adjustment(
    *,
    old_init_usd: float,
    pre_total_portfolio_usd: float,
    prev_total_portfolio_usd: float = 0.0,
    pre_arb_usdc: float = 0.0,
    prev_arb_idle_usdc: float = 0.0,
    internal_redeploy_usd: float = 0.0,
    reserve_usdc_usd: float = 40.0,
    actual_gas_spent_usd: float = 0.0,
    had_prev_state: bool = False,
    prev_stable_val_usd: float = 0.0,
    pre_stable_val_usd: float = 0.0,
) -> Dict[str, float]:
    """区分外部真实新入金与内部资金重分配（如撤出旧稳健池 / HL 跨链回流），精准更新 INITIAL_CAPITAL_USD"""
    safe_old_init = max(0.0, float(old_init_usd or 0.0))
    safe_pre_total = max(0.0, float(pre_total_portfolio_usd or 0.0))
    safe_prev_total = max(0.0, float(prev_total_portfolio_usd or 0.0))
    safe_pre_usdc = max(0.0, float(pre_arb_usdc or 0.0))
    safe_prev_usdc = max(0.0, float(prev_arb_idle_usdc or 0.0))
    safe_internal = max(0.0, float(internal_redeploy_usd or 0.0))
    safe_reserve = max(0.0, float(reserve_usdc_usd or 0.0))
    safe_gas = max(0.0, float(actual_gas_spent_usd or 0.0))
    safe_prev_stable = max(0.0, float(prev_stable_val_usd or 0.0))
    safe_pre_stable = max(0.0, float(pre_stable_val_usd or 0.0))

    if safe_old_init <= 0.0:
        new_init = round(max(10.0, safe_pre_total - safe_gas), 2)
        return {
            "gross_external_added_usd": round(safe_pre_total, 2),
            "net_added_usd": new_init,
            "new_init_usd": new_init,
        }

    # 若旧稳健池刚刚在同周期或重启间隙被撤回钱包且尚未写入新状态，剔除该笔内部回收款
    inferred_unwound_stable = safe_prev_stable if (safe_prev_stable > 0.0 and safe_pre_stable <= 1.0) else 0.0
    unwound_credit = max(safe_internal, inferred_unwound_stable)

    if had_prev_state:
        wallet_inflow = max(0.0, (safe_pre_usdc - safe_prev_usdc) - unwound_credit)
        portfolio_inflow = max(0.0, safe_pre_total - safe_prev_total) if safe_prev_total > 0.0 else wallet_inflow

        if wallet_inflow >= 10.0:
            # 若总资产净增明显小于钱包增加额，说明资金来自内部旧池撤出或 HL 提回而非外部新入金
            if safe_prev_total > 0.0 and portfolio_inflow < max(10.0, wallet_inflow * 0.35):
                gross_added = 0.0
            else:
                gross_added = wallet_inflow
        elif portfolio_inflow >= 20.0:
            # 钱包无新增但总资产跳增（例如用户直接向 Hyperliquid 充值 USDC）
            gross_added = portfolio_inflow
        else:
            gross_added = 0.0
    else:
        gross_added = max(0.0, (safe_pre_usdc - safe_reserve) - unwound_credit)
        if gross_added < 10.0:
            gross_added = 0.0

    net_added = round(gross_added - safe_gas, 2)
    new_init = round(max(10.0, safe_old_init + net_added), 2)
    return {
        "gross_external_added_usd": round(gross_added, 2),
        "net_added_usd": net_added,
        "new_init_usd": new_init,
    }


def format_hl_px_value(px: float, sz_decimals: int = 4) -> float:
    """按 Hyperliquid 5 位有效数字与小数精度规则舍入委托价"""
    if px <= 0:
        return 0.0
    if px >= 10000:
        return float(round(float(f"{px:.5g}")))
    sig_px = float(f"{px:.5g}")
    return round(sig_px, max(0, 6 - sz_decimals))


def compute_maker_alo_limit_px(
    *,
    is_buy: bool,
    best_bid: float,
    best_ask: float,
    sz_decimals: int = 4,
    passive_ticks: int = 0,
) -> Optional[float]:
    """根据 L2 盘口最优买卖价计算严格 Post-Only (ALO) 被动挂单价（支持撞单退让 N 个 tick，绝不跨盘成交）"""
    if best_bid <= 0 or best_ask <= 0 or best_ask <= best_bid:
        return None
    decimals = max(0, 6 - sz_decimals)
    # 5 sig figs step approximation around current price
    mag = int(math.floor(math.log10(best_bid))) if best_bid > 0 else 0
    sig_tick = 10 ** (mag - 4)
    tick = max(10 ** (-decimals), sig_tick)
    spread = best_ask - best_bid
    safe_passive = max(0, int(passive_ticks or 0))

    if is_buy:
        if safe_passive > 0:
            candidate = best_bid - (tick * safe_passive)
        else:
            candidate = best_bid + tick if spread >= (tick * 3.0) else best_bid
        limit_px = format_hl_px_value(candidate, sz_decimals)
        if limit_px >= best_ask:
            limit_px = format_hl_px_value(best_bid - (tick * max(1, safe_passive)), sz_decimals)
        return limit_px if 0 < limit_px < best_ask else None

    if safe_passive > 0:
        candidate = best_ask + (tick * safe_passive)
    else:
        candidate = best_ask - tick if spread >= (tick * 3.0) else best_ask
    limit_px = format_hl_px_value(candidate, sz_decimals)
    if limit_px <= best_bid:
        limit_px = format_hl_px_value(best_ask + (tick * max(1, safe_passive)), sz_decimals)
    return limit_px if limit_px > best_bid else None


def summarize_hl_funding_entries(
    entries: List[Dict[str, Any]],
    *,
    now_ms: Optional[int] = None,
    coin: str = "ETH",
) -> Dict[str, Any]:
    """汇总 Hyperliquid userFunding 账户实收/实付资金费率现金流（+收入 / -支出）"""
    ref_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    cutoff_24h = ref_ms - 86_400_000
    total_24h_usd = 0.0
    total_window_usd = 0.0
    count_24h = 0

    for item in entries or []:
        if not isinstance(item, dict):
            continue
        delta = item.get("delta") if isinstance(item.get("delta"), dict) else item
        item_coin = str(delta.get("coin") or coin).upper()
        if coin and item_coin != coin.upper():
            continue
        try:
            usdc_amt = float(delta.get("usdc", 0.0) or 0.0)
            ts_ms = int(item.get("time", ref_ms))
        except (TypeError, ValueError):
            continue
        total_window_usd += usdc_amt
        if ts_ms >= cutoff_24h:
            total_24h_usd += usdc_amt
            count_24h += 1

    return {
        "funding_24h_usd": round(total_24h_usd, 4),
        "funding_window_usd": round(total_window_usd, 4),
        "funding_events_24h": count_24h,
    }


def parse_hl_order_fill_delta(
    st_info: Optional[Dict[str, Any]],
    *,
    remaining_sz: float,
    default_px: float,
) -> Tuple[float, float]:
    """安全解析 Hyperliquid orderStatus 响应：若查询失败或缺少有效字段，绝不把 sz 缺省 0 误判为全成"""
    if not isinstance(st_info, dict):
        return 0.0, default_px
    order_wrap = st_info.get("order")
    if not isinstance(order_wrap, dict):
        return 0.0, default_px
    ord_body = order_wrap.get("order")
    ord_status_str = str(order_wrap.get("status") or "").lower()

    if isinstance(ord_body, dict) and ("sz" in ord_body) and ("origSz" in ord_body):
        try:
            orig_sz_q = float(ord_body["origSz"])
            rem_sz_q = float(ord_body["sz"])
            filled_delta = round(max(0.0, min(float(remaining_sz), orig_sz_q - rem_sz_q)), 8)
            avg_px_q = float(ord_body.get("limitPx") or default_px)
            return filled_delta, avg_px_q
        except (TypeError, ValueError):
            pass

    if ord_status_str == "filled":
        avg_px_q = default_px
        if isinstance(ord_body, dict) and ord_body.get("limitPx"):
            try:
                avg_px_q = float(ord_body["limitPx"])
            except (TypeError, ValueError):
                avg_px_q = default_px
        return max(0.0, float(remaining_sz)), avg_px_q

    return 0.0, default_px


def should_tighten_inrange_band(
    *,
    lp_in_range: bool,
    cur_width_pct: Optional[float],
    target_width_pct: Optional[float],
    annual_vol_pct: float = 0.0,
    since_last_recenter_sec: float = 0.0,
    min_settle_sec: float = 21600.0,
    min_width_ratio: float = 1.65,
) -> bool:
    """仅当旧区间显著宽于当前目标 (>=1.65x)、已稳定运行 >=6h 且当前非高波动 (<75%) 时才允许主动收窄"""
    if not lp_in_range or cur_width_pct is None or target_width_pct is None:
        return False
    if cur_width_pct <= 0 or target_width_pct <= 0:
        return False
    if float(annual_vol_pct or 0.0) >= 75.0:
        return False
    if float(since_last_recenter_sec or 0.0) < float(min_settle_sec):
        return False
    return float(cur_width_pct) >= float(target_width_pct) * float(min_width_ratio)


def compute_hl_combined_equity(
    user_state: Optional[Dict[str, Any]],
    spot_state: Optional[Dict[str, Any]] = None,
    abstraction: Optional[str] = None,
) -> Dict[str, Any]:
    """统一计算 Hyperliquid 账户总净值、占保率与可提现余额，防止 Unified Account 双重计入 Perp 净值"""
    us = user_state if isinstance(user_state, dict) else {}
    ss = spot_state if isinstance(spot_state, dict) else {}
    margin_summary = us.get("marginSummary") if isinstance(us.get("marginSummary"), dict) else {}

    perp_val = max(0.0, float(margin_summary.get("accountValue", 0.0) or 0.0))
    margin_used = max(0.0, float(margin_summary.get("totalMarginUsed", 0.0) or 0.0))
    perp_withdrawable = max(0.0, float(us.get("withdrawable", 0.0) or 0.0))

    spot_usdc = 0.0
    spot_hold = 0.0
    for b in ss.get("balances") or []:
        if isinstance(b, dict) and b.get("coin") == "USDC":
            try:
                spot_usdc += max(0.0, float(b.get("total", 0.0) or 0.0))
                spot_hold += max(0.0, float(b.get("hold", 0.0) or 0.0))
            except (TypeError, ValueError):
                continue

    abs_mode = str(abstraction or "").strip()
    if abs_mode in {"unifiedAccount", "portfolioMargin"}:
        is_unified = True
    elif abs_mode in {"disabled", "default", "dexAbstraction"}:
        is_unified = False
    else:
        has_unified_field = "tokenToAvailableAfterMaintenance" in ss
        inferred_unified_hold = (
            perp_withdrawable <= 0.0
            and perp_val > 0.0
            and spot_hold > 0.0
            and spot_usdc >= perp_val
        )
        is_unified = bool(has_unified_field or inferred_unified_hold)

    if is_unified:
        # Unified Account 下 spotClearinghouseState.USDC.total 已包含 Perp 保证金与浮盈亏，不可与 perp_val 重复累加
        total_account_val = max(spot_usdc, perp_val)
        margin_ratio = (margin_used / total_account_val) if total_account_val > 0 else 0.0
        locked_margin = max(spot_hold, margin_used)
        withdrawable = max(perp_withdrawable, max(0.0, spot_usdc - locked_margin))
    else:
        total_account_val = perp_val + spot_usdc
        margin_base = perp_val if perp_val > 0 else total_account_val
        margin_ratio = (margin_used / margin_base) if margin_base > 0 else 0.0
        withdrawable = perp_withdrawable + max(0.0, spot_usdc - spot_hold)

    return {
        "is_unified": is_unified,
        "abstraction": abs_mode or ("unifiedAccount" if is_unified else "default"),
        "perp_val": round(perp_val, 6),
        "spot_usdc": round(spot_usdc, 6),
        "spot_hold": round(spot_hold, 6),
        "account_val": round(total_account_val, 6),
        "margin_used": round(margin_used, 6),
        "margin_ratio": margin_ratio,
        "withdrawable": round(withdrawable, 6),
    }


def compute_lp_hedge_margin_metrics(
    *,
    margin_base: float,
    total_margin_used: float,
    asset_positions: Optional[List[Dict[str, Any]]] = None,
    hedge_coins: Tuple[str, ...] = ("ETH",),
    lp_notional_usd: float = 0.0,
) -> Dict[str, float]:
    """剔除独立逐仓仓位（如 20% 杠铃趋势突破腿）占用的保证金，真实核算现金牛全仓 LP 对冲保证金率与真实杠杆"""
    safe_base = max(0.0, float(margin_base or 0.0))
    safe_total_margin = max(0.0, float(total_margin_used or 0.0))
    safe_lp_notional = max(0.0, float(lp_notional_usd or 0.0))
    hedge_set = {str(c or "").strip().upper() for c in (hedge_coins or ()) if str(c or "").strip()}

    isolated_margin_used = 0.0
    for item in asset_positions or []:
        if not isinstance(item, dict):
            continue
        pos = item.get("position") if isinstance(item.get("position"), dict) else item
        coin = str(pos.get("coin") or "").strip().upper()
        if not coin or coin in hedge_set:
            continue
        lev_info = pos.get("leverage") if isinstance(pos.get("leverage"), dict) else {}
        lev_type = str(lev_info.get("type") or pos.get("lev_type") or "").strip().lower()
        if lev_type != "isolated":
            continue
        try:
            m_used = max(0.0, float(pos.get("marginUsed", pos.get("margin_used", 0.0)) or 0.0))
        except (TypeError, ValueError):
            m_used = 0.0
        if m_used > 0.0:
            isolated_margin_used += m_used

    isolated_margin_used = min(isolated_margin_used, safe_total_margin)
    lp_margin_used = max(0.0, safe_total_margin - isolated_margin_used)
    lp_account_val = max(0.0, safe_base - isolated_margin_used)

    total_margin_ratio = (safe_total_margin / safe_base) if safe_base > 0 else 0.0
    if lp_account_val > 0.0:
        lp_margin_ratio = lp_margin_used / lp_account_val
        lp_notional_leverage = safe_lp_notional / lp_account_val
    else:
        lp_margin_ratio = 1.0 if lp_margin_used > 1e-6 else 0.0
        lp_notional_leverage = 99.0 if safe_lp_notional > 1e-6 else 0.0

    return {
        "isolated_margin_used": round(isolated_margin_used, 6),
        "lp_account_val": round(lp_account_val, 6),
        "lp_margin_used": round(lp_margin_used, 6),
        "lp_margin_ratio": lp_margin_ratio,
        "total_margin_ratio": total_margin_ratio,
        "lp_notional_leverage": lp_notional_leverage,
    }





