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


def compute_adaptive_eth_range_from_candles(
    candles: List[Dict[str, Any]], config_value: str = "auto", profile: str = "turbo"
) -> Tuple[float, str]:
    """根据配置或近期 7 日 4h K 线波动率自动计算 ETH LP 单边区间宽度"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            val = float(raw)
            if val > 1.0:
                val = val / 100.0
            clamped = max(0.03, min(0.35, val))
            return clamped, f"固定配置 ±{round(clamped * 100, 1):g}%"
        except ValueError:
            pass

    prof = (profile or "turbo").strip().lower()
    if prof == "conservative":
        calm_w, normal_w, wide_w, prof_tag = 0.12, 0.15, 0.20, "保守"
    elif prof == "yield":
        calm_w, normal_w, wide_w, prof_tag = 0.06, 0.09, 0.14, "均衡增效"
    else:
        calm_w, normal_w, wide_w, prof_tag = 0.05, 0.06, 0.07, "极速集中"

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


def fetch_adaptive_eth_range_pct(config_value: str = "auto", profile: str = "turbo") -> Tuple[float, str]:
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        return compute_adaptive_eth_range_from_candles([], config_value, profile=profile)

    prof = (profile or "turbo").strip().lower()
    fallback_w = 0.15 if prof == "conservative" else (0.09 if prof == "yield" else 0.06)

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
                return compute_adaptive_eth_range_from_candles(candles, "auto", profile=prof)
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
            pct, reason = compute_adaptive_eth_range_from_candles(candles, "auto", profile=prof)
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
            pct, reason = compute_adaptive_eth_range_from_candles(candles, "auto", profile=prof)
            return pct, f"{reason} [OKX备用]"
    except Exception as e:
        logger.warning(f"OKX 备用 K 线获取失败，回退默认 ±{round(fallback_w * 100, 1):g}%: {e}")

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
) -> Tuple[float, str]:
    """根据当前总资产、ETH LP 规模、区间宽窄 (Gamma 灵敏度) 与近 24h 调仓频率自适应计算防磨损对冲阈值"""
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

    # 基础规模项 + 震荡防锯齿 LP 比例项：
    # - 标准 ±11% 宽区间时：8.5% LP（防中幅震荡高抛低吸磨损）
    # - 收窄到 ±5%~±7% 集中区间时：LP Gamma 变陡，按宽度反比平滑抬升目标比例至 13.4%~15.5%，过滤 1%~2% 毛刺震荡
    # - 若近 24h 震荡调仓仍偏多 (>=6 次)：进一步施加防磨损阻尼（最高 17% LP）
    lp_pct_ratio = 0.085
    if lp_range_width_pct is not None and lp_range_width_pct > 0:
        clamped_w = max(0.035, min(0.25, float(lp_range_width_pct)))
        lp_pct_ratio = max(0.065, min(0.155, 0.085 * (0.11 / clamped_w)))

    damping = 1.0
    if trades_24h >= 6:
        damping = 1.0 + min(0.35, (trades_24h - 5) * 0.05)

    base_auto = max(10.5 + safe_total * 0.015, safe_lp * lp_pct_ratio * damping)
    if safe_lp > 0:
        lp_cap = max(11.0, safe_lp * 0.17)
        effective = round(max(11.0, min(base_auto, lp_cap)), 2)
    else:
        effective = round(max(11.0, base_auto), 2)

    width_tag = f", 区间±{lp_range_width_pct * 100:.1f}%" if lp_range_width_pct and lp_range_width_pct > 0 else ""
    damp_tag = f", 震荡阻尼×{damping:.2f}" if damping > 1.0 else ""
    return effective, f"防锯齿自适应 ${effective:.2f} (总资产=${safe_total:.0f}, ETH池=${safe_lp:.0f}{width_tag}{damp_tag})"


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
) -> Tuple[int, str]:
    """根据当前分配比例（ETH LP/HL 保证金占比）与真实杠杆自适应选择 HL 全仓上限（不改变强平价，仅防占保率误报）"""
    raw = (config_value or "auto").strip().lower()
    if raw and raw != "auto":
        try:
            val = max(2, min(5, int(round(float(raw)))))
            return val, f"固定 {val}x 全仓"
        except ValueError:
            pass

    worst_case_lev = float(hedged_pct) / max(1.0, float(margin_pct))
    peak_lev = max(float(notional_leverage or 0.0), worst_case_lev * 0.72)

    if peak_lev >= 2.05 or float(notional_leverage or 0.0) >= 1.95:
        return 5, f"比例/杠杆自适应 5x 全仓 (预期峰值杠杆 {peak_lev:.2f}x，释放占保避免误报警)"
    if peak_lev >= 1.60 or float(notional_leverage or 0.0) >= 1.65:
        return 4, f"比例/杠杆自适应 4x 全仓 (预期峰值杠杆 {peak_lev:.2f}x)"
    return 3, f"标准稳健 3x 全仓 (预期峰值杠杆 {peak_lev:.2f}x)"


def resolve_alloc_pcts_config(
    raw_stable: Optional[str],
    raw_hedged_lp: Optional[str],
    raw_hl_margin: Optional[str],
) -> Tuple[float, float, float, bool]:
    """标准化资金分配比例：将空值或含稳健池的旧版默认 (10/65/25、10/60/30) 自动升级为集中高收益配比 (0/68/32)"""
    def _parse(val: Optional[str], default: float) -> float:
        s = (val or "").strip()
        if not s:
            return default
        try:
            return float(s)
        except ValueError:
            return default

    st = _parse(raw_stable, DEFAULT_ALLOC_PCTS[0])
    lp = _parse(raw_hedged_lp, DEFAULT_ALLOC_PCTS[1])
    hl = _parse(raw_hl_margin, DEFAULT_ALLOC_PCTS[2])

    is_legacy_tight = abs(st - 10.0) < 1e-6 and abs(lp - 65.0) < 1e-6 and abs(hl - 25.0) < 1e-6
    is_legacy_stable = abs(st - 10.0) < 1e-6 and abs(lp - 60.0) < 1e-6 and abs(hl - 30.0) < 1e-6
    if is_legacy_tight or is_legacy_stable:
        return DEFAULT_ALLOC_PCTS[0], DEFAULT_ALLOC_PCTS[1], DEFAULT_ALLOC_PCTS[2], True

    return st, lp, hl, False


def validate_and_balance_alloc_pcts(
    stable_pct: float,
    hedged_pct: float,
    margin_pct: float,
) -> Tuple[float, float, float, Optional[str]]:
    """校验用户修改后的策略比例：归一化到 100%，并确保 HL 保证金足以承受极端单边下行而不触发爆仓保护"""
    st = max(0.0, float(stable_pct or 0.0))
    lp = max(0.0, float(hedged_pct or 0.0))
    hl = max(0.0, float(margin_pct or 0.0))
    total = st + lp + hl
    if total <= 0:
        return 0.0, 68.0, 32.0, "分配比例无效（总和为 0），已自动恢复集中高收益默认 0/68/32"

    notes: List[str] = []
    if abs(total - 100.0) > 0.1:
        st = round(st / total * 100.0, 1)
        lp = round(lp / total * 100.0, 1)
        hl = round(100.0 - st - lp, 1)
        notes.append(f"原比例总和≠100%，已等比归一化为 {st:g}/{lp:g}/{hl:g}")

    if lp > 0:
        # 防止最坏情况下 LP 100% 转成 ETH 时 HL 真实杠杆突破 2.3x 接近黑天鹅强平保护线 (2.6x)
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
) -> Dict[str, float]:
    """计算钱包内超出 $40 追保应急金的零钱闲置余额（仅归集溢出部分进活跃 LP 生息，绝不触碰 $40 备用金）"""
    surplus_usdc = round(max(0.0, arb_idle_usdc - max(0.0, idle_usdc_reserve_target)), 2)
    surplus_usdt = round(max(0.0, arb_idle_usdt), 2)
    surplus_weth_usd = round(max(0.0, arb_idle_weth * max(0.0, eth_mark_px)), 2)

    eth_lp_sweep_usd = round(surplus_usdc + surplus_weth_usd, 2)
    if eth_lp_sweep_usd < min_sweep_usd:
        surplus_usdc = 0.0
        surplus_weth_usd = 0.0
        eth_lp_sweep_usd = 0.0

    stable_lp_sweep_usd = surplus_usdt if surplus_usdt >= 5.0 else 0.0
    return {
        "sweep_usdc_usd": surplus_usdc,
        "sweep_weth_usd": surplus_weth_usd,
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
    reversal_window_sec: int = 14400,
    reversal_multiplier: float = 1.35,
    hedge_confirm_sec: int = 90,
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
) -> Dict[str, Any]:
    """根据当前持仓、价差、实际杠杆、强平距离、短时剧烈波动与防锯齿缓冲返回全自动保本决策"""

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
    if auto_black_swan_enabled:
        if next_depeg_streak >= 2:
            emergency_reason = f"STABLECOIN_DEPEG (USDC/USDT0={stable_price:.4f})"
        elif margin_ratio >= margin_emergency_ratio:
            emergency_reason = f"MARGIN_CRITICAL ({margin_ratio * 100:.1f}% >= {margin_emergency_ratio * 100:.0f}%)"
        elif notional_leverage >= 2.6:
            emergency_reason = f"LEVERAGE_CRITICAL ({notional_leverage:.2f}x >= 2.60x)"
        elif liq_distance_pct is not None and liq_distance_pct <= 0.22:
            emergency_reason = f"LIQ_DISTANCE_CRITICAL (强平距离仅 {liq_distance_pct * 100:.1f}%)"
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
            "anti_whipsaw_hold": False,
            "anti_whipsaw_reason": "",
            "required_threshold_usd": round(effective_threshold_usd, 2),
            "pending_hedge_since": None,
            "shock_hold": False,
            "out_of_range_since": next_oor_since,
            "stable_oor_since": next_stable_oor_since,
            "severe_depeg_streak": next_depeg_streak,
            "severe_div_since": next_severe_div_since,
        }

    # 5. 自动跨链追保（保证金率 >= 68% 或 实际杠杆 >= 2.0x 且钱包有 >= 10 USDC）
    rescue_deposit_usdc = 0.0
    if (
        (margin_ratio >= margin_rescue_ratio or notional_leverage >= 2.0)
        and arb_idle_usdc >= 10.0
        and (last_margin_rescue_ts <= 0.0 or (now_ts - last_margin_rescue_ts) >= 300)
    ):
        rescue_deposit_usdc = round(min(max(10.0, arb_idle_usdc * 0.85), max(0.0, arb_idle_usdc - 1.5)), 2)
        if rescue_deposit_usdc < 10.0:
            rescue_deposit_usdc = 0.0

    # 6. 暴涨暴跌剧烈冲击刹车：30分钟内剧烈波动 >= 8% 时暂停重开 LP，锁死零无常损失对冲态
    shock_hold = price_move_30m_pct >= shock_freeze_move_pct

    # 7. 自动重开判断（ETH 池 & 稳定币池）
    recenter_cooldown_ok = last_recenter_ts <= 0.0 or (now_ts - last_recenter_ts) >= recenter_cooldown_sec
    recenter_eth = False
    if (
        auto_recenter_enabled
        and not shock_hold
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
        and not shock_hold
        and stable_present
        and next_stable_oor_since is not None
        and (now_ts - next_stable_oor_since) >= stable_oor_confirm_sec
        and 0.994 <= stable_price <= 1.006
        and recenter_cooldown_ok
        and recenter_count_24h < max_daily_recenters
    ):
        recenter_stable = True

    # 8. 震荡防锯齿缓冲 + 常规对冲 vs 突发大偏差快速通道
    # - 区间内反向对冲（刚买完又跌、或刚卖空又反弹）在 4 小时内自动抬高 1.35x 阈值抑制高抛低吸磨损
    # - 常规温和偏差需连续确认 >= hedge_confirm_sec (90秒 ≈ 3次巡检) 才下单，自动过滤瞬时插针毛刺
    # - 真实单边急涨急跌大偏差 (>= max(2.0*th, 14% LP)) 或出圈清仓：直接绕过迟滞与确认缓冲走 45s 快速通道
    hedge_action = "NONE"
    anti_whipsaw_hold = False
    anti_whipsaw_reason = ""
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

    if not recenter_eth and price_divergence <= effective_div_limit:
        if delta_usd >= required_threshold_usd or is_urgent:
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

