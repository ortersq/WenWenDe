# -*- coding: utf-8 -*-
"""
24 小时 Delta 中性对冲守护机器人 (bot.py)
支持【单私钥统一模式】（只填 ARBITRUM_PRIVATE_KEY 也可自动运行）与【分离 API 代理私钥模式】
核心功能：
  1. 每 30 秒精确读取 Uniswap V3 LP (ETH/USDC 与 USDC/USDT) 链上持仓量与累计待领手续费
  2. 对比 Hyperliquid 实时 ETH 永续空单仓位，偏差 >= 自适应阈值时自动纠偏对冲
  3. 出圈保护：
     - 向上涨破区间：LP 已 100% 变现为 USDC，自动全平空单锁定利润
     - 向下跌破区间：LP 变成 100% ETH，保持空单 1:1 匹配防止裸多暴跌风险！
  4. 多重熔断：双预言机价差 > 1.5% 暂停、日内最多调仓 10 次、冷却 300 秒、保证金率 > 65% 告警
  5. --recenter 模式：全自动撤出旧 LP + 收手续费 + 按新市价重开 ±10% LP + 对齐空单
  6. 实时核算组合总净值与净盈亏并写入 bot_state.json 供监控面板读取
"""

import os
import sys
import json
import time
import shutil
import subprocess
import logging
import requests
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Dict, Any, Optional, List, Tuple
from dotenv import load_dotenv

import eth_account
from web3 import Web3
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants

from univ3_helpers import (
    ARB_CHAIN_ID,
    ARB_WBTC,
    ARB_WETH,
    ARB_USDC,
    ARB_USDT,
    build_resilient_arbitrum_web3,
    get_erc20_balance,
    deposit_usdc_to_hyperliquid,
    ensure_arbitrum_gas_eth,
    get_pool_state,
    compute_ticks_for_range,
    compute_ticks_for_asymmetric_range,
    compute_optimal_token0_value_fraction,
    swap_exact_input_single,
    mint_v3_position,
    get_uniswap_position_details,
    close_and_collect_position,
    compound_v3_position_fees,
    sweep_idle_surplus_to_lp,
    extract_lp_pool_metrics,
    extract_hl_market_ctx_map,
    update_env_file,
    write_state_atomic,
    get_hl_combined_account_state,
)
from risk_engine import (
    get_lp_pool_spec,
    fetch_adaptive_eth_range_pct,
    fetch_adaptive_eth_range_bounds,
    evaluate_recenter_economics,
    evaluate_autonomous_risk,
    compute_idle_sweep_plan,
    resolve_rebalance_threshold_config,
    compute_adaptive_rebalance_threshold,
    resolve_hl_cross_leverage,
    compute_adaptive_hl_cross_leverage,
    resolve_alloc_pcts_config,
    validate_and_balance_alloc_pcts,
    resolve_idle_reserve_config,
    compute_adaptive_idle_reserve_usd,
    resolve_auto_compound_min_config,
    format_hl_px_value,
    compute_maker_alo_limit_px,
    summarize_hl_funding_entries,
    parse_hl_order_fill_delta,
    should_tighten_inrange_band,
    compute_lp_hedge_margin_metrics,
)
from barbell_engine import (
    compute_barbell_capital_split,
    compute_barbell_indicators,
    evaluate_barbell_signal,
    fetch_barbell_candles_with_fallback,
    normalize_barbell_coin,
    round_barbell_sz,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("AutonomousHedgedLPBot")

load_dotenv()


def _is_placeholder(val: str) -> bool:
    v = val.strip()
    return not v or "您的" in v or "请填入" in v or "example" in v.lower()


def send_tg(msg: str) -> None:
    token = os.getenv("TG_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TG_CHAT_ID", "").strip()
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception as e:
        logger.warning(f"Telegram 发送失败: {e}")


def round_sz(sz: float, sz_decimals: int) -> float:
    d = Decimal(str(abs(sz))).quantize(Decimal(10) ** (-sz_decimals), rounding=ROUND_DOWN)
    return float(d)


def format_hl_px(px: float, sz_decimals: int) -> float:
    return format_hl_px_value(px, sz_decimals)


def _mask_rpc_url(url: str) -> str:
    if not url:
        return ""
    if "://" in url:
        scheme, rest = url.split("://", 1)
        host = rest.split("/", 1)[0]
        return f"{scheme}://{host}"
    return url.split("/", 1)[0]


def append_bot_event(event: Dict[str, Any], path: str = "bot_events.jsonl") -> None:
    try:
        payload = {"ts": int(time.time() * 1000), **event}
        with open(path, "a", encoding="utf-8") as ef:
            ef.write(json.dumps(payload, ensure_ascii=False) + "\n")
        if os.path.getsize(path) > 600_000:
            with open(path, "r", encoding="utf-8") as rf:
                rows = rf.readlines()
            if len(rows) > 2500:
                with open(path, "w", encoding="utf-8") as wf:
                    wf.writelines(rows[-1500:])
    except Exception as evt_err:
        logger.debug(f"写入 {path} 忽略非致命异常: {evt_err}")


class AutonomousHedgedLPBot:
    def __init__(self) -> None:
        self._env_mtime: float = 0.0
        self.reload_config_from_env(force=True)

        rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc").strip()
        self.w3, self.active_rpc_url, self.rpc_candidates = build_resilient_arbitrum_web3(
            primary_url=rpc_url, timeout=15
        )
        logger.info(
            f"🌐 已连接 Arbitrum One RPC: {_mask_rpc_url(self.active_rpc_url)} (可用备用节点池 {len(self.rpc_candidates)} 个)"
        )

        self.arb_priv_key = os.getenv("ARBITRUM_PRIVATE_KEY", "").strip()
        self.arb_account = eth_account.Account.from_key(self.arb_priv_key) if not _is_placeholder(self.arb_priv_key) else None

        hl_main_raw = os.getenv("HL_MAIN_ADDRESS", "").strip()
        hl_agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()

        if _is_placeholder(hl_main_raw):
            if not self.arb_account:
                raise RuntimeError("请在 .env 中填写 ARBITRUM_PRIVATE_KEY 或 HL_MAIN_ADDRESS")
            self.hl_main_addr = self.arb_account.address
            logger.info(f"ℹ️ HL_MAIN_ADDRESS 未单独指定，自动使用 Arbitrum 钱包地址: {self.hl_main_addr}")
        else:
            self.hl_main_addr = Web3.to_checksum_address(hl_main_raw)

        self.info = Info(constants.MAINNET_API_URL, skip_ws=True)

        if _is_placeholder(hl_agent_key):
            if not self.arb_account or self.hl_main_addr.lower() != self.arb_account.address.lower():
                raise RuntimeError("分离钱包模式下请在 .env 中填写 HL_AGENT_PRIVATE_KEY")
            self.exchange = Exchange(self.arb_account, constants.MAINNET_API_URL)
            logger.info("ℹ️ HL_AGENT_PRIVATE_KEY 未单独指定，使用统一主私钥执行 Hyperliquid 对冲下单")
        else:
            agent_account = eth_account.Account.from_key(hl_agent_key)
            self.exchange = Exchange(agent_account, constants.MAINNET_API_URL, account_address=self.hl_main_addr)

        self.eth_sz_decimals = 4
        self.coin_sz_decimals: Dict[str, int] = {"ETH": 4, "BTC": 5}
        for attempt in range(2):
            try:
                meta = self.info.meta()
                for sym, fallback_dec in (("ETH", 4), ("BTC", 5)):
                    dec = int(next((a["szDecimals"] for a in meta["universe"] if a["name"] == sym), fallback_dec))
                    self.coin_sz_decimals[sym] = dec
                self.eth_sz_decimals = self.coin_sz_decimals["ETH"]
                break
            except Exception as e:
                logger.warning(f"Hyperliquid 初始化读取 meta 第 {attempt + 1} 次失败，回退安全精度: {e}")
                if attempt == 0:
                    time.sleep(1.0)

        self.last_trade_ts = 0.0
        self.last_trade_side: Optional[str] = None
        self.pending_hedge_since: Optional[float] = None
        self.trade_timestamps_24h = []
        self.was_in_range = True
        self.last_heartbeat_date = ""
        self.last_alert_ts: Dict[str, float] = {}

        # 自动风控状态追踪器
        self.price_history: List[Tuple[float, float]] = []
        self.out_of_range_since: Optional[float] = None
        self.stable_oor_since: Optional[float] = None
        self.severe_depeg_streak: int = 0
        self.severe_div_since: Optional[float] = None
        self.last_recenter_ts: float = 0.0
        self.started_at_ts: float = time.time()
        self.recenter_timestamps_24h = []
        self.last_margin_rescue_ts: float = 0.0
        self.last_gas_topup_ts: float = 0.0
        self.last_eth_compound_ts: float = 0.0
        self.last_stable_compound_ts: float = 0.0
        self.last_sweep_ts: float = 0.0
        self.last_auto_topup_ts: float = 0.0
        self.pending_internal_redeploy_usd: float = 0.0
        self.last_history_append_ts: float = 0.0
        self.emergency_halted: bool = False
        self._hl_lev_synced: bool = False
        self._hl_lev_sync_ts: float = 0.0
        self._cached_target_range_pct: Optional[float] = None
        self._cached_target_range_bounds: Optional[Dict[str, Any]] = None
        self._cached_target_range_ts: float = 0.0
        self._cached_target_range_reason: str = ""
        self._last_user_funding_fetch_ts: float = 0.0
        self._last_user_funding_filter: Optional[str] = None
        self._cached_funding_24h_usd: Optional[float] = None
        self.funding_samples_24h: List[Tuple[float, float]] = []
        self.hl_order_exec_24h: List[Tuple[float, str, float]] = []

        # 高收益杠铃进攻腿状态追踪器（支持跨重启断点恢复止损线与冷却期）
        self.barbell_stop_px: float = 0.0
        self.barbell_peak_px: float = 0.0
        self.barbell_trough_px: float = 0.0
        self.barbell_cooldown_until_ts: float = 0.0
        self.barbell_last_action: str = "IDLE"
        self.barbell_last_reason: str = ""
        self._cached_barbell_indicators: Dict[str, Any] = {"ready": False}
        self._cached_barbell_ind_ts: float = 0.0
        self._cached_barbell_coin: str = ""
        self._barbell_lev_synced: bool = False
        self._barbell_lev_sync_ts: float = 0.0
        try:
            if os.path.exists("bot_state.json"):
                with open("bot_state.json", "r", encoding="utf-8") as bf:
                    prev_st = json.load(bf)
                    bb = prev_st.get("barbell") if isinstance(prev_st, dict) else None
                    if isinstance(bb, dict) and normalize_barbell_coin(str(bb.get("coin") or "")) == self.barbell_coin:
                        self.barbell_stop_px = float(bb.get("stop_px") or 0.0)
                        self.barbell_peak_px = float(bb.get("peak_px") or 0.0)
                        self.barbell_trough_px = float(bb.get("trough_px") or 0.0)
                        self.barbell_cooldown_until_ts = float(bb.get("cooldown_until_ts") or 0.0)
        except Exception:
            pass

    def _rotate_rpc_if_needed(self, err: Exception) -> bool:
        err_l = str(err).lower()
        transient_tokens = (
            "timeout", "timed out", "403", "429", "500", "502", "503", "504",
            "520", "521", "522", "524", "connection", "remote", "ssl", "reset",
            "eof", "json", "rate limit", "too many", "unavailable", "bad gateway", "gateway",
        )
        if not any(tok in err_l for tok in transient_tokens):
            return False
        try:
            new_w3, new_url, candidates = build_resilient_arbitrum_web3(
                primary_url=os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc").strip(),
                timeout=15,
                exclude_url=self.active_rpc_url,
            )
            self.w3 = new_w3
            self.active_rpc_url = new_url
            self.rpc_candidates = candidates
            logger.warning(f"🔁 主 RPC 异常 ({err_l[:80]})，已自动切换至备用 Arbitrum RPC: {_mask_rpc_url(new_url)}")
            return True
        except Exception as rot_err:
            logger.warning(f"⚠️ 尝试切换 Arbitrum 备用 RPC 失败: {rot_err}")
            return False

    def reload_config_from_env(self, force: bool = False) -> bool:
        """热加载 .env：用户在运行中途修改本金基准、策略比例或风控模式后无需手动重启，下轮巡检即自动生效"""
        env_exists = os.path.exists(".env")
        cur_mtime = os.path.getmtime(".env") if env_exists else 0.0
        if not force and cur_mtime <= self._env_mtime:
            return False

        load_dotenv(override=True)
        prev_alloc = (
            getattr(self, "alloc_stable_pct", None),
            getattr(self, "alloc_hedged_pct", None),
            getattr(self, "alloc_hl_margin_pct", None),
        )
        prev_init = getattr(self, "initial_capital_usd", None)
        prev_pool = getattr(self, "lp_pool_pair", None)
        prev_eff = getattr(self, "lp_capital_efficiency", None)
        prev_barbell_cfg = (
            getattr(self, "barbell_enabled", None),
            getattr(self, "barbell_alloc_pct", None),
            getattr(self, "barbell_coin", None),
            getattr(self, "barbell_leverage", None),
        )

        self.dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
        self.poll_interval = int(os.getenv("POLL_INTERVAL_SECONDS", "30"))
        self.eth_usdc_nft_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")
        self.stable_nft_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")

        raw_pool = (os.getenv("LP_POOL_PAIR", "ETH_USDC").strip() or "ETH_USDC").upper()
        self.lp_pool_spec = get_lp_pool_spec(raw_pool)
        self.lp_pool_pair = str(self.lp_pool_spec["pair_id"])
        raw_eff = (os.getenv("LP_CAPITAL_EFFICIENCY", "standard").strip() or "standard").lower()
        self.lp_capital_efficiency = "high" if raw_eff == "high" else "standard"
        self.down_oor_confirm_sec = max(600, int(float(os.getenv("DOWN_OOR_CONFIRM_SECONDS", "7200") or "7200")))

        self.barbell_enabled = os.getenv("BARBELL_ENABLED", "false").lower() == "true"
        self.barbell_alloc_pct = max(5.0, min(35.0, float(os.getenv("BARBELL_ALLOC_PCT", "20") or "20")))
        self.barbell_coin = normalize_barbell_coin(os.getenv("BARBELL_COIN", "SOL"))
        self.barbell_leverage = max(2, min(8, int(float(os.getenv("BARBELL_LEVERAGE", "5") or "5"))))
        self.barbell_lookback = max(6, min(48, int(float(os.getenv("BARBELL_LOOKBACK", "20") or "20"))))
        self.barbell_stop_atr = max(1.0, min(4.0, float(os.getenv("BARBELL_STOP_ATR", "1.8") or "1.8")))
        self.barbell_trail_atr = max(1.2, min(5.0, float(os.getenv("BARBELL_TRAIL_ATR", "2.2") or "2.2")))
        self.barbell_max_loss_pct = max(15.0, min(60.0, float(os.getenv("BARBELL_MAX_LOSS_PCT", "35") or "35")))
        if getattr(self, "_cached_barbell_coin", "") and self._cached_barbell_coin != self.barbell_coin:
            self._cached_barbell_ind_ts = 0.0
            self._cached_barbell_indicators = {"ready": False}
            self.barbell_stop_px = 0.0
            self.barbell_peak_px = 0.0
            self.barbell_trough_px = 0.0
            self.barbell_cooldown_until_ts = 0.0
            self._barbell_lev_synced = False
        elif prev_barbell_cfg[3] is not None and prev_barbell_cfg[3] != self.barbell_leverage:
            self._barbell_lev_synced = False

        init_cap_raw = os.getenv("INITIAL_CAPITAL_USD", "").strip()
        self.initial_capital_usd = float(init_cap_raw) if init_cap_raw else 0.0

        env_updates: Dict[str, str] = {}

        raw_th_cfg = os.getenv("REBALANCE_THRESHOLD_USD", "auto").strip() or "auto"
        self.rebalance_threshold_cfg, th_migrated = resolve_rebalance_threshold_config(raw_th_cfg)
        if th_migrated:
            logger.info(
                f"ℹ️ 检测到旧版固定阈值 REBALANCE_THRESHOLD_USD={raw_th_cfg}，已自动升级为 auto（按当前总资产与 LP 区间自适应）"
            )
            env_updates["REBALANCE_THRESHOLD_USD"] = "auto"

        raw_res_cfg = os.getenv("IDLE_USDC_RESERVE_USD", "auto").strip() or "auto"
        self.idle_reserve_cfg, res_migrated = resolve_idle_reserve_config(raw_res_cfg)
        if res_migrated:
            logger.info("ℹ️ 检测到旧版固定追保金 40.0，已自动升级为 auto（随总本金自适应缩放 $25~$250）")
            env_updates["IDLE_USDC_RESERVE_USD"] = "auto"

        raw_st, raw_lp, raw_hl, alloc_migrated = resolve_alloc_pcts_config(
            os.getenv("ALLOC_STABLE_PCT"),
            os.getenv("ALLOC_HEDGED_LP_PCT"),
            os.getenv("ALLOC_HL_MARGIN_PCT"),
            efficiency_mode=self.lp_capital_efficiency,
            pool_pair=self.lp_pool_pair,
        )
        st_pct, lp_pct, hl_pct, alloc_safety_note = validate_and_balance_alloc_pcts(
            raw_st,
            raw_lp,
            raw_hl,
            efficiency_mode=self.lp_capital_efficiency,
            pool_pair=self.lp_pool_pair,
        )
        if alloc_migrated:
            logger.info(
                f"ℹ️ 检测到旧版分配比例（含稳健池），已自动升级 .env 为 {st_pct:g}/{lp_pct:g}/{hl_pct:g}"
            )
        if alloc_safety_note:
            logger.warning(f"🛡️ [比例安全自适应] {alloc_safety_note}")
        if alloc_migrated or alloc_safety_note:
            env_updates.update(
                {
                    "ALLOC_STABLE_PCT": f"{st_pct:g}",
                    "ALLOC_HEDGED_LP_PCT": f"{lp_pct:g}",
                    "ALLOC_HL_MARGIN_PCT": f"{hl_pct:g}",
                }
            )

        self.alloc_stable_pct = st_pct
        self.alloc_hedged_pct = lp_pct
        self.alloc_hl_margin_pct = hl_pct

        self.hl_cross_leverage_cfg = os.getenv("HL_CROSS_LEVERAGE", "auto").strip() or "auto"
        new_lev, _ = compute_adaptive_hl_cross_leverage(
            self.hl_cross_leverage_cfg,
            hedged_pct=lp_pct,
            margin_pct=hl_pct,
            is_dual_volatile=bool(self.lp_pool_spec["is_dual_volatile"]),
        )
        if getattr(self, "hl_cross_leverage", None) != new_lev:
            self._hl_lev_synced = False
        self.hl_cross_leverage = new_lev

        raw_comp_min = os.getenv("AUTO_COMPOUND_MIN_USD", "").strip()
        comp_min_usd, comp_migrated = resolve_auto_compound_min_config(raw_comp_min)
        if comp_migrated and raw_comp_min == "3.0":
            logger.info("ℹ️ 检测到旧版小额复投门槛 AUTO_COMPOUND_MIN_USD=3.0，已自动升级为 $8.0 以减少链上滑点损耗")
        if comp_migrated:
            env_updates["AUTO_COMPOUND_MIN_USD"] = f"{comp_min_usd:g}"

        if env_updates and env_exists and not self.dry_run:
            update_env_file(env_updates)
            for k, v in env_updates.items():
                os.environ[k] = v
            cur_mtime = os.path.getmtime(".env")

        self.max_slippage = float(os.getenv("MAX_SLIPPAGE", "0.005"))
        self.max_price_divergence = float(os.getenv("MAX_PRICE_DIVERGENCE", "0.02"))
        self.cooldown_seconds = int(os.getenv("COOLDOWN_SECONDS", "300"))
        self.max_daily_trades = int(os.getenv("MAX_DAILY_TRADES", "36"))
        self.margin_usage_alert = float(os.getenv("MARGIN_USAGE_ALERT", "0.65"))

        self.eth_range_cfg = os.getenv("ETH_RANGE_PCT", "auto").strip() or "auto"
        self.eth_range_profile = (os.getenv("ETH_RANGE_PROFILE", "turbo").strip() or "turbo").lower()
        self.eth_range_funding_guard = os.getenv("ETH_RANGE_FUNDING_GUARD", "true").lower() == "true"
        self.hl_maker_first = os.getenv("HL_MAKER_FIRST", "true").lower() == "true"
        self.hl_maker_wait_sec = max(3, min(30, int(float(os.getenv("HL_MAKER_WAIT_SECONDS", "18") or "18"))))
        self.stable_range_pct = max(0.0002, min(0.005, float(os.getenv("STABLE_RANGE_PCT", "0.0004"))))
        self.auto_recenter = os.getenv("AUTO_RECENTER", "true").lower() == "true"
        self.out_of_range_confirm_sec = int(os.getenv("OUT_OF_RANGE_CONFIRM_SECONDS", "600"))
        self.stable_oor_confirm_sec = int(os.getenv("STABLE_OOR_CONFIRM_SECONDS", "600"))
        self.recenter_cooldown_sec = int(os.getenv("RECENTER_COOLDOWN_SECONDS", "3600"))
        self.max_daily_recenters = int(os.getenv("MAX_DAILY_RECENTERS", "5"))
        self.auto_compound = os.getenv("AUTO_COMPOUND", "true").lower() == "true"
        self.auto_compound_min_usd = comp_min_usd
        self.compound_cooldown_sec = int(os.getenv("COMPOUND_COOLDOWN_SECONDS", "10800"))
        self.auto_sweep_idle = os.getenv("AUTO_SWEEP_IDLE", "true").lower() == "true"
        self.auto_capital_adapt = os.getenv("AUTO_CAPITAL_ADAPT", "true").lower() == "true"
        self.auto_black_swan_exit = os.getenv("AUTO_BLACK_SWAN_EXIT", "true").lower() == "true"
        self.auto_margin_rescue_ratio = float(os.getenv("AUTO_MARGIN_RESCUE_RATIO", "0.68"))
        self.auto_margin_emergency_ratio = float(os.getenv("AUTO_MARGIN_EMERGENCY_RATIO", "0.78"))
        self.auto_gas_topup = os.getenv("AUTO_GAS_TOPUP", "true").lower() == "true"
        self.gas_min_usd = float(os.getenv("GAS_MIN_USD", "5.0"))
        self.gas_target_usd = float(os.getenv("GAS_TARGET_USD", "8.0"))
        fallback_res = float(self.idle_reserve_cfg) if self.idle_reserve_cfg != "auto" else 40.0
        self.idle_usdc_reserve_usd = fallback_res
        self._cached_target_range_ts = 0.0
        self._cached_target_range_bounds = None

        self._env_mtime = cur_mtime
        if not force:
            if (
                prev_alloc != (st_pct, lp_pct, hl_pct)
                or prev_init != self.initial_capital_usd
                or prev_pool != self.lp_pool_pair
                or prev_eff != self.lp_capital_efficiency
                or prev_barbell_cfg != (self.barbell_enabled, self.barbell_alloc_pct, self.barbell_coin, self.barbell_leverage)
            ):
                bb_desc = f"开启 ({self.barbell_alloc_pct:g}% {self.barbell_coin} {self.barbell_leverage}x)" if self.barbell_enabled else "关闭"
                logger.info(
                    f"♻️ 检测到 .env 配置更新，已免重启热加载自适应参数: "
                    f"主池={self.lp_pool_pair} ({self.lp_capital_efficiency}), "
                    f"比例={st_pct:g}/{lp_pct:g}/{hl_pct:g}, 杠铃={bb_desc}, 基准本金=${self.initial_capital_usd:.2f}, "
                    f"HL杠杆={self.hl_cross_leverage_cfg}, 阈值={self.rebalance_threshold_cfg}, 下破滞留={self.down_oor_confirm_sec}s"
                )
            else:
                logger.info("♻️ 检测到 .env 变动，已热加载最新运行参数。")
        return True

    def rate_limited_alert(self, key: str, msg: str, interval: int = 1800) -> None:
        now = time.time()
        if now - self.last_alert_ts.get(key, 0.0) > interval:
            send_tg(msg)
            self.last_alert_ts[key] = now

    def get_hl_eth_state(self, funding_coin: Optional[str] = None) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        hl_combo: Dict[str, Any] = {}
        meta_and_ctxs: Any = None
        for attempt in range(2):
            try:
                hl_combo = get_hl_combined_account_state(self.info, self.hl_main_addr)
                meta_and_ctxs = self.info.meta_and_asset_ctxs()
                break
            except Exception as e:
                last_err = e
                if attempt == 0:
                    logger.warning(f"Hyperliquid 状态读取第 1 次失败，正在重试: {e}")
                    time.sleep(0.8)
        if meta_and_ctxs is None or not hl_combo:
            raise RuntimeError(f"Hyperliquid 状态连续读取失败: {last_err}")

        user_state = hl_combo["user_state"]
        account_val = hl_combo["account_val"]
        margin_used = hl_combo["margin_used"]
        margin_ratio = hl_combo["margin_ratio"]
        withdrawable = hl_combo["withdrawable"]

        barbell_sym = self.barbell_coin
        req_coins = tuple(dict.fromkeys(("ETH", "BTC", barbell_sym)))
        mkt_map = extract_hl_market_ctx_map(meta_and_ctxs, coins=req_coins)
        for sym, ctx_info in mkt_map.items():
            self.coin_sz_decimals[sym] = int(ctx_info["sz_decimals"])
        self.eth_sz_decimals = self.coin_sz_decimals.get("ETH", self.eth_sz_decimals)

        raw_pos_map: Dict[str, Dict[str, Any]] = {}
        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            c_name = str(pos.get("coin") or "").upper()
            if c_name in req_coins:
                raw_pos_map[c_name] = pos

        positions: Dict[str, Dict[str, Any]] = {}
        for sym in req_coins:
            pos = raw_pos_map.get(sym, {})
            ctx_info = mkt_map.get(sym, {})
            m_px = float(ctx_info.get("mark_px", 0.0) or 0.0)
            szi = float(pos.get("szi", 0.0) or 0.0)
            upnl = float(pos.get("unrealizedPnl", 0.0) or 0.0)
            epx = float(pos.get("entryPx") or 0.0)
            liq_px = float(pos["liquidationPx"]) if pos.get("liquidationPx") else None
            lev_info = pos.get("leverage") or {}
            l_type = str(lev_info.get("type") or "")
            try:
                l_val = int(round(float(lev_info.get("value") or 0)))
            except (TypeError, ValueError):
                l_val = 0
            cf = pos.get("cumFunding") or {}
            cf_open: Optional[float] = None
            cf_all: Optional[float] = None
            try:
                if cf.get("sinceOpen") is not None:
                    cf_open = float(cf["sinceOpen"])
                if cf.get("allTime") is not None:
                    cf_all = float(cf["allTime"])
            except (TypeError, ValueError):
                pass
            liq_dist: Optional[float] = None
            if liq_px is not None and liq_px > 0 and m_px > 0:
                if szi < 0:
                    liq_dist = max(0.0, (liq_px - m_px) / m_px)
                elif szi > 0:
                    liq_dist = max(0.0, (m_px - liq_px) / m_px)

            positions[sym] = {
                "coin": sym,
                "szi": szi,
                "entry_px": epx,
                "mark_px": m_px,
                "unrealized_pnl": upnl,
                "liquidation_px": liq_px,
                "liq_distance_pct": liq_dist,
                "lev_type": l_type,
                "lev_val": l_val,
                "hourly_funding": float(ctx_info.get("hourly_funding", 0.0) or 0.0),
                "annual_funding": float(ctx_info.get("annual_funding", 0.0) or 0.0),
                "notional_usd": abs(szi) * m_px,
                "cum_funding_since_open": cf_open,
                "cum_funding_all_time": cf_all,
                "sz_decimals": self.coin_sz_decimals.get(sym, 4 if sym != "BTC" else 5),
            }

        eth_p = positions["ETH"]
        btc_p = positions["BTC"]
        hedge_coins = tuple(self.lp_pool_spec.get("hedge_coins") or ("ETH",))
        if funding_coin is not None:
            fund_filter = funding_coin
        elif len(hedge_coins) > 1:
            fund_filter = ""
        else:
            fund_filter = hedge_coins[0]

        if len(hedge_coins) > 1:
            hourly_funding = (eth_p["hourly_funding"] + btc_p["hourly_funding"]) / 2.0
            annual_funding = (eth_p["annual_funding"] + btc_p["annual_funding"]) / 2.0
        elif hedge_coins[0] == "BTC":
            hourly_funding = btc_p["hourly_funding"]
            annual_funding = btc_p["annual_funding"]
        else:
            hourly_funding = eth_p["hourly_funding"]
            annual_funding = eth_p["annual_funding"]

        now_ts = time.time()
        self.funding_samples_24h = [(ts, ann) for (ts, ann) in self.funding_samples_24h if (now_ts - ts) <= 86400]
        self.funding_samples_24h.append((now_ts, annual_funding * 100.0))
        avg_funding_24h_pct = (
            sum(ann for _, ann in self.funding_samples_24h) / len(self.funding_samples_24h)
            if self.funding_samples_24h
            else annual_funding * 100.0
        )

        # 每 120s 拉取 Hyperliquid 实收/实付 userFunding 流水，支持单币或双币合计净收益率归因
        if (
            (now_ts - self._last_user_funding_fetch_ts) >= 120
            or self._cached_funding_24h_usd is None
            or self._last_user_funding_filter != fund_filter
        ):
            self._last_user_funding_fetch_ts = now_ts
            self._last_user_funding_filter = fund_filter
            try:
                now_ms = int(now_ts * 1000)
                uf_res = requests.post(
                    f"{constants.MAINNET_API_URL}/info",
                    json={"type": "userFunding", "user": self.hl_main_addr, "startTime": now_ms - 86_400_000},
                    timeout=4,
                )
                if uf_res.ok:
                    uf_rows = uf_res.json()
                    if isinstance(uf_rows, list):
                        f_sum = summarize_hl_funding_entries(uf_rows, now_ms=now_ms, coin=fund_filter)
                        self._cached_funding_24h_usd = float(f_sum["funding_24h_usd"])
            except Exception as uf_err:
                logger.debug(f"读取 userFunding 流水忽略非致命异常: {uf_err}")

        # 区分 LP 对冲仓位名义价值/保证金占用与独立杠铃逐仓仓位，防止高倍逐仓杠铃腿虚高全仓占保率或误触发强平/避险撤离
        lp_notional = 0.0
        for sym in ("ETH", "BTC"):
            pos_lev_type = str(positions[sym].get("lev_type") or "").strip().lower()
            if pos_lev_type == "isolated" and sym not in hedge_coins:
                continue
            if sym in hedge_coins or not (self.barbell_enabled and sym == barbell_sym):
                lp_notional += positions[sym]["notional_usd"]

        margin_base = (
            account_val
            if hl_combo.get("is_unified", True)
            else (float(hl_combo.get("perp_val", 0.0) or 0.0) or account_val)
        )
        lp_margin_metrics = compute_lp_hedge_margin_metrics(
            margin_base=margin_base,
            total_margin_used=margin_used,
            asset_positions=user_state.get("assetPositions", []),
            hedge_coins=hedge_coins,
            lp_notional_usd=lp_notional,
        )
        lp_margin_ratio = lp_margin_metrics["lp_margin_ratio"]
        total_margin_ratio = lp_margin_metrics["total_margin_ratio"]
        isolated_margin_used = lp_margin_metrics["isolated_margin_used"]
        lp_account_val = lp_margin_metrics["lp_account_val"]
        notional_leverage = lp_margin_metrics["lp_notional_leverage"]

        total_unrealized_pnl = sum(positions[sym]["unrealized_pnl"] for sym in positions)
        active_dists = [
            positions[sym]["liq_distance_pct"]
            for sym in ("ETH", "BTC")
            if positions[sym]["liq_distance_pct"] is not None
            and not (str(positions[sym].get("lev_type") or "").strip().lower() == "isolated" and sym not in hedge_coins)
            and (sym in hedge_coins or not (self.barbell_enabled and sym == barbell_sym))
        ]
        min_liq_dist = min(active_dists) if active_dists else None

        primary_p = btc_p if (len(hedge_coins) == 1 and hedge_coins[0] == "BTC") else eth_p
        cf_open_vals = [p["cum_funding_since_open"] for p in (eth_p, btc_p) if p["cum_funding_since_open"] is not None]
        cf_all_vals = [p["cum_funding_all_time"] for p in (eth_p, btc_p) if p["cum_funding_all_time"] is not None]

        return {
            "account_val": account_val,
            "lp_account_val": lp_account_val,
            "withdrawable": withdrawable,
            "margin_used": margin_used,
            "lp_margin_used": lp_margin_metrics["lp_margin_used"],
            "isolated_margin_used": isolated_margin_used,
            "margin_ratio": lp_margin_ratio,
            "total_margin_ratio": total_margin_ratio,
            "notional_leverage": notional_leverage,
            "liq_distance_pct": min_liq_dist,
            "eth_szi": eth_p["szi"],
            "btc_szi": btc_p["szi"],
            "positions": positions,
            "unrealized_pnl": total_unrealized_pnl,
            "entry_px": primary_p["entry_px"],
            "liquidation_px": primary_p["liquidation_px"],
            "mark_px": eth_p["mark_px"],
            "btc_mark_px": btc_p["mark_px"],
            "btc_entry_px": btc_p["entry_px"],
            "btc_unrealized_pnl": btc_p["unrealized_pnl"],
            "btc_liquidation_px": btc_p["liquidation_px"],
            "btc_annual_funding": btc_p["annual_funding"],
            "hourly_funding": hourly_funding,
            "annual_funding": annual_funding,
            "avg_funding_24h_pct": avg_funding_24h_pct,
            "funding_24h_usd": self._cached_funding_24h_usd,
            "cum_funding_since_open": (round(sum(cf_open_vals), 6) if cf_open_vals else None),
            "cum_funding_all_time": (round(sum(cf_all_vals), 6) if cf_all_vals else None),
            "eth_lev_type": primary_p["lev_type"],
            "eth_lev_val": primary_p["lev_val"],
        }

    def ensure_hl_cross_leverage(
        self, hl_state: Dict[str, Any], coins: Optional[Tuple[str, ...]] = None
    ) -> bool:
        """确保 Hyperliquid 全部活跃对冲币种的全仓杠杆上限已同步至目标倍数 (3x~5x)"""
        if self.dry_run:
            return False
        target_coins = tuple(coins or self.lp_pool_spec.get("hedge_coins") or ("ETH",))
        positions = hl_state.get("positions") or {}
        needs_sync = not self._hl_lev_synced
        if not needs_sync:
            for sym in target_coins:
                p = positions.get(sym) or {}
                has_pos = abs(float(p.get("szi", 0.0) or 0.0)) > 0
                cur_type = str(p.get("lev_type") or "")
                cur_val = int(p.get("lev_val") or 0)
                if has_pos and (cur_type != "cross" or cur_val != self.hl_cross_leverage):
                    needs_sync = True
                    break
        if not needs_sync:
            return False
        now_ts = time.time()
        if (now_ts - self._hl_lev_sync_ts) < 300:
            return False
        self._hl_lev_sync_ts = now_ts
        synced_any = False
        for sym in target_coins:
            try:
                self.exchange.update_leverage(self.hl_cross_leverage, sym, is_cross=True)
                synced_any = True
            except Exception as e:
                logger.warning(f"⚠️ 同步 Hyperliquid {sym} 全仓 {self.hl_cross_leverage}x 杠杆提示: {e}")
        if synced_any:
            self._hl_lev_synced = True
            logger.info(
                f"⚙️ 已同步 Hyperliquid {'/'.join(target_coins)} 全仓杠杆上限为 {self.hl_cross_leverage}x"
                f"（不改变强平价与真实敞口，消除虚高保证金占用并对齐风控阈值）"
            )
        return synced_any

    def check_circuit_breakers(
        self,
        uni_eth_px: float,
        hl_state: Dict[str, Any],
        is_reducing_short: bool = False,
        ref_disp_px: Optional[float] = None,
        warn_lev_cap: float = 2.2,
    ) -> str:
        ref_px = ref_disp_px if (ref_disp_px is not None and ref_disp_px > 0) else hl_state["mark_px"]
        div = abs(uni_eth_px - ref_px) / ref_px if ref_px > 0 else 0.0
        if div > self.max_price_divergence and not is_reducing_short:
            msg = (
                f"🚨 <b>价差预警提示</b>\n"
                f"Uniswap 标价: {uni_eth_px:.5g} | 外部 Mark 参考: {ref_px:.5g}\n"
                f"偏差: {div*100:.2f}% > {self.max_price_divergence*100:.2f}%"
            )
            logger.warning(msg)
            self.rate_limited_alert("price_div", msg, 600)
            return "PRICE_DIVERGENCE_HALT"

        if hl_state["margin_ratio"] > self.margin_usage_alert or hl_state.get("notional_leverage", 0.0) >= warn_lev_cap:
            iso_used = float(hl_state.get("isolated_margin_used", 0.0) or 0.0)
            iso_note = f" (含逐仓=${iso_used:.0f}总占 {hl_state.get('total_margin_ratio', hl_state['margin_ratio'])*100:.1f}%)" if iso_used > 1.0 else ""
            msg = (
                f"⚠️ <b>Hyperliquid 保证金/杠杆预警</b>\n"
                f"LP对冲保证金占用: {hl_state['margin_ratio']*100:.1f}%{iso_note} | 真实杠杆: {hl_state.get('notional_leverage', 0.0):.2f}x | "
                f"账户净值: ${hl_state['account_val']:.2f}"
            )
            logger.warning(msg)
            self.rate_limited_alert("margin_high", msg, 1800)

        liq_dist = hl_state.get("liq_distance_pct")
        if liq_dist is not None and liq_dist <= 0.30:
            self.rate_limited_alert(
                "liq_warn",
                f"🚨 <b>强平距离预警</b>：当前距离 Hyperliquid 强平价仅剩 {liq_dist*100:.1f}%",
                900,
            )

        if hl_state["annual_funding"] < -0.15:
            self.rate_limited_alert(
                "neg_funding",
                f"💸 <b>负资金费率警告</b>：空头当前年化倒贴 {hl_state['annual_funding']*100:.1f}%",
                14400,
            )

        now = time.time()
        self.trade_timestamps_24h = [t for t in self.trade_timestamps_24h if now - t < 86400]
        if len(self.trade_timestamps_24h) >= self.max_daily_trades and not is_reducing_short:
            msg = f"🛑 <b>日内普通调仓次数达上限 ({self.max_daily_trades}次)！仅放行平空降风险操作</b>"
            logger.warning(msg)
            self.rate_limited_alert("daily_cap", msg, 3600)
            return "DAILY_CAP_HALT"

        return "OK"

    def fetch_hl_l2_top(self, coin: str = "ETH") -> Optional[Tuple[float, float]]:
        try:
            r = requests.post(
                f"{constants.MAINNET_API_URL}/info",
                json={"type": "l2Book", "coin": coin},
                timeout=4,
            )
            if not r.ok:
                return None
            data = r.json()
            levels = data.get("levels") if isinstance(data, dict) else None
            if not isinstance(levels, list) or len(levels) < 2:
                return None
            bids, asks = levels[0], levels[1]
            if not bids or not asks:
                return None
            best_bid = float(bids[0]["px"])
            best_ask = float(asks[0]["px"])
            if best_bid > 0 and best_ask > best_bid:
                return best_bid, best_ask
        except Exception as e:
            logger.debug(f"读取 Hyperliquid l2Book 盘口失败: {e}")
        return None

    def query_hl_order_status(self, oid: int) -> Optional[Dict[str, Any]]:
        try:
            r = requests.post(
                f"{constants.MAINNET_API_URL}/info",
                json={"type": "orderStatus", "user": self.hl_main_addr, "oid": int(oid)},
                timeout=4,
            )
            if r.ok:
                data = r.json()
                if isinstance(data, dict):
                    return data
        except Exception as e:
            logger.debug(f"查询 Hyperliquid 订单状态 #{oid} 失败: {e}")
        return None

    def _record_hl_fill(
        self,
        *,
        is_buy: bool,
        fill_sz: float,
        fill_px: float,
        mark_px: float,
        exec_mode: str,
        fee_rate: float,
        saved_vs_taker_usd: float = 0.0,
        notify_tg: bool = True,
        coin: str = "ETH",
    ) -> None:
        sym = (coin or "ETH").upper()
        side_str = "买入平空 (Reduce)" if is_buy else "卖出加空 (Short)"
        fill_notional = fill_sz * fill_px
        slip_component = 0.0 if exec_mode == "MAKER_ALO" else abs(fill_px - mark_px) * fill_sz
        est_cost = slip_component + fill_notional * fee_rate
        now_ts = time.time()
        self.last_trade_ts = now_ts
        self.last_trade_side = "BUY" if is_buy else "SELL"
        self.pending_hedge_since = None
        self.trade_timestamps_24h.append(now_ts)
        self.hl_order_exec_24h.append((now_ts, exec_mode, round(saved_vs_taker_usd, 4)))
        sz_fmt = f"{fill_sz:.5f}" if sym == "BTC" else f"{fill_sz:.4f}"
        evt = {
            "type": "hl_order",
            "coin": sym,
            "side": self.last_trade_side,
            "exec_mode": exec_mode,
            "fee_rate": fee_rate,
            "sz": round(fill_sz, 6),
            "mark_px": round(mark_px, 2),
            "fill_px": round(fill_px, 2),
            "notional_usd": round(fill_notional, 2),
            "est_fee_slip_usd": round(est_cost, 4),
            "saved_vs_taker_usd": round(saved_vs_taker_usd, 4),
        }
        if sym == "ETH":
            evt["sz_eth"] = round(fill_sz, 5)
        append_bot_event(evt)
        if exec_mode == "MAKER_ALO":
            logger.info(
                f"🎯 Maker ALO 成交 [{sym}]: {side_str} {sz_fmt} {sym} (~${fill_notional:.2f}), "
                f"成交价=${fill_px:.2f} | 省费 +${saved_vs_taker_usd:.4f}"
            )
        if notify_tg:
            mode_tag = "Maker ALO 省费成交" if exec_mode == "MAKER_ALO" else f"{exec_mode} 成交"
            save_note = f"\n费率节约: +${saved_vs_taker_usd:.3f}" if saved_vs_taker_usd > 0 else ""
            send_tg(
                f"🤖 <b>自动对冲执行成功 ({mode_tag})</b>\n"
                f"操作: {side_str}\n数量: <code>{sz_fmt} {sym}</code> (~${fill_notional:.2f}){save_note}"
            )

    def _execute_ioc_hl_order(
        self,
        *,
        is_buy: bool,
        sz_rounded: float,
        mark_px: float,
        reduce_only: bool,
        slip: float,
        exec_mode: str,
        coin: str = "ETH",
    ) -> None:
        sym = (coin or "ETH").upper()
        sz_dec = self.coin_sz_decimals.get(sym, 5 if sym == "BTC" else 4)
        notional = sz_rounded * mark_px
        if notional < 10.5 or sz_rounded <= 0:
            return
        raw_limit_px = mark_px * (1 + slip) if is_buy else mark_px * (1 - slip)
        limit_px = format_hl_px(raw_limit_px, sz_dec)
        side_str = "买入平空 (Reduce)" if is_buy else "卖出加空 (Short)"
        logger.info(
            f"⚡ 发送真实订单 [{exec_mode} · {sym}]: {side_str} {sz_rounded} {sym} (~${notional:.2f}), 限价=${limit_px} (滑点上限 {slip*100:.2f}%)"
        )
        res = self.exchange.order(sym, is_buy, sz_rounded, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=reduce_only)
        if res.get("status") == "ok":
            statuses = res.get("response", {}).get("data", {}).get("statuses", [])
            rejected_err = next((st["error"] for st in statuses if isinstance(st, dict) and "error" in st), None)
            if rejected_err:
                logger.error(f"❌ {sym} 订单被撮合拒绝: {rejected_err}")
                send_tg(f"⚠️ <b>Hyperliquid {sym} 订单未成交</b>: <code>{rejected_err}</code>")
                return
            filled_info = next((st.get("filled") for st in statuses if isinstance(st, dict) and isinstance(st.get("filled"), dict)), None)
            fill_px = float(filled_info["avgPx"]) if filled_info and filled_info.get("avgPx") else mark_px
            fill_sz = float(filled_info["totalSz"]) if filled_info and filled_info.get("totalSz") else sz_rounded
            self._record_hl_fill(
                is_buy=is_buy,
                fill_sz=fill_sz,
                fill_px=fill_px,
                mark_px=mark_px,
                exec_mode=exec_mode,
                fee_rate=0.00045,
                saved_vs_taker_usd=0.0,
                coin=sym,
            )
        else:
            logger.error(f"❌ {sym} 下单失败: {res}")
            send_tg(f"❌ <b>Hyperliquid {sym} 下单报错</b>: <code>{res}</code>")

    def execute_hl_order(
        self,
        is_buy: bool,
        sz: float,
        mark_px: float,
        reduce_only: bool,
        slippage_override: Optional[float] = None,
        prefer_maker: Optional[bool] = None,
        exec_reason: str = "NORMAL",
        coin: str = "ETH",
    ) -> None:
        sym = (coin or "ETH").upper()
        sz_dec = self.coin_sz_decimals.get(sym, 5 if sym == "BTC" else 4)
        sz_rounded = round_sz(sz, sz_dec)
        notional = sz_rounded * mark_px
        if notional < 10.5:
            logger.info(f"[{sym}] 下单金额 ${notional:.2f} 低于 Hyperliquid $10.5 安全门槛，跳过。")
            return

        slip = slippage_override if slippage_override is not None else self.max_slippage
        side_str = "买入平空 (Reduce)" if is_buy else "卖出加空 (Short)"
        use_maker = (
            self.hl_maker_first
            if prefer_maker is None
            else bool(prefer_maker)
        ) and exec_reason not in ("EMERGENCY_FAST", "ORPHAN_CLEANUP", "RECENTER_ALIGN")

        if self.dry_run:
            mode_lbl = "Maker ALO 优先" if use_maker else "IOC"
            logger.info(f"[模拟 DRY_RUN · {mode_lbl}] 计划执行 {side_str}: {sz_rounded} {sym} (~${notional:.2f})")
            return

        if use_maker:
            remaining_sz = sz_rounded
            total_maker_filled = 0.0
            weighted_maker_px = 0.0
            half_wait = max(3.0, min(10.0, self.hl_maker_wait_sec / 2.0))
            alo_reject_bump = 0

            for chase_round in range(3):
                if remaining_sz * mark_px < 10.5:
                    break
                l2_top = self.fetch_hl_l2_top(sym)
                if not l2_top:
                    break
                maker_px = compute_maker_alo_limit_px(
                    is_buy=is_buy,
                    best_bid=l2_top[0],
                    best_ask=l2_top[1],
                    sz_decimals=sz_dec,
                    passive_ticks=alo_reject_bump,
                )
                if not maker_px:
                    break

                logger.info(
                    f"🎯 挂出 {sym} Maker ALO 被动单 (第 {chase_round + 1} 轮, 退让={alo_reject_bump}tick): {side_str} {remaining_sz} {sym} @ ${maker_px} "
                    f"(L2盘口 ${l2_top[0]:.2f}/${l2_top[1]:.2f})"
                )
                res = self.exchange.order(sym, is_buy, remaining_sz, maker_px, {"limit": {"tif": "Alo"}}, reduce_only=reduce_only)
                if res.get("status") != "ok":
                    logger.warning(f"ℹ️ {sym} ALO 请求异常 ({res.get('status')})，结束被动挂单尝试并检查回退 IOC。")
                    break
                statuses = res.get("response", {}).get("data", {}).get("statuses", [])
                rejected_err = next((st["error"] for st in statuses if isinstance(st, dict) and "error" in st), None)
                if rejected_err:
                    err_low = str(rejected_err).lower()
                    if any(tok in err_low for tok in ("post only", "immediately match", "alo")) and chase_round < 2:
                        alo_reject_bump += 1
                        logger.info(
                            f"ℹ️ {sym} ALO 被动挂单因盘口跳动被拒 ({rejected_err})，退让 +{alo_reject_bump} tick 重挂 Maker..."
                        )
                        time.sleep(0.35)
                        continue
                    logger.info(f"ℹ️ {sym} ALO 被动挂单被拒 ({rejected_err})，切换回 IOC 立即对齐。")
                    break

                filled_st = next((st.get("filled") for st in statuses if isinstance(st, dict) and isinstance(st.get("filled"), dict)), None)
                if filled_st:
                    f_sz = float(filled_st.get("totalSz") or remaining_sz)
                    f_px = float(filled_st.get("avgPx") or maker_px)
                    weighted_maker_px = ((weighted_maker_px * total_maker_filled) + (f_px * f_sz)) / max(1e-9, total_maker_filled + f_sz)
                    total_maker_filled += f_sz
                    remaining_sz = round_sz(max(0.0, sz_rounded - total_maker_filled), sz_dec)
                    break

                resting_st = next((st.get("resting") for st in statuses if isinstance(st, dict) and isinstance(st.get("resting"), dict)), None)
                if not resting_st or not resting_st.get("oid"):
                    break

                oid = int(resting_st["oid"])
                time.sleep(half_wait)

                try:
                    self.exchange.cancel(sym, oid)
                except Exception as cancel_err:
                    logger.debug(f"撤单 {sym} ALO #{oid} 提示（可能已成交）: {cancel_err}")

                st_info = self.query_hl_order_status(oid)
                if not st_info:
                    time.sleep(0.25)
                    st_info = self.query_hl_order_status(oid)

                filled_delta, avg_px_q = parse_hl_order_fill_delta(
                    st_info,
                    remaining_sz=remaining_sz,
                    default_px=maker_px,
                )

                if filled_delta > 0:
                    weighted_maker_px = ((weighted_maker_px * total_maker_filled) + (avg_px_q * filled_delta)) / max(1e-9, total_maker_filled + filled_delta)
                    total_maker_filled += filled_delta
                    remaining_sz = round_sz(max(0.0, sz_rounded - total_maker_filled), sz_dec)
                else:
                    alo_reject_bump = max(0, alo_reject_bump - 1)

                if remaining_sz * mark_px < 10.5:
                    break

            if total_maker_filled > 0:
                maker_notional = total_maker_filled * weighted_maker_px
                saved_usd = maker_notional * 0.00030
                self._record_hl_fill(
                    is_buy=is_buy,
                    fill_sz=total_maker_filled,
                    fill_px=weighted_maker_px,
                    mark_px=mark_px,
                    exec_mode="MAKER_ALO",
                    fee_rate=0.00015,
                    saved_vs_taker_usd=saved_usd,
                    coin=sym,
                )

            if remaining_sz * mark_px >= 10.5:
                self._execute_ioc_hl_order(
                    is_buy=is_buy,
                    sz_rounded=remaining_sz,
                    mark_px=mark_px,
                    reduce_only=reduce_only,
                    slip=slip,
                    exec_mode="IOC_FALLBACK",
                    coin=sym,
                )
            return

        self._execute_ioc_hl_order(
            is_buy=is_buy,
            sz_rounded=sz_rounded,
            mark_px=mark_px,
            reduce_only=reduce_only,
            slip=slip,
            exec_mode=exec_reason if exec_reason in ("EMERGENCY_FAST", "RECENTER_ALIGN") else "IOC_TIF",
            coin=sym,
        )

    def inspect_stable_pool(self) -> Dict[str, Any]:
        if self.stable_nft_id <= 0:
            return {}
        try:
            st = get_uniswap_position_details(self.w3, self.stable_nft_id)
            if not st["in_range"] or abs(st["price_1_per_0"] - 1.0) > 0.003:
                self.rate_limited_alert(
                    "stable_depeg",
                    f"⚠️ <b>稳定币底池 ({st['sym0']}/{st['sym1']}) 异常</b>\n汇率: {st['price_1_per_0']:.5f} | InRange={st['in_range']}",
                    3600,
                )
            val_usd = st["amount0"] + st["amount1"]
            fees_usd = st["unclaimed_fees0"] + st["unclaimed_fees1"]
            return {
                "nft_id": self.stable_nft_id,
                "amount0": round(st["amount0"], 4),
                "amount1": round(st["amount1"], 4),
                "sym0": st["sym0"],
                "sym1": st["sym1"],
                "price": round(st["price_1_per_0"], 5),
                "in_range": st["in_range"],
                "value_usd": round(val_usd, 2),
                "unclaimed_fees_usd": round(fees_usd, 4),
            }
        except Exception as e:
            logger.warning(f"稳定币池检查异常: {e}")
            return {}

    def recenter_range(self, trigger_source: str = "自动巡检触发") -> None:
        """全自动重置到新台阶：撤出旧 LP -> 外部预言机护航换币 -> 按波动率+趋势偏度+资金费率护栏重开新区间 -> 更新 .env -> 对齐 HL 空单"""
        if self.eth_usdc_nft_id <= 0:
            raise RuntimeError("未配置 ETH_USDC_NFT_ID，无法重置")
        if not self.arb_account and not self.dry_run:
            raise RuntimeError("实盘重置需要配置 ARBITRUM_PRIVATE_KEY")

        old_nft_id = self.eth_usdc_nft_id
        old_lp = get_uniswap_position_details(self.w3, old_nft_id)
        hl = self.get_hl_eth_state()
        eth_mark = float(hl["mark_px"])
        btc_mark = float(hl.get("btc_mark_px", 0.0) or 0.0)
        old_m = extract_lp_pool_metrics(old_lp, eth_mark_px=eth_mark, btc_mark_px=btc_mark)
        active_pair_id = str(old_m["pair_id"])
        pool_spec = get_lp_pool_spec(active_pair_id)
        is_dual = bool(pool_spec["is_dual_volatile"])
        base_coin = str(pool_spec["base_coin"])

        pos_map = hl.get("positions") or {}
        if is_dual:
            ann_fund_pct = (
                float(pos_map.get("BTC", {}).get("annual_funding", 0.0))
                + float(pos_map.get("ETH", {}).get("annual_funding", 0.0))
            ) * 50.0
        else:
            ann_fund_pct = float(pos_map.get(base_coin, {}).get("annual_funding", hl["annual_funding"])) * 100.0

        range_bounds = fetch_adaptive_eth_range_bounds(
            self.eth_range_cfg,
            profile=self.eth_range_profile,
            annual_funding_pct=ann_fund_pct,
            funding_guard_enabled=self.eth_range_funding_guard,
            pool_pair=active_pair_id,
        )
        eth_range_pct = float(range_bounds["sym_pct"])
        lower_pct = float(range_bounds["lower_pct"])
        upper_pct = float(range_bounds["upper_pct"])
        eth_range_reason = str(range_bounds["reason"])
        trend_bias = str(range_bounds.get("trend_bias") or "NEUTRAL")
        logger.info(f"🔄 正在执行【{pool_spec['label']} LP 重置到新台阶】({trigger_source} | {eth_range_reason})...")

        collected_fees_usd = float(old_m["fees_usd"])
        old_val_usd = float(old_m["lp_value_usd"])
        arb_eth_before = (
            self.w3.eth.get_balance(self.arb_account.address) / 1e18
            if (self.arb_account and not self.dry_run)
            else 0.0
        )

        token_a = ARB_WBTC if base_coin == "BTC" else ARB_WETH
        token_b = ARB_WETH if is_dual else ARB_USDC
        pool = get_pool_state(self.w3, token_a, token_b, 500)
        tick_l, tick_u = compute_ticks_for_asymmetric_range(pool["current_tick"], pool["tick_spacing"], lower_pct, upper_pct)
        frac_0 = compute_optimal_token0_value_fraction(pool["sqrt_p"], tick_l, tick_u)

        base_usd_px = btc_mark if base_coin == "BTC" else eth_mark
        quote_usd_px = eth_mark if is_dual else 1.0

        if self.arb_account and not self.dry_run:
            t0_before, _ = get_erc20_balance(self.w3, pool["token0"], self.arb_account.address)
            t1_before, _ = get_erc20_balance(self.w3, pool["token1"], self.arb_account.address)
            close_and_collect_position(self.w3, self.arb_account, old_nft_id, dry_run=False)
            t0_after, _ = get_erc20_balance(self.w3, pool["token0"], self.arb_account.address)
            t1_after, _ = get_erc20_balance(self.w3, pool["token1"], self.arb_account.address)
            pos_0_raw = max(0, t0_after - t0_before)
            pos_1_raw = max(0, t1_after - t1_before)
        else:
            pos_0_raw = 0
            pos_1_raw = 0

        swap_notional_usd = 0.0
        swap_slippage_usd = 0.0
        gas_used_eth = 0.0
        gas_cost_usd = 0.0
        new_targets: Dict[str, float] = {"BTC": 0.0, "ETH": 0.0}

        if self.dry_run:
            logger.info(
                f"[DRY_RUN] 将以当前池价 {pool['price_1_per_0']:.4g} 重置 {pool_spec['label']} -{lower_pct*100:.1f}%/+{upper_pct*100:.1f}% ({trend_bias}) 区间 [{tick_l}, {tick_u}]，目标 token0 比例 {frac_0*100:.1f}%"
            )
            new_nft_id = old_nft_id
            val0_usd = old_val_usd * frac_0
            val1_usd = old_val_usd * (1.0 - frac_0)
            if is_dual:
                new_targets = {
                    "BTC": (val0_usd / btc_mark) if btc_mark > 0 else 0.0,
                    "ETH": (val1_usd / eth_mark) if eth_mark > 0 else 0.0,
                }
            elif base_coin == "BTC":
                new_targets = {"BTC": (val0_usd / btc_mark) if btc_mark > 0 else 0.0, "ETH": 0.0}
            else:
                new_targets = {"BTC": 0.0, "ETH": (val0_usd / eth_mark) if eth_mark > 0 else 0.0}
            new_px_low = pool["price_1_per_0"] * (1 - lower_pct)
            new_px_high = pool["price_1_per_0"] * (1 + upper_pct)
        else:
            v0_usd = (pos_0_raw / (10 ** pool["dec0"])) * base_usd_px
            v1_usd = (pos_1_raw / (10 ** pool["dec1"])) * quote_usd_px
            total_usd = v0_usd + v1_usd
            target_0_usd = total_usd * frac_0

            def _swap_with_emergency_slip(token_in: str, token_out: str, amt_raw: int) -> int:
                try:
                    return swap_exact_input_single(
                        self.w3,
                        self.arb_account,
                        token_in,
                        token_out,
                        500,
                        amt_raw,
                        self.max_slippage,
                        dry_run=False,
                        external_ref_eth_usd=eth_mark,
                        external_ref_btc_usd=btc_mark,
                    )
                except Exception as first_err:
                    emergency_slip = min(0.025, max(self.max_slippage * 3.0, 0.015))
                    logger.warning(f"重开换币滑点重试 ({emergency_slip*100:.1f}%): {first_err}")
                    return swap_exact_input_single(
                        self.w3,
                        self.arb_account,
                        token_in,
                        token_out,
                        500,
                        amt_raw,
                        emergency_slip,
                        dry_run=False,
                        external_ref_eth_usd=eth_mark,
                        external_ref_btc_usd=btc_mark,
                    )

            try:
                if v0_usd < target_0_usd - 2.0 and quote_usd_px > 0:
                    need_1_usd = target_0_usd - v0_usd
                    sw1_raw = min(pos_1_raw, int((need_1_usd / quote_usd_px) * (10 ** pool["dec1"])))
                    swap_notional_usd = (sw1_raw / (10 ** pool["dec1"])) * quote_usd_px
                    got0 = _swap_with_emergency_slip(pool["token1"], pool["token0"], sw1_raw)
                    got0_usd = (got0 / (10 ** pool["dec0"])) * base_usd_px
                    swap_slippage_usd = max(swap_notional_usd * 0.0005, swap_notional_usd - got0_usd)
                    pos_1_raw -= sw1_raw
                    pos_0_raw += got0
                elif v0_usd > target_0_usd + 2.0 and base_usd_px > 0:
                    need_0_usd = v0_usd - target_0_usd
                    sw0_raw = min(pos_0_raw, int((need_0_usd / base_usd_px) * (10 ** pool["dec0"])))
                    swap_notional_usd = (sw0_raw / (10 ** pool["dec0"])) * base_usd_px
                    got1 = _swap_with_emergency_slip(pool["token0"], pool["token1"], sw0_raw)
                    got1_usd = (got1 / (10 ** pool["dec1"])) * quote_usd_px
                    swap_slippage_usd = max(swap_notional_usd * 0.0005, swap_notional_usd - got1_usd)
                    pos_0_raw -= sw0_raw
                    pos_1_raw += got1

                new_nft_id = mint_v3_position(
                    self.w3, self.arb_account, pool["token0"], pool["token1"], 500, tick_l, tick_u, pos_0_raw, pos_1_raw, dry_run=False
                )
            except Exception as recenter_err:
                try:
                    old_check = get_uniswap_position_details(self.w3, old_nft_id)
                    if old_check["liquidity"] == 0:
                        logger.error("🚨 检测到旧 LP 已撤出但新池重铸中断！正在自动清零旧 NFT 记录并平掉 HL 空单防裸风险...")
                        update_env_file({"ETH_USDC_NFT_ID": ""})
                        self.eth_usdc_nft_id = 0
                        for sym in ("BTC", "ETH"):
                            sym_p = pos_map.get(sym) or {}
                            sym_szi = float(sym_p.get("szi", 0.0) or 0.0)
                            sym_px = float(sym_p.get("mark_px", 0.0) or (btc_mark if sym == "BTC" else eth_mark))
                            if abs(sym_szi) * sym_px >= 10.5:
                                self.execute_hl_order(
                                    sym_szi < 0,
                                    abs(sym_szi),
                                    sym_px,
                                    reduce_only=True,
                                    slippage_override=0.02,
                                    prefer_maker=False,
                                    exec_reason="ORPHAN_CLEANUP",
                                    coin=sym,
                                )
                        send_tg(
                            f"🚨 <b>重开区间中断应急保护已触发</b>\n"
                            f"旧 LP 已撤出且重铸异常: <code>{str(recenter_err)[:160]}</code>\n"
                            f"已清空旧 NFT ID 并自动平掉对应 HL 合约仓位，资产安全留在钱包中。"
                        )
                except Exception as cleanup_err:
                    logger.error(f"重开中断后应急清理失败: {cleanup_err}")
                raise

            update_env_file({"ETH_USDC_NFT_ID": str(new_nft_id)})
            self.eth_usdc_nft_id = new_nft_id
            new_lp = get_uniswap_position_details(self.w3, new_nft_id)
            new_m = extract_lp_pool_metrics(new_lp, eth_mark_px=eth_mark, btc_mark_px=btc_mark)
            new_targets = new_m["target_shorts"]
            new_px_low = float(new_m["price_lower"])
            new_px_high = float(new_m["price_upper"])
            arb_eth_after = self.w3.eth.get_balance(self.arb_account.address) / 1e18
            gas_used_eth = max(0.0, arb_eth_before - arb_eth_after)
            gas_cost_usd = gas_used_eth * eth_mark

        self.ensure_hl_cross_leverage(hl, coins=tuple(pool_spec["hedge_coins"]))

        hl_align_notional = 0.0
        hl_align_slip = 0.0
        for sym in ("BTC", "ETH"):
            target_amt = float(new_targets.get(sym, 0.0) or 0.0)
            cur_szi = float((pos_map.get(sym) or {}).get("szi", 0.0) or 0.0)
            sym_px = float((pos_map.get(sym) or {}).get("mark_px", 0.0) or (btc_mark if sym == "BTC" else eth_mark))
            delta_sym = (-target_amt) - cur_szi
            leg_usd = abs(delta_sym) * sym_px
            if leg_usd >= 10.5:
                hl_align_notional += leg_usd
                hl_align_slip += leg_usd * 0.00045
                is_buy = delta_sym > 0
                reduce_only = (cur_szi < 0) if is_buy else False
                trade_sz = min(delta_sym, abs(cur_szi)) if (is_buy and reduce_only) else abs(delta_sym)
                self.execute_hl_order(
                    is_buy,
                    trade_sz,
                    sym_px,
                    reduce_only=reduce_only,
                    slippage_override=0.012,
                    prefer_maker=False,
                    exec_reason="RECENTER_ALIGN",
                    coin=sym,
                )

        total_slippage_usd = swap_slippage_usd + hl_align_slip
        total_wear_usd = gas_cost_usd + total_slippage_usd
        px_decimals = 2 if is_dual else 0
        if not self.dry_run:
            logger.info(
                f"📊 [重开结算 · {pool_spec['label']}] NFT #{old_nft_id}->#{new_nft_id} | 领取手续费=${collected_fees_usd:.4f} | "
                f"换币规模=${swap_notional_usd:.2f} | 滑点与池费磨损=${total_slippage_usd:.4f} | "
                f"Gas磨损=${gas_cost_usd:.4f} ({gas_used_eth:.6f} ETH) | 合计磨损=${total_wear_usd:.4f} | "
                f"新区间=[{new_px_low:.{px_decimals}f}, {new_px_high:.{px_decimals}f}] ({trend_bias})"
            )
            append_bot_event({
                "type": "eth_recenter",
                "pool_pair": active_pair_id,
                "trigger_source": trigger_source,
                "old_nft_id": old_nft_id,
                "new_nft_id": new_nft_id,
                "collected_fees_usd": round(collected_fees_usd, 4),
                "swap_notional_usd": round(swap_notional_usd, 2),
                "hl_align_notional_usd": round(hl_align_notional, 2),
                "slippage_usd": round(total_slippage_usd, 4),
                "gas_eth": round(gas_used_eth, 6),
                "gas_usd": round(gas_cost_usd, 4),
                "total_wear_usd": round(total_wear_usd, 4),
                "price_lower": round(new_px_low, 4 if is_dual else 2),
                "price_upper": round(new_px_high, 4 if is_dual else 2),
                "lower_pct": round(lower_pct * 100, 2),
                "upper_pct": round(upper_pct * 100, 2),
                "trend_bias": trend_bias,
            })

        now_ts = time.time()
        self.last_recenter_ts = now_ts
        self.recenter_timestamps_24h.append(now_ts)
        self.out_of_range_since = None
        self.pending_hedge_since = None
        self._cached_target_range_pct = eth_range_pct
        self._cached_target_range_bounds = range_bounds
        self._cached_target_range_reason = eth_range_reason
        self._cached_target_range_ts = now_ts
        self.was_in_range = True

        send_tg(
            f"✅ <b>{pool_spec['label']} LP 已全自动重开新区间</b> ({trigger_source})\n"
            f"新 NFT ID: <code>{new_nft_id}</code>\n"
            f"区间策略: {eth_range_reason}\n"
            f"新区间范围: [{new_px_low:.{px_decimals}f}, {new_px_high:.{px_decimals}f}] (现价 {pool['price_1_per_0']:.4g})\n"
            f"本次领取手续费: ${collected_fees_usd:.2f} | 预估综合磨损: ${total_wear_usd:.2f} (Gas ${gas_cost_usd:.2f})"
        )

    def maybe_unwind_legacy_stable_pool(self) -> bool:
        """当稳健池比例设为 0% 且链上仍有旧稳健池 NFT 时，自动撤出并将 USDT0 换回 USDC 以便集中投入 ETH 主池"""
        if self.alloc_stable_pct > 0 or self.stable_nft_id <= 0:
            return False
        if self.dry_run or not self.arb_account:
            return False
        old_id = self.stable_nft_id
        logger.info(f"🧹 [策略升级合并] 稳健池配比已设为 0%，正在自动撤出旧稳健池 #{old_id} 以便集中投入 ETH 主池与 HL 保证金...")
        usdc_before_raw, usdc_dec = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
        close_and_collect_position(self.w3, self.arb_account, old_id, dry_run=False)

        usdt_raw, usdt_dec = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)
        if usdt_raw > 10 ** (usdt_dec - 1):
            usdt_per_usdc = 1.0
            try:
                pool_st = get_pool_state(self.w3, ARB_USDC, ARB_USDT, 100)
                usdt_per_usdc = (
                    pool_st["price_1_per_0"]
                    if pool_st["token0"].lower() == ARB_USDC.lower()
                    else (1.0 / pool_st["price_1_per_0"])
                )
            except Exception:
                pass
            if usdt_per_usdc >= 0.992:
                try:
                    swap_exact_input_single(self.w3, self.arb_account, ARB_USDT, ARB_USDC, 100, usdt_raw, max_slippage=0.005, dry_run=False)
                except Exception as sw_err:
                    logger.warning(f"⚠️ 合并稳健池时 USDT0 -> USDC 换币提示: {sw_err}")

        usdc_after_raw, _ = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
        recovered_usdc = max(0.0, (usdc_after_raw - usdc_before_raw) / (10 ** usdc_dec))
        self.pending_internal_redeploy_usd += recovered_usdc

        update_env_file({"USDC_USDT_NFT_ID": ""})
        os.environ["USDC_USDT_NFT_ID"] = ""
        self.stable_nft_id = 0
        self.stable_oor_since = None
        send_tg(
            f"🧹 <b>已自动撤出旧稳健池 #{old_id} 并合并资金 (${recovered_usdc:.2f})</b>\n"
            f"当前配比为 {self.alloc_stable_pct:g}/{self.alloc_hedged_pct:g}/{self.alloc_hl_margin_pct:g}，资金将自动集中至 ETH 主池与 HL 保证金。"
        )
        return True

    def recenter_stable_pool(self) -> None:
        """稳定币底池偏离区间且锚定正常时，全自动按新中心价重铸以恢复赚取手续费"""
        if self.stable_nft_id <= 0 or (not self.arb_account and not self.dry_run):
            return
        logger.info(f"🔄 检测到稳定币底池持续偏离区间且汇率锚定正常，开始按 ±{self.stable_range_pct*100:.2f}% 全自动重铸...")
        pool_st = get_pool_state(self.w3, ARB_USDC, ARB_USDT, 100)
        tick_l, tick_u = compute_ticks_for_range(pool_st["current_tick"], pool_st["tick_spacing"], self.stable_range_pct)
        frac_0 = compute_optimal_token0_value_fraction(pool_st["sqrt_p"], tick_l, tick_u)

        if self.dry_run:
            logger.info(f"[DRY_RUN] 将撤出稳定币池 #{self.stable_nft_id} 并以中心价 {pool_st['price_1_per_0']:.5f} 重开 ±{self.stable_range_pct*100:.2f}% 区间")
            new_id = self.stable_nft_id
        else:
            usdc_before, _ = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            usdt_before, _ = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)
            close_and_collect_position(self.w3, self.arb_account, self.stable_nft_id, dry_run=False)
            usdc_after, _ = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            usdt_after, _ = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)

            pos_usdc_raw = max(0, usdc_after - usdc_before)
            pos_usdt_raw = max(0, usdt_after - usdt_before)
            total_raw = pos_usdc_raw + pos_usdt_raw
            target_0_raw = int(total_raw * frac_0)

            if pool_st["token0"].lower() == ARB_USDC.lower():
                if pos_usdc_raw > target_0_raw + 500_000:
                    sw = pos_usdc_raw - target_0_raw
                    pos_usdt_raw += swap_exact_input_single(self.w3, self.arb_account, ARB_USDC, ARB_USDT, 100, sw, 0.003, dry_run=False)
                    pos_usdc_raw -= sw
                elif pos_usdc_raw < target_0_raw - 500_000:
                    sw = min(pos_usdt_raw, target_0_raw - pos_usdc_raw)
                    pos_usdc_raw += swap_exact_input_single(self.w3, self.arb_account, ARB_USDT, ARB_USDC, 100, sw, 0.003, dry_run=False)
                    pos_usdt_raw -= sw
                amt0, amt1 = pos_usdc_raw, pos_usdt_raw
            else:
                amt0, amt1 = pos_usdt_raw, pos_usdc_raw

            new_id = mint_v3_position(
                self.w3, self.arb_account, pool_st["token0"], pool_st["token1"], 100, tick_l, tick_u, amt0, amt1, dry_run=False
            )
            update_env_file({"USDC_USDT_NFT_ID": str(new_id)})
            self.stable_nft_id = new_id

        now_ts = time.time()
        self.last_recenter_ts = now_ts
        self.recenter_timestamps_24h.append(now_ts)
        self.stable_oor_since = None
        send_tg(f"✅ <b>稳定币底池已全自动重铸</b>\n新 NFT ID: <code>{new_id}</code> (中心价 {pool_st['price_1_per_0']:.5f})")

    def auto_margin_rescue(self, deposit_usdc: float) -> None:
        """暴涨期间保证金率突破高危阈值时，自动抽取钱包闲置 USDC 充入 Hyperliquid 拉低杠杆"""
        if not self.arb_account or self.arb_account.address.lower() != self.hl_main_addr.lower():
            logger.warning("⚠️ 检测到保证金高危但非同私钥统一账户，无法自动跨链充保。")
            return
        if not self.dry_run:
            arb_gas = self.w3.eth.get_balance(self.arb_account.address) / 1e18
            if arb_gas < 0.00015:
                logger.warning("⚠️ 自动追保跳过：Arbitrum Gas 低于 0.00015 ETH。")
                return
        logger.warning(f"🛟 [自动追保救仓] 保证金率触发高危阈值，正在从 Arbitrum 自动补充 ${deposit_usdc:.2f} USDC 到 Hyperliquid...")
        deposit_usdc_to_hyperliquid(self.w3, self.arb_account, deposit_usdc, dry_run=self.dry_run)
        self.last_margin_rescue_ts = time.time()
        send_tg(f"🛟 <b>自动追保救仓已执行</b>\n已自动从钱包划转 <code>${deposit_usdc:.2f} USDC</code> 补充 Hyperliquid 保证金，防止急涨强平。")

    def auto_emergency_exit(self, reason: str) -> None:
        """黑天鹅全自动避险撤离：平空单 -> 撤双池 -> 换回安全 USDC -> 停止守护进程"""
        logger.error(f"🚨 [黑天鹅全自动避险触发] 原因: {reason}")
        if self.dry_run:
            logger.warning(f"[DRY_RUN] 模拟黑天鹅自动避险撤出完成（原因: {reason}），守护将进入休眠。")
            send_tg(f"🚨 <b>[DRY_RUN] 模拟黑天鹅自动避险触发</b>\n原因: <code>{reason}</code>")
            self.emergency_halted = True
            return

        from ops import unwind_all_to_usdc
        summary = unwind_all_to_usdc(emergency=True)
        self.emergency_halted = True
        send_tg(
            f"🚨 <b>黑天鹅全自动避险平仓已执行！</b>\n"
            f"触发原因: <code>{reason}</code>\n"
            f"当前安全现金总估值: ${summary['total_portfolio']:.2f}\n"
            f"Arbitrum USDC: ${summary['arb_usdc']:.2f} | HL 净值: ${summary['hl_val']:.2f}\n"
            f"已清空全部 LP 与合约敞口并自动停机护盘。"
        )
        if shutil.which("pm2"):
            subprocess.run(["pm2", "stop", "hedged-lp-bot"], capture_output=True, text=True, check=False)

    def run_once(self, _reentered: bool = False) -> None:
        if not _reentered:
            self.reload_config_from_env(force=False)
        if self.emergency_halted:
            return
        if self.eth_usdc_nft_id <= 0:
            raise ValueError("请在 .env 中填入有效的 ETH_USDC_NFT_ID（或先运行 python3 allocate.py 自动建仓）")

        lp = get_uniswap_position_details(self.w3, self.eth_usdc_nft_id)
        if lp["liquidity"] == 0:
            try:
                hl_orphan = self.get_hl_eth_state()
                pos_map_o = hl_orphan.get("positions") or {}
                for sym in ("BTC", "ETH"):
                    szi_o = float((pos_map_o.get(sym) or {}).get("szi", 0.0) or 0.0)
                    px_o = float((pos_map_o.get(sym) or {}).get("mark_px", 0.0) or (hl_orphan.get("btc_mark_px") if sym == "BTC" else hl_orphan["mark_px"]))
                    if abs(szi_o) * px_o >= 10.5:
                        logger.warning(
                            f"🚨 检测到 LP #{self.eth_usdc_nft_id} 流动性已为 0 但 Hyperliquid 仍残留仓位 {szi_o:.5f} {sym}，自动平仓清零！"
                        )
                        self.execute_hl_order(
                            szi_o < 0,
                            abs(szi_o),
                            px_o,
                            reduce_only=True,
                            slippage_override=0.02,
                            prefer_maker=False,
                            exec_reason="ORPHAN_CLEANUP",
                            coin=sym,
                        )
            except Exception as orphan_err:
                logger.warning(f"检查/清理残留 HL 仓位时提示: {orphan_err}")
            self.rate_limited_alert("lp_empty", "ℹ️ 检测到主策略 LP 流动性为 0（已撤池），对冲停止。", 3600)
            return

        hl = self.get_hl_eth_state()
        eth_mark = float(hl["mark_px"])
        btc_mark = float(hl.get("btc_mark_px", 0.0) or 0.0)
        lp_m = extract_lp_pool_metrics(lp, eth_mark_px=eth_mark, btc_mark_px=btc_mark)
        active_pair_id = str(lp_m["pair_id"])
        pool_spec = get_lp_pool_spec(active_pair_id)
        is_dual = bool(lp_m["is_dual_volatile"])
        hedge_coins = tuple(lp_m["hedge_coins"])
        is_high_eff = (self.lp_capital_efficiency == "high") or is_dual
        max_lev_cap = 3.6 if is_high_eff else 2.6
        warn_lev_cap = 3.1 if is_high_eff else 2.2

        expected_fund_filter = "" if is_dual else hedge_coins[0]
        if self._last_user_funding_filter != expected_fund_filter:
            self._last_user_funding_fetch_ts = 0.0
            hl = self.get_hl_eth_state(funding_coin=expected_fund_filter)
        target_cross_lev, hl_lev_reason = compute_adaptive_hl_cross_leverage(
            self.hl_cross_leverage_cfg,
            hedged_pct=self.alloc_hedged_pct,
            margin_pct=self.alloc_hl_margin_pct,
            notional_leverage=float(hl["notional_leverage"]),
            is_dual_volatile=is_dual,
        )
        if target_cross_lev != self.hl_cross_leverage:
            self.hl_cross_leverage = target_cross_lev
            self._hl_lev_synced = False
        if self.ensure_hl_cross_leverage(hl, coins=hedge_coins):
            hl = self.get_hl_eth_state(funding_coin="" if is_dual else hedge_coins[0])
            eth_mark = float(hl["mark_px"])
            btc_mark = float(hl.get("btc_mark_px", 0.0) or 0.0)
            lp_m = extract_lp_pool_metrics(lp, eth_mark_px=eth_mark, btc_mark_px=btc_mark)

        lp_btc_amt = float(lp_m["btc_amt"])
        lp_eth_amt = float(lp_m["eth_amt"])
        lp_usdc_amt = float(lp_m["usdc_amt"])
        uni_disp_px = float(lp_m["uni_price_display"])
        ext_ref_disp = float(lp_m["ext_ref_display"])
        price_lower = float(lp_m["price_lower"])
        price_upper = float(lp_m["price_upper"])
        fees_btc = float(lp_m["fees_btc"])
        fees_eth = float(lp_m["fees_eth"])
        fees_usdc = float(lp_m["fees_usdc"])
        lp_val = float(lp_m["lp_value_usd"])
        eth_lp_fees_usd = float(lp_m["fees_usd"])
        target_shorts = lp_m["target_shorts"]

        pos_map = hl["positions"]
        cur_eth_szi = float(pos_map["ETH"]["szi"])
        cur_btc_szi = float(pos_map["BTC"]["szi"])
        delta_eth = (-float(target_shorts.get("ETH", 0.0))) - cur_eth_szi
        delta_btc = (-float(target_shorts.get("BTC", 0.0))) - cur_btc_szi
        delta_eth_usd = abs(delta_eth) * eth_mark
        delta_btc_usd = abs(delta_btc) * btc_mark

        # 若杠铃进攻腿恰好复用当前 LP 对冲币种（通常推荐使用 SOL/PAXG/HYPE），避免被现金牛误认作零星孤儿仓
        bb_coin = self.barbell_coin
        bb_shares_lp = self.barbell_enabled and (bb_coin in hedge_coins)

        if is_dual:
            delta_usd = delta_btc_usd + delta_eth_usd
            active_leg_specs = [
                ("BTC", delta_btc, cur_btc_szi, btc_mark),
                ("ETH", delta_eth, cur_eth_szi, eth_mark),
            ]
        elif pool_spec["base_coin"] == "BTC":
            delta_usd = delta_btc_usd
            active_leg_specs = [("BTC", delta_btc, cur_btc_szi, btc_mark)]
            if abs(cur_eth_szi) * eth_mark >= 10.5 and not (self.barbell_enabled and bb_coin == "ETH"):
                active_leg_specs.append(("ETH", delta_eth, cur_eth_szi, eth_mark))
        else:
            delta_usd = delta_eth_usd
            active_leg_specs = [("ETH", delta_eth, cur_eth_szi, eth_mark)]
            if abs(cur_btc_szi) * btc_mark >= 10.5 and not (self.barbell_enabled and bb_coin == "BTC"):
                active_leg_specs.append(("BTC", delta_btc, cur_btc_szi, btc_mark))

        arb_gas_eth = 0.0
        arb_idle_usdc = 0.0
        arb_idle_usdt = 0.0
        arb_idle_weth = 0.0
        arb_idle_wbtc = 0.0
        if self.arb_account:
            arb_gas_eth = self.w3.eth.get_balance(self.arb_account.address) / 1e18
            idle_usdc_raw, usdc_dec = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            arb_idle_usdc = idle_usdc_raw / (10 ** usdc_dec)
            idle_usdt_raw, usdt_dec = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)
            arb_idle_usdt = idle_usdt_raw / (10 ** usdt_dec)
            idle_weth_raw, weth_dec = get_erc20_balance(self.w3, ARB_WETH, self.arb_account.address)
            arb_idle_weth = idle_weth_raw / (10 ** weth_dec)
            idle_wbtc_raw, wbtc_dec = get_erc20_balance(self.w3, ARB_WBTC, self.arb_account.address)
            arb_idle_wbtc = idle_wbtc_raw / (10 ** wbtc_dec)
            arb_gas_usd = arb_gas_eth * eth_mark
            if self.auto_gas_topup and not self.dry_run and arb_gas_eth >= 0.00008 and arb_gas_usd < self.gas_min_usd:
                now_gas_ts = time.time()
                if (now_gas_ts - self.last_gas_topup_ts) >= 3600 and (hl["margin_ratio"] < 0.65 or arb_gas_usd < 2.5) and arb_idle_usdc >= 12.0:
                    try:
                        spent_usdc = ensure_arbitrum_gas_eth(
                            self.w3,
                            self.arb_account,
                            eth_mark,
                            gas_min_usd=self.gas_min_usd,
                            gas_target_usd=self.gas_target_usd,
                            min_keep_usdc=8.0,
                            dry_run=False,
                        )
                        if spent_usdc > 0:
                            self.last_gas_topup_ts = now_gas_ts
                            arb_gas_eth = self.w3.eth.get_balance(self.arb_account.address) / 1e18
                            idle_usdc_raw, usdc_dec = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
                            arb_idle_usdc = idle_usdc_raw / (10 ** usdc_dec)
                            if self.initial_capital_usd > spent_usdc + 20.0:
                                self.initial_capital_usd = round(self.initial_capital_usd - spent_usdc, 2)
                                update_env_file({"INITIAL_CAPITAL_USD": f"{self.initial_capital_usd:.2f}"})
                            send_tg(
                                f"⛽ <b>Arbitrum ETH Gas 已全自动补充</b>\n"
                                f"自动将 <code>${spent_usdc:.2f} USDC</code> 换为原生 ETH，当前 Gas 余额约 ${arb_gas_eth * eth_mark:.2f}"
                            )
                    except Exception as gas_err:
                        logger.warning(f"⚠️ 24h 自动补充 Gas 异常: {gas_err}")
            if arb_gas_eth < 0.0003:
                self.rate_limited_alert(
                    "low_gas",
                    f"⛽ <b>Arbitrum ETH Gas 余额偏低</b>: 当前仅 {arb_gas_eth:.5f} ETH (${arb_gas_usd:.2f})。",
                    14400,
                )

        arb_idle_total_usd = arb_idle_usdc + arb_idle_usdt + arb_idle_weth * eth_mark + arb_idle_wbtc * btc_mark
        stable_state = self.inspect_stable_pool()
        stable_val_usd = float(stable_state.get("value_usd", 0.0))
        stable_fees_usd = float(stable_state.get("unclaimed_fees_usd", 0.0))
        total_unclaimed_fees_usd = eth_lp_fees_usd + stable_fees_usd
        total_portfolio_usd = stable_val_usd + lp_val + total_unclaimed_fees_usd + hl["account_val"] + arb_idle_total_usd

        baseline_cap = self.initial_capital_usd if self.initial_capital_usd > 0 else total_portfolio_usd
        net_pnl_usd = total_portfolio_usd - baseline_cap
        net_pnl_pct = (net_pnl_usd / baseline_cap * 100.0) if baseline_cap > 0 else 0.0

        adaptive_reserve_usd, idle_reserve_reason = compute_adaptive_idle_reserve_usd(
            total_portfolio_usd, self.idle_reserve_cfg
        )
        self.idle_usdc_reserve_usd = adaptive_reserve_usd

        lp_range_width_pct = (
            ((price_upper - price_lower) / (price_upper + price_lower))
            if (price_upper > price_lower > 0)
            else None
        )
        effective_threshold, threshold_reason = compute_adaptive_rebalance_threshold(
            total_portfolio_usd=total_portfolio_usd,
            lp_val_usd=lp_val,
            config_value=self.rebalance_threshold_cfg,
            lp_range_width_pct=lp_range_width_pct,
            trades_24h=len(self.trade_timestamps_24h),
            annual_funding_pct=hl["annual_funding"] * 100.0,
        )

        if is_dual:
            lp_desc = f"{lp_btc_amt:.5f} BTC + {lp_eth_amt:.4f} ETH"
            range_desc = f"[{price_lower:.3f}, {price_upper:.3f}] BTC/ETH"
            short_desc = f"{cur_btc_szi:.5f} BTC / {cur_eth_szi:.4f} ETH"
            bias_desc = f"{delta_btc:+.5f} BTC / {delta_eth:+.4f} ETH (${delta_usd:.2f}"
        elif pool_spec["base_coin"] == "BTC":
            lp_desc = f"{lp_btc_amt:.5f} BTC + {lp_usdc_amt:.2f} USDC"
            range_desc = f"[${price_lower:.0f}, ${price_upper:.0f}]"
            short_desc = f"{cur_btc_szi:.5f} BTC"
            bias_desc = f"{delta_btc:+.5f} BTC (${delta_usd:.2f}"
        else:
            lp_desc = f"{lp_eth_amt:.4f} ETH + {lp_usdc_amt:.2f} USDC"
            range_desc = f"[${price_lower:.0f}, ${price_upper:.0f}]"
            short_desc = f"{cur_eth_szi:.4f} ETH"
            bias_desc = f"{delta_eth:+.4f} ETH (${delta_usd:.2f}"

        margin_note = (
            f"{hl['margin_ratio']*100:.1f}% (总含逐仓${hl['isolated_margin_used']:.0f}={hl['total_margin_ratio']*100:.1f}%)"
            if hl.get("isolated_margin_used", 0.0) > 1.0
            else f"{hl['margin_ratio']*100:.1f}%"
        )
        logger.info(
            f"[巡检 · {pool_spec['label']}] 总资产=${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%) | "
            f"LP={lp_desc} (InRange={lp['in_range']}, 区间={range_desc}) | "
            f"HL空单={short_desc} (净值=${hl['account_val']:.2f}, 保证金={margin_note}) | "
            f"偏差={bias_desc}, 阈值=${effective_threshold:.2f})"
        )

        oor_direction: Optional[str] = None
        if not lp["in_range"] and price_upper > price_lower > 0 and uni_disp_px > 0 and not is_dual:
            if uni_disp_px < price_lower:
                oor_direction = "DOWN"
            elif uni_disp_px > price_upper:
                oor_direction = "UP"

        if self.was_in_range and not lp["in_range"]:
            if is_dual:
                direction = f"BTC/ETH 汇率超出区间 ([{price_lower:.3f}, {price_upper:.3f}]，当前 {uni_disp_px:.3f})"
            elif oor_direction == "UP":
                direction = f"上涨突破上限（已全部变为 USDC，等待 {self.out_of_range_confirm_sec // 60} 分钟快速重开恢复收租）"
            else:
                direction = f"下跌跌破下限（已全部变为现货并由 HL 空单 1:1 零无常锁死，延后 {self.down_oor_confirm_sec // 60} 分钟确认再重开防磨损）"
            auto_hint = (
                "已启用无人值守自适应防磨损重开保护。"
                if self.auto_recenter
                else "若需重新锚定新价格区间，可在服务器运行: <code>python3 bot.py --recenter</code>"
            )
            send_tg(
                f"🔔 <b>{pool_spec['label']} 池子已出圈！</b>\n"
                f"方向: {direction}\n"
                f"当前标价: {uni_disp_px:.4g}\n"
                f"{auto_hint}"
            )
        self.was_in_range = lp["in_range"]

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.last_heartbeat_date:
            send_tg(
                f"📊 <b>每日运行心跳 ({today})</b>\n"
                f"主策略池: {pool_spec['label']} ({self.lp_capital_efficiency})\n"
                f"模式: {'模拟 DRY_RUN' if self.dry_run else '实盘 LIVE'}\n"
                f"总资产估值: ${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%)\n"
                f"LP 价值: ${lp_val:.2f} (InRange={lp['in_range']})\n"
                f"HL 净值: ${hl['account_val']:.2f} | 空单: {short_desc}\n"
                f"资金费率(年化): {hl['annual_funding']*100:+.2f}%"
            )
            self.last_heartbeat_date = today

        is_reducing_short = any((d > 0 and s < 0 and abs(d) * px >= 10.5) for (_, d, s, px) in active_leg_specs)
        if not is_reducing_short:
            if pool_spec["base_coin"] == "BTC":
                is_reducing_short = delta_btc > 0 and cur_btc_szi < 0
            else:
                is_reducing_short = delta_eth > 0 and cur_eth_szi < 0

        guard_status = self.check_circuit_breakers(
            uni_disp_px,
            hl,
            is_reducing_short=is_reducing_short,
            ref_disp_px=ext_ref_disp,
            warn_lev_cap=warn_lev_cap,
        )

        now_ts = time.time()
        if (now_ts - self._cached_target_range_ts) >= 900 or self._cached_target_range_pct is None:
            try:
                t_bounds = fetch_adaptive_eth_range_bounds(
                    self.eth_range_cfg,
                    profile=self.eth_range_profile,
                    annual_funding_pct=hl["annual_funding"] * 100.0,
                    funding_guard_enabled=self.eth_range_funding_guard,
                    pool_pair=active_pair_id,
                )
                self._cached_target_range_bounds = t_bounds
                self._cached_target_range_pct = float(t_bounds["sym_pct"])
                self._cached_target_range_reason = str(t_bounds["reason"])
                self._cached_target_range_ts = now_ts
            except Exception:
                pass

        self.recenter_timestamps_24h = [t for t in self.recenter_timestamps_24h if now_ts - t < 86400]
        self.hl_order_exec_24h = [(ts, m, sv) for (ts, m, sv) in self.hl_order_exec_24h if (now_ts - ts) < 86400]
        self.price_history = [(ts, px) for (ts, px) in self.price_history if now_ts - ts <= 7200]
        self.price_history.append((now_ts, float(ext_ref_disp if ext_ref_disp > 0 else eth_mark)))
        recent_30m = [px for (ts, px) in self.price_history if now_ts - ts <= 1800]
        if len(recent_30m) >= 2:
            min_30m = min(recent_30m)
            max_30m = max(recent_30m)
            price_move_30m_pct = ((max_30m - min_30m) / min_30m) if min_30m > 0 else 0.0
        else:
            price_move_30m_pct = 0.0
        if len(self.price_history) >= 2:
            min_2h = min(px for _, px in self.price_history)
            max_2h = max(px for _, px in self.price_history)
            price_move_2h_pct = ((max_2h - min_2h) / min_2h) if min_2h > 0 else 0.0
        else:
            price_move_2h_pct = 0.0

        price_divergence = abs(uni_disp_px - ext_ref_disp) / ext_ref_disp if ext_ref_disp > 0 else 0.0
        primary_delta = delta_btc if (pool_spec["base_coin"] == "BTC" and not is_dual) else delta_eth
        proposed_trade_side = "BUY" if primary_delta > 0 else "SELL"

        oor_edge_distance_pct: Optional[float] = None
        if not lp["in_range"] and price_upper > price_lower > 0 and uni_disp_px > 0:
            if uni_disp_px < price_lower:
                oor_edge_distance_pct = max(0.0, (price_lower - uni_disp_px) / price_lower)
            elif uni_disp_px > price_upper:
                oor_edge_distance_pct = max(0.0, (uni_disp_px - price_upper) / price_upper)

        downside_hold_sec = None if is_dual else self.down_oor_confirm_sec
        decision = evaluate_autonomous_risk(
            now_ts=now_ts,
            lp_in_range=bool(lp["in_range"]),
            lp_val_usd=lp_val,
            delta_usd=delta_usd,
            effective_threshold_usd=effective_threshold,
            stable_present=bool(stable_state.get("nft_id")),
            stable_in_range=bool(stable_state.get("in_range", True)),
            stable_price=float(stable_state.get("price", 1.0) or 1.0),
            price_divergence=price_divergence,
            margin_ratio=float(hl["margin_ratio"]),
            arb_idle_usdc=arb_idle_usdc,
            out_of_range_since=self.out_of_range_since,
            stable_oor_since=self.stable_oor_since,
            severe_depeg_streak=self.severe_depeg_streak,
            severe_div_since=self.severe_div_since,
            last_recenter_ts=self.last_recenter_ts,
            recenter_count_24h=len(self.recenter_timestamps_24h),
            last_trade_ts=self.last_trade_ts,
            trades_24h_count=len(self.trade_timestamps_24h),
            last_margin_rescue_ts=self.last_margin_rescue_ts,
            notional_leverage=float(hl["notional_leverage"]),
            liq_distance_pct=hl["liq_distance_pct"],
            price_move_30m_pct=price_move_30m_pct,
            price_move_2h_pct=price_move_2h_pct,
            is_reducing_short=is_reducing_short,
            proposed_trade_side=proposed_trade_side,
            last_trade_side=self.last_trade_side,
            pending_hedge_since=self.pending_hedge_since,
            auto_recenter_enabled=self.auto_recenter,
            auto_black_swan_enabled=self.auto_black_swan_exit,
            out_of_range_confirm_sec=self.out_of_range_confirm_sec,
            stable_oor_confirm_sec=self.stable_oor_confirm_sec,
            recenter_cooldown_sec=self.recenter_cooldown_sec,
            max_daily_recenters=self.max_daily_recenters,
            cooldown_seconds=self.cooldown_seconds,
            max_daily_trades=self.max_daily_trades,
            max_price_divergence=self.max_price_divergence,
            margin_rescue_ratio=self.auto_margin_rescue_ratio,
            margin_emergency_ratio=self.auto_margin_emergency_ratio,
            oor_edge_distance_pct=oor_edge_distance_pct,
            oor_direction=oor_direction,
            downside_oor_confirm_sec=downside_hold_sec,
            max_notional_leverage=max_lev_cap,
        )

        self.out_of_range_since = decision["out_of_range_since"]
        self.stable_oor_since = decision["stable_oor_since"]
        self.severe_depeg_streak = decision["severe_depeg_streak"]
        self.severe_div_since = decision["severe_div_since"]
        self.pending_hedge_since = decision["pending_hedge_since"]
        effective_oor_sec = int(decision.get("effective_oor_confirm_sec") or self.out_of_range_confirm_sec)

        # 1. 黑天鹅最高优先级全自动避险撤离
        if decision["emergency_reason"]:
            self.auto_emergency_exit(decision["emergency_reason"])
            return

        # 2. 暴涨保证金高危自动跨链追保
        if decision["rescue_deposit_usdc"] >= 10.0:
            try:
                self.auto_margin_rescue(decision["rescue_deposit_usdc"])
            except Exception as e:
                logger.warning(f"⚠️ 自动跨链追保执行提示: {e}")

        if decision["shock_hold"] and not lp["in_range"]:
            logger.info(
                f"🛡️ [剧烈行情冲击刹车] 近 30m 振幅 {price_move_30m_pct*100:.1f}% (>= 8%) 或 2h 振幅 {price_move_2h_pct*100:.1f}% (>= 12%)，暂停重开 LP，锁死 1:1 零无常损失对冲态。"
            )
        if decision.get("oor_hysteresis_hold") and not lp["in_range"]:
            logger.info(
                f"🛡️ [边缘迟滞防抖] 当前仅贴边出圈 {(oor_edge_distance_pct or 0)*100:.2f}% (< 0.30%)，暂缓计时以防临界摩擦误重开。"
            )
        if decision.get("downside_lock_hold") and not lp["in_range"]:
            elapsed_s = int(now_ts - self.out_of_range_since) if self.out_of_range_since else 0
            logger.info(
                f"🔒 [下破零IL锁死护持] 价格跌破区间下沿，现货由空单 1:1 锁住收益无穿损，下破重开延至 {effective_oor_sec // 60} 分钟 ({elapsed_s}s/{effective_oor_sec}s)"
            )

        # 3. 持续出圈确认 OR 旧宽区间显著宽于当前目标 (>=1.65x 且非高波、运行>=6h 且 48h 内可回本) 时收窄提效
        should_tighten_legacy_band = False
        tighten_econ: Optional[Dict[str, Any]] = None
        cur_annual_vol = float((self._cached_target_range_bounds or {}).get("annual_vol_pct") or 0.0)
        since_settle_sec = now_ts - max(self.last_recenter_ts, self.started_at_ts)
        if (
            self.auto_recenter
            and not decision["shock_hold"]
            and should_tighten_inrange_band(
                lp_in_range=bool(lp["in_range"]),
                cur_width_pct=lp_range_width_pct,
                target_width_pct=self._cached_target_range_pct,
                annual_vol_pct=cur_annual_vol,
                since_last_recenter_sec=since_settle_sec,
                min_settle_sec=max(float(self.recenter_cooldown_sec), 21600.0),
                min_width_ratio=1.65,
            )
            and price_divergence <= self.max_price_divergence
            and len(self.recenter_timestamps_24h) < self.max_daily_recenters
        ):
            tighten_econ = evaluate_recenter_economics(
                lp_val_usd=lp_val,
                cur_width_pct=lp_range_width_pct,
                target_width_pct=self._cached_target_range_pct,
                est_hl_align_usd=delta_usd,
            )
            should_tighten_legacy_band = bool(tighten_econ["worth_it"])
            if not should_tighten_legacy_band:
                logger.info(f"ℹ️ [经济账拦截收窄] {tighten_econ['reason']}，暂保留当前区间继续收租。")

        if (decision["recenter_eth"] or should_tighten_legacy_band) and not _reentered:
            reason_txt = (
                f"持续出圈 {effective_oor_sec // 60} 分钟自动重开"
                if decision["recenter_eth"]
                else f"区间收窄集中提效 (±{lp_range_width_pct*100:.1f}% -> ±{self._cached_target_range_pct*100:.1f}% | {tighten_econ['reason'] if tighten_econ else ''})"
            )
            try:
                self.recenter_range(trigger_source=reason_txt)
                self.run_once(_reentered=True)
                return
            except Exception as e:
                logger.exception(f"自动重开 {pool_spec['label']} LP 区间失败: {e}")
                self.rate_limited_alert("auto_recenter_err", f"⚠️ <b>自动重开 {pool_spec['label']} LP 失败</b>: <code>{str(e)[:180]}</code>", 1800)

        # 4. 稳健池：若已取消稳健池配比 (0%) 且链上仍有存量稳健池，自动撤池换回 USDC 集中资金；否则正常自愈偏离
        if self.alloc_stable_pct <= 0 and self.stable_nft_id > 0:
            if (
                not _reentered
                and not self.dry_run
                and self.arb_account
                and guard_status == "OK"
                and not decision["shock_hold"]
                and arb_gas_eth >= 0.0003
            ):
                try:
                    if self.maybe_unwind_legacy_stable_pool():
                        idle_usdc_raw, usdc_dec = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
                        arb_idle_usdc = idle_usdc_raw / (10 ** usdc_dec)
                        idle_usdt_raw, usdt_dec = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)
                        arb_idle_usdt = idle_usdt_raw / (10 ** usdt_dec)
                        arb_idle_total_usd = arb_idle_usdc + arb_idle_usdt + arb_idle_weth * eth_mark + arb_idle_wbtc * btc_mark
                        stable_state = {}
                        stable_val_usd = 0.0
                        stable_fees_usd = 0.0
                except Exception as uw_err:
                    logger.warning(f"⚠️ 自动合并稳健池资金提示: {uw_err}")
        elif decision["recenter_stable"] and not _reentered:
            try:
                self.recenter_stable_pool()
            except Exception as e:
                logger.warning(f"⚠️ 自动重铸稳定币底池提示: {e}")

        # 5. 震荡防锯齿缓冲 + 对冲调仓（支持单腿与 BTC+ETH 双腿动态对齐）
        if decision["hedge_action"] in ("NORMAL", "EMERGENCY_FAST"):
            is_emergency = decision["hedge_action"] == "EMERGENCY_FAST"
            if is_emergency:
                logger.warning(f"⚡ [突发大偏差快速对冲] 偏差 ${delta_usd:.2f} 触发紧急通道（跳过常规冷却与缓冲）")
            for sym, d_coin, cur_szi_coin, mark_coin in active_leg_specs:
                if bb_shares_lp and sym == bb_coin:
                    # 复用同币种时跳过直接覆盖，统一在下方杠铃状态机合并净仓位
                    continue
                if abs(d_coin) * mark_coin < 10.5:
                    continue
                leg_is_buy = d_coin > 0
                leg_reduce_only = (cur_szi_coin < 0) if leg_is_buy else False
                leg_trade_sz = min(d_coin, abs(cur_szi_coin)) if (leg_is_buy and leg_reduce_only) else abs(d_coin)
                leg_is_reducing = leg_is_buy and leg_reduce_only
                urgent_slip = max(self.max_slippage, 0.012) if (is_emergency or leg_is_reducing) else None
                use_maker_now = self.hl_maker_first and not is_emergency and not (leg_is_reducing and hl["margin_ratio"] >= 0.65)
                self.execute_hl_order(
                    leg_is_buy,
                    leg_trade_sz,
                    mark_coin,
                    leg_reduce_only,
                    slippage_override=urgent_slip,
                    prefer_maker=use_maker_now,
                    exec_reason="EMERGENCY_FAST" if is_emergency else "NORMAL",
                    coin=sym,
                )
        elif decision.get("anti_whipsaw_hold"):
            logger.info(
                f"🛡️ [震荡防锯齿缓冲] {decision.get('anti_whipsaw_reason', '缓冲过滤中')} | "
                f"偏差=${delta_usd:.2f} (本次执行门槛=${decision.get('required_threshold_usd', effective_threshold):.2f})"
            )
        elif guard_status == "OK" and delta_usd >= effective_threshold:
            logger.info(f"偏差 ${delta_usd:.2f} >= ${effective_threshold:.2f}，等待冷却或限额保护。")

        # 6. 双池独立自动利滚利复投（区间内且累计待领手续费 >= 门槛且各自满足冷却即复投，绝不挪用追保备用金）
        if (
            self.auto_compound
            and not _reentered
            and (self.arb_account or self.dry_run)
            and guard_status == "OK"
            and not decision["shock_hold"]
            and not decision["recenter_eth"]
            and not decision["recenter_stable"]
            and (self.dry_run or arb_gas_eth >= 0.00025)
        ):
            try:
                if (
                    lp["in_range"]
                    and eth_lp_fees_usd >= self.auto_compound_min_usd
                    and (now_ts - self.last_eth_compound_ts) >= self.compound_cooldown_sec
                ):
                    comp_usd = compound_v3_position_fees(
                        self.w3,
                        self.arb_account,
                        self.eth_usdc_nft_id,
                        eth_price_usd=eth_mark,
                        min_compound_usd=self.auto_compound_min_usd,
                        dry_run=self.dry_run,
                        btc_price_usd=btc_mark,
                    )
                    if comp_usd > 0:
                        self.last_eth_compound_ts = now_ts
                        if not self.dry_run:
                            append_bot_event({
                                "type": "compound",
                                "pool": active_pair_id.lower(),
                                "nft_id": self.eth_usdc_nft_id,
                                "fees_usd": round(comp_usd, 4),
                            })
                        send_tg(f"🌾 <b>{pool_spec['label']} 手续费自动复投完成</b>\n已将 <code>${comp_usd:.2f}</code> 待领手续费原池复投利滚利。")
                if (
                    stable_state.get("nft_id")
                    and stable_state.get("in_range")
                    and stable_fees_usd >= self.auto_compound_min_usd
                    and (now_ts - self.last_stable_compound_ts) >= self.compound_cooldown_sec
                ):
                    comp_usd = compound_v3_position_fees(
                        self.w3,
                        self.arb_account,
                        int(stable_state["nft_id"]),
                        eth_price_usd=eth_mark,
                        min_compound_usd=self.auto_compound_min_usd,
                        dry_run=self.dry_run,
                        btc_price_usd=btc_mark,
                    )
                    if comp_usd > 0:
                        self.last_stable_compound_ts = now_ts
                        if not self.dry_run:
                            append_bot_event({
                                "type": "compound",
                                "pool": "stable",
                                "nft_id": int(stable_state["nft_id"]),
                                "fees_usd": round(comp_usd, 4),
                            })
                        send_tg(f"🌾 <b>USDC/USDT0 手续费自动复投完成</b>\n已将 <code>${comp_usd:.2f}</code> 稳健手续费原池复投利滚利。")
            except Exception as comp_err:
                logger.warning(f"⚠️ 手续费自动复投提示: {comp_err}")

        # 7. 大额新增本金 / 比例失衡全自动按比例补投 vs 真正小额零钱归集生息
        split_now = compute_barbell_capital_split(
            total_capital_usd=max(0.0, total_portfolio_usd - adaptive_reserve_usd),
            barbell_enabled=self.barbell_enabled,
            barbell_alloc_pct=self.barbell_alloc_pct,
            cash_cow_stable_pct=self.alloc_stable_pct,
            cash_cow_hedged_pct=self.alloc_hedged_pct,
            cash_cow_hl_pct=self.alloc_hl_margin_pct,
        )
        barbell_budget_usd = float(split_now["barbell_budget_usd"])
        deployable_arb_surplus = max(0.0, arb_idle_usdc - adaptive_reserve_usd)
        total_short_notional_now = abs(cur_eth_szi) * eth_mark + abs(cur_btc_szi) * btc_mark
        target_hl_margin_now = max(
            (total_portfolio_usd - adaptive_reserve_usd) * (split_now["effective_total_hl_pct"] / 100.0),
            total_short_notional_now * 0.70 + barbell_budget_usd,
        )
        hl_excess_usd = hl["account_val"] - target_hl_margin_now
        hl_can_bridge = (
            self.arb_account is not None
            and self.arb_account.address.lower() == self.hl_main_addr.lower()
            and hl_excess_usd >= 45.0
            and float(hl.get("withdrawable", 0.0) or 0.0) >= 45.0
        )

        if (
            self.auto_capital_adapt
            and not _reentered
            and not self.dry_run
            and self.arb_account
            and self.eth_usdc_nft_id > 0
            and (self.alloc_stable_pct <= 0 or self.stable_nft_id > 0)
            and guard_status == "OK"
            and not decision["shock_hold"]
            and not decision["recenter_eth"]
            and not decision["recenter_stable"]
            and (now_ts - self.last_auto_topup_ts) >= 900
            and arb_gas_eth >= 0.0003
            and (deployable_arb_surplus >= 35.0 or hl_can_bridge)
        ):
            try:
                from ops import _build_clients, _topup_existing_positions
                logger.info(
                    f"💰 [全自动本金/比例自适应] 检测到可分配新资金/HL盈余 (Arb可配=${deployable_arb_surplus:.2f}, HL可调=${max(0.0, hl_excess_usd):.2f})，"
                    f"自动按 现金牛 {split_now['effective_stable_pct']:g}/{split_now['effective_hedged_lp_pct']:g}/{split_now['effective_cash_cow_hl_pct']:g} + 杠铃 {split_now['barbell_alloc_pct']:g}% 缺口补投并更新本金基准..."
                )
                ctx = _build_clients()
                _topup_existing_positions(
                    ctx,
                    self.stable_nft_id,
                    self.eth_usdc_nft_id,
                    internal_redeploy_usd=self.pending_internal_redeploy_usd,
                )
                self.pending_internal_redeploy_usd = 0.0
                self.last_auto_topup_ts = now_ts
                self.reload_config_from_env(force=True)
                send_tg(
                    f"💰 <b>检测到本金/比例变化并已完成全自动自适应补投</b>\n"
                    f"现金牛比例: {self.alloc_stable_pct:g}/{self.alloc_hedged_pct:g}/{self.alloc_hl_margin_pct:g} | 杠铃进攻: {split_now['barbell_alloc_pct']:g}%\n"
                    f"最新本金基准: <code>${self.initial_capital_usd:.2f}</code>"
                )
                self.run_once(_reentered=True)
                return
            except Exception as adapt_err:
                logger.warning(f"⚠️ 自动按比例补投提示（将在下轮重试）: {adapt_err}")

        # 8. 钱包真正小额零钱溢出 ($10 ~ <$35) 自动归集进活跃 LP 生息（严格保护自适应追保备用金）
        if (
            self.auto_sweep_idle
            and not _reentered
            and self.arb_account
            and guard_status == "OK"
            and not decision["shock_hold"]
            and not decision["recenter_eth"]
            and not decision["recenter_stable"]
            and (now_ts - self.last_sweep_ts) >= 1800
            and (self.dry_run or arb_gas_eth >= 0.0003)
        ):
            try:
                sweep_plan = compute_idle_sweep_plan(
                    arb_idle_usdc=arb_idle_usdc,
                    arb_idle_usdt=arb_idle_usdt,
                    arb_idle_weth=arb_idle_weth,
                    eth_mark_px=eth_mark,
                    idle_usdc_reserve_target=adaptive_reserve_usd,
                    min_sweep_usd=10.0,
                    arb_idle_wbtc=arb_idle_wbtc,
                    btc_mark_px=btc_mark,
                )
                if lp["in_range"] and 10.0 <= sweep_plan["eth_lp_sweep_usd"] < 35.0:
                    swept_eth_usd = sweep_idle_surplus_to_lp(
                        self.w3,
                        self.arb_account,
                        self.eth_usdc_nft_id,
                        eth_price_usd=eth_mark,
                        reserve_usdc_usd=adaptive_reserve_usd,
                        min_sweep_usd=10.0,
                        dry_run=self.dry_run,
                        btc_price_usd=btc_mark,
                    )
                    if swept_eth_usd > 0:
                        self.last_sweep_ts = now_ts
                        send_tg(f"🧲 <b>闲置零钱已自动归集生息</b>\n已将超出 ${adaptive_reserve_usd:.0f} 追保金的 <code>${swept_eth_usd:.2f}</code> 自动投入 {pool_spec['label']} LP。")
                elif stable_state.get("nft_id") and stable_state.get("in_range") and sweep_plan["stable_lp_sweep_usd"] >= 5.0:
                    swept_st_usd = sweep_idle_surplus_to_lp(
                        self.w3,
                        self.arb_account,
                        int(stable_state["nft_id"]),
                        eth_price_usd=eth_mark,
                        reserve_usdc_usd=adaptive_reserve_usd,
                        min_sweep_usd=5.0,
                        dry_run=self.dry_run,
                        btc_price_usd=btc_mark,
                    )
                    if swept_st_usd > 0:
                        self.last_sweep_ts = now_ts
            except Exception as sweep_err:
                logger.warning(f"⚠️ 零钱自动归集生息提示: {sweep_err}")

        # 9. 高收益杠铃策略突破进攻腿（20% 逐仓预算：4h 唐奇安突破 + ATR 硬止损 + 吊灯移动止盈 + 单笔亏35%封顶）
        bb_pos = pos_map.get(bb_coin) or {
            "coin": bb_coin,
            "szi": 0.0,
            "entry_px": 0.0,
            "mark_px": 0.0,
            "unrealized_pnl": 0.0,
            "notional_usd": 0.0,
            "sz_decimals": self.coin_sz_decimals.get(bb_coin, 2),
        }
        bb_mark = float(bb_pos.get("mark_px") or 0.0)
        bb_sz_dec = int(bb_pos.get("sz_decimals") or 2)
        bb_raw_szi = float(bb_pos.get("szi") or 0.0)
        bb_lp_target_szi = -float(target_shorts.get(bb_coin, 0.0) or 0.0) if bb_shares_lp else 0.0
        bb_eval_szi = (bb_raw_szi - bb_lp_target_szi) if bb_shares_lp else bb_raw_szi
        bb_upnl = float(bb_pos.get("unrealized_pnl") or 0.0)
        if bb_shares_lp and abs(bb_raw_szi) > 1e-9:
            bb_upnl = bb_upnl * (abs(bb_eval_szi) / abs(bb_raw_szi)) if abs(bb_eval_szi) > 1e-9 else 0.0

        if (
            self.barbell_enabled
            and (
                (now_ts - self._cached_barbell_ind_ts) >= 900
                or not self._cached_barbell_indicators.get("ready")
                or self._cached_barbell_coin != bb_coin
            )
        ):
            try:
                bb_candles, _ = fetch_barbell_candles_with_fallback(bb_coin)
                if bb_candles:
                    self._cached_barbell_indicators = compute_barbell_indicators(
                        bb_candles, lookback=self.barbell_lookback, atr_period=14
                    )
                    self._cached_barbell_coin = bb_coin
                    self._cached_barbell_ind_ts = now_ts
            except Exception as bb_err:
                logger.warning(f"⚠️ 获取杠铃标的 {bb_coin} 4h 突破通道异常: {bb_err}")

        bb_sig = evaluate_barbell_signal(
            enabled=self.barbell_enabled,
            now_ts=now_ts,
            mark_px=bb_mark,
            indicators=self._cached_barbell_indicators,
            budget_usd=barbell_budget_usd,
            leverage=self.barbell_leverage,
            current_szi=bb_eval_szi,
            entry_px=float(bb_pos.get("entry_px") or 0.0),
            unrealized_pnl_usd=bb_upnl,
            peak_px=self.barbell_peak_px,
            trough_px=self.barbell_trough_px,
            stop_px=self.barbell_stop_px,
            cooldown_until_ts=self.barbell_cooldown_until_ts,
            stop_atr_mult=self.barbell_stop_atr,
            trail_atr_mult=self.barbell_trail_atr,
            max_budget_loss_pct=self.barbell_max_loss_pct,
            sz_decimals=bb_sz_dec,
        )
        self.barbell_stop_px = float(bb_sig["stop_px"])
        self.barbell_peak_px = float(bb_sig["peak_px"])
        self.barbell_trough_px = float(bb_sig["trough_px"])
        self.barbell_cooldown_until_ts = float(bb_sig["cooldown_until_ts"])
        self.barbell_last_action = str(bb_sig["action"])
        self.barbell_last_reason = str(bb_sig["reason"])

        if not _reentered and bb_mark > 0:
            desired_net_szi = (bb_lp_target_szi + float(bb_sig["target_szi"])) if bb_shares_lp else float(bb_sig["target_szi"])
            order_delta = desired_net_szi - bb_raw_szi
            if bb_sig["action"] in ("OPEN_LONG", "OPEN_SHORT", "CLOSE_TRAIL", "CLOSE_STOP", "CLOSE_BUDGET_CAP", "CLOSE_DISABLED") or (
                bb_shares_lp and abs(order_delta) * bb_mark >= max(12.0, effective_threshold)
            ):
                if not bb_shares_lp and not self.dry_run and bb_sig["action"] in ("OPEN_LONG", "OPEN_SHORT"):
                    if not self._barbell_lev_synced or (now_ts - self._barbell_lev_sync_ts) >= 1800:
                        try:
                            self.exchange.update_leverage(self.barbell_leverage, bb_coin, is_cross=False)
                            self._barbell_lev_synced = True
                            self._barbell_lev_sync_ts = now_ts
                        except Exception as lerr:
                            logger.warning(f"⚠️ 杠铃 {bb_coin} 逐仓杠杆设置提示: {lerr}")
                if abs(order_delta) * bb_mark >= 11.0:
                    bb_is_buy = order_delta > 0
                    bb_is_closing = bb_sig["action"].startswith("CLOSE_")
                    bb_sz = round_barbell_sz(abs(order_delta), bb_sz_dec)
                    if bb_sz * bb_mark >= 10.5:
                        logger.info(f"⚔️ [杠铃突破腿 · {bb_coin}] {bb_sig['action']}: {bb_sig['reason']}")
                        self.execute_hl_order(
                            bb_is_buy,
                            bb_sz,
                            bb_mark,
                            reduce_only=(bb_is_closing and not bb_shares_lp),
                            slippage_override=max(self.max_slippage, 0.012) if bb_is_closing else None,
                            prefer_maker=self.hl_maker_first and not bb_is_closing,
                            exec_reason="EMERGENCY_FAST" if bb_is_closing else "NORMAL",
                            coin=bb_coin,
                        )
                        send_tg(
                            f"⚔️ <b>杠铃突破进攻腿信号执行 ({bb_coin})</b>\n"
                            f"动作: <code>{bb_sig['action']}</code>\n"
                            f"详情: {bb_sig['reason']}\n"
                            f"独立预算: ${barbell_budget_usd:.2f} | 杠杆: {self.barbell_leverage}x"
                        )

        maker_orders_24h = sum(1 for _, mode, _ in self.hl_order_exec_24h if mode == "MAKER_ALO")
        maker_saved_usd_24h = round(sum(sv for _, _, sv in self.hl_order_exec_24h), 4)
        cur_bounds = self._cached_target_range_bounds or {}
        primary_hl = pos_map["BTC"] if (not is_dual and pool_spec["base_coin"] == "BTC") else pos_map["ETH"]
        primary_szi = cur_btc_szi if (not is_dual and pool_spec["base_coin"] == "BTC") else cur_eth_szi

        write_state_atomic(
            {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "strategy_mode": "lp_hedge",
                "lp_pool_pair": active_pair_id,
                "mode": "DRY_RUN" if self.dry_run else "LIVE",
                "wallet_address": self.hl_main_addr,
                "guard_status": guard_status,
                "effective_threshold_usd": round(effective_threshold, 2),
                "trades_24h": len(self.trade_timestamps_24h),
                "automation": {
                    "lp_pool_pair": active_pair_id,
                    "lp_pool_label": pool_spec["label"],
                    "lp_capital_efficiency": self.lp_capital_efficiency,
                    "down_oor_confirm_sec": self.down_oor_confirm_sec,
                    "effective_oor_confirm_sec": effective_oor_sec,
                    "downside_lock_hold": bool(decision.get("downside_lock_hold")),
                    "eth_range_cfg": self.eth_range_cfg,
                    "eth_range_profile": self.eth_range_profile,
                    "eth_range_funding_guard": self.eth_range_funding_guard,
                    "eth_range_trend_bias": str(cur_bounds.get("trend_bias") or "NEUTRAL"),
                    "eth_range_lower_pct": round(float(cur_bounds.get("lower_pct") or lp_range_width_pct or 0.06) * 100, 2),
                    "eth_range_upper_pct": round(float(cur_bounds.get("upper_pct") or lp_range_width_pct or 0.06) * 100, 2),
                    "hl_maker_first": self.hl_maker_first,
                    "maker_orders_24h": maker_orders_24h,
                    "maker_saved_usd_24h": maker_saved_usd_24h,
                    "active_rpc_host": _mask_rpc_url(self.active_rpc_url),
                    "rebalance_threshold_cfg": self.rebalance_threshold_cfg,
                    "effective_threshold_reason": threshold_reason,
                    "idle_reserve_cfg": self.idle_reserve_cfg,
                    "adaptive_reserve_usd": round(adaptive_reserve_usd, 2),
                    "idle_reserve_reason": idle_reserve_reason,
                    "hl_cross_leverage_cfg": self.hl_cross_leverage_cfg,
                    "hl_lev_reason": hl_lev_reason,
                    "auto_capital_adapt": self.auto_capital_adapt,
                    "alloc_pcts": {
                        "stable": self.alloc_stable_pct,
                        "hedged_lp": self.alloc_hedged_pct,
                        "hl_margin": self.alloc_hl_margin_pct,
                    },
                    "stable_range_pct": round(self.stable_range_pct * 100, 3),
                    "auto_compound": self.auto_compound,
                    "auto_compound_min_usd": round(self.auto_compound_min_usd, 2),
                    "auto_sweep_idle": self.auto_sweep_idle,
                    "auto_recenter": self.auto_recenter,
                    "auto_black_swan_exit": self.auto_black_swan_exit,
                    "anti_whipsaw_hold": bool(decision.get("anti_whipsaw_hold")),
                    "anti_whipsaw_reason": str(decision.get("anti_whipsaw_reason") or ""),
                    "oor_hysteresis_hold": bool(decision.get("oor_hysteresis_hold")),
                    "pre_recenter_hold": bool(decision.get("pre_recenter_hold")),
                    "required_threshold_usd": float(decision.get("required_threshold_usd") or effective_threshold),
                    "last_trade_side": self.last_trade_side or "",
                    "shock_hold": bool(decision["shock_hold"]),
                    "price_move_30m_pct": round(price_move_30m_pct * 100, 2),
                    "price_move_2h_pct": round(price_move_2h_pct * 100, 2),
                    "out_of_range_seconds": int(now_ts - self.out_of_range_since) if self.out_of_range_since else 0,
                    "out_of_range_confirm_sec": self.out_of_range_confirm_sec,
                    "recenters_24h": len(self.recenter_timestamps_24h),
                    "margin_rescue_ratio_pct": round(self.auto_margin_rescue_ratio * 100, 1),
                    "margin_emergency_ratio_pct": round(self.auto_margin_emergency_ratio * 100, 1),
                },
                "barbell": {
                    "enabled": self.barbell_enabled,
                    "coin": bb_coin,
                    "alloc_pct": float(split_now["barbell_alloc_pct"]),
                    "cash_cow_pct": float(split_now["cash_cow_pct"]),
                    "budget_usd": round(barbell_budget_usd, 2),
                    "leverage": self.barbell_leverage,
                    "isolated_mode": not bb_shares_lp,
                    "status": str(bb_sig["status"]),
                    "action": self.barbell_last_action,
                    "reason": self.barbell_last_reason,
                    "szi": round(bb_eval_szi, 5),
                    "entry_px": round(float(bb_pos.get("entry_px") or 0.0), 4),
                    "mark_px": round(bb_mark, 4),
                    "notional_usd": round(abs(bb_eval_szi) * bb_mark, 2),
                    "unrealized_pnl": round(bb_upnl, 2),
                    "stop_px": round(self.barbell_stop_px, 4),
                    "peak_px": round(self.barbell_peak_px, 4),
                    "trough_px": round(self.barbell_trough_px, 4),
                    "cooldown_until_ts": round(self.barbell_cooldown_until_ts, 0),
                    "donchian_high": round(float(self._cached_barbell_indicators.get("donchian_high") or 0.0), 4),
                    "donchian_low": round(float(self._cached_barbell_indicators.get("donchian_low") or 0.0), 4),
                    "atr_pct": round(float(self._cached_barbell_indicators.get("atr_pct") or 0.0), 2),
                    "trend_bias": str(self._cached_barbell_indicators.get("trend_bias") or "NEUTRAL"),
                },
                "pnl": {
                    "initial_capital_usd": round(baseline_cap, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "net_pnl_pct": round(net_pnl_pct, 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["unrealized_pnl"], 2),
                    "total_unclaimed_fees_usd": round(total_unclaimed_fees_usd, 4),
                    "eth_lp_fees_usd": round(eth_lp_fees_usd, 4),
                    "stable_pool_fees_usd": round(stable_fees_usd, 4),
                    "hl_unrealized_pnl_usd": round(hl["unrealized_pnl"], 2),
                    "barbell_unrealized_pnl_usd": round(bb_upnl, 2),
                    "arb_gas_eth": round(arb_gas_eth, 5),
                    "arb_idle_usdc": round(arb_idle_usdc, 2),
                    "arb_idle_usdt": round(arb_idle_usdt, 2),
                    "arb_idle_weth": round(arb_idle_weth, 6),
                    "arb_idle_wbtc": round(arb_idle_wbtc, 8),
                    "arb_idle_total_usd": round(arb_idle_total_usd, 2),
                },
                "uniswap": {
                    "nft_id": self.eth_usdc_nft_id,
                    "pair": active_pair_id,
                    "label": pool_spec["label"],
                    "btc_amt": round(lp_btc_amt, 7),
                    "eth_amt": round(lp_eth_amt, 6),
                    "usdc_amt": round(lp_usdc_amt, 2),
                    "lp_value_usd": round(lp_val, 2),
                    "eth_price": round(uni_disp_px, 4 if is_dual else 2),
                    "price_lower": round(price_lower, 4 if is_dual else 2),
                    "price_upper": round(price_upper, 4 if is_dual else 2),
                    "in_range": lp["in_range"],
                    "unclaimed_fees_btc": round(fees_btc, 8),
                    "unclaimed_fees_eth": round(fees_eth, 6),
                    "unclaimed_fees_usdc": round(fees_usdc, 4),
                },
                "stable_pool": stable_state,
                "hyperliquid": {
                    "account_val": round(hl["account_val"], 2),
                    "lp_account_val": round(hl.get("lp_account_val", hl["account_val"]), 2),
                    "margin_ratio_pct": round(hl["margin_ratio"] * 100, 2),
                    "total_margin_ratio_pct": round(hl.get("total_margin_ratio", hl["margin_ratio"]) * 100, 2),
                    "isolated_margin_usd": round(hl.get("isolated_margin_used", 0.0), 2),
                    "notional_leverage": round(hl["notional_leverage"], 2),
                    "cross_leverage_cap": primary_hl.get("lev_val") or self.hl_cross_leverage,
                    "liq_distance_pct": round(hl["liq_distance_pct"] * 100, 1) if hl["liq_distance_pct"] is not None else None,
                    "eth_szi": round(cur_eth_szi, 5),
                    "btc_szi": round(cur_btc_szi, 6),
                    "entry_px": round(primary_hl["entry_px"], 2),
                    "unrealized_pnl": round(hl["unrealized_pnl"], 2),
                    "liquidation_px": round(primary_hl["liquidation_px"], 2) if primary_hl["liquidation_px"] else None,
                    "mark_px": round(eth_mark, 2),
                    "btc_mark_px": round(btc_mark, 2),
                    "annual_funding_pct": round(hl["annual_funding"] * 100, 2),
                    "avg_funding_24h_pct": round(hl["avg_funding_24h_pct"], 2),
                    "funding_24h_usd": hl.get("funding_24h_usd"),
                    "cum_funding_since_open": hl.get("cum_funding_since_open"),
                    "cum_funding_all_time": hl.get("cum_funding_all_time"),
                    "positions": {
                        "ETH": {
                            "szi": round(cur_eth_szi, 5),
                            "entry_px": round(pos_map["ETH"]["entry_px"], 2),
                            "mark_px": round(eth_mark, 2),
                            "unrealized_pnl": round(pos_map["ETH"]["unrealized_pnl"], 2),
                            "liquidation_px": round(pos_map["ETH"]["liquidation_px"], 2) if pos_map["ETH"]["liquidation_px"] else None,
                            "annual_funding_pct": round(pos_map["ETH"]["annual_funding"] * 100, 2),
                        },
                        "BTC": {
                            "szi": round(cur_btc_szi, 6),
                            "entry_px": round(pos_map["BTC"]["entry_px"], 2),
                            "mark_px": round(btc_mark, 2),
                            "unrealized_pnl": round(pos_map["BTC"]["unrealized_pnl"], 2),
                            "liquidation_px": round(pos_map["BTC"]["liquidation_px"], 2) if pos_map["BTC"]["liquidation_px"] else None,
                            "annual_funding_pct": round(pos_map["BTC"]["annual_funding"] * 100, 2),
                        },
                    },
                },
                "delta": {
                    "delta_eth": round(delta_eth, 5),
                    "delta_btc": round(delta_btc, 6),
                    "delta_usd": round(delta_usd, 2),
                },
            }
        )

        # 持久化精简历史曲线样本，供前端盈亏归因折线图与 7 日调仓统计长期使用
        if (now_ts - self.last_history_append_ts) >= 180 or max(self.last_trade_ts, self.last_recenter_ts) > self.last_history_append_ts:
            self.last_history_append_ts = now_ts
            try:
                snap = {
                    "ts": int(now_ts * 1000),
                    "initial_capital_usd": round(baseline_cap, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "hl_unrealized_pnl_usd": round(hl["unrealized_pnl"], 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["unrealized_pnl"], 2),
                    "unclaimed_fees_usd": round(total_unclaimed_fees_usd, 4),
                    "eth_price": round(eth_mark, 2),
                    "btc_price": round(btc_mark, 2),
                    "lp_pool_pair": active_pair_id,
                    "annual_funding_pct": round(hl["annual_funding"] * 100, 2),
                    "trades_24h": len(self.trade_timestamps_24h),
                    "recenters_24h": len(self.recenter_timestamps_24h),
                }
                with open("bot_history.jsonl", "a", encoding="utf-8") as hf:
                    hf.write(json.dumps(snap, ensure_ascii=False) + "\n")
                if os.path.getsize("bot_history.jsonl") > 900_000:
                    with open("bot_history.jsonl", "r", encoding="utf-8") as rf:
                        all_rows = rf.readlines()
                    if len(all_rows) > 3500:
                        with open("bot_history.jsonl", "w", encoding="utf-8") as wf:
                            wf.writelines(all_rows[-2500:])
            except Exception as hist_err:
                logger.debug(f"写入 bot_history.jsonl 忽略非致命异常: {hist_err}")

    def loop(self) -> None:
        send_tg(
            f"🤖 <b>Delta 中性对冲机器人已启动（全自动无人值守护盘）</b>\n"
            f"模式: {'模拟 (DRY_RUN)' if self.dry_run else '实盘 LIVE'} | 主池: {self.lp_pool_spec['label']} ({self.lp_capital_efficiency}) | 区间: {self.eth_range_cfg}\n"
            f"自动重开: {'开启' if self.auto_recenter else '关闭'} | 黑天鹅自动避险: {'开启' if self.auto_black_swan_exit else '关闭'}"
        )
        while True:
            if self.emergency_halted:
                time.sleep(60)
                continue
            try:
                self.run_once()
            except Exception as e:
                logger.exception(f"主循环发生异常: {e}")
                rotated = self._rotate_rpc_if_needed(e)
                if rotated:
                    try:
                        self.run_once()
                        time.sleep(self.poll_interval)
                        continue
                    except Exception as retry_err:
                        logger.warning(f"⚠️ 切换备用 RPC 后重试巡检仍失败: {retry_err}")
                self.rate_limited_alert("loop_err", f"⚠️ <b>机器人运行异常</b>: <code>{str(e)[:200]}</code>", 900)
            time.sleep(self.poll_interval)


if __name__ == "__main__":
    lock_file = None
    if os.name == "posix":
        import fcntl
        lock_file = open("/tmp/hedged_lp_bot.lock", "w")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except IOError:
            print("错误：已有另一个机器人实例正在运行，已阻止重复启动！")
            sys.exit(1)

    bot = AutonomousHedgedLPBot()
    if len(sys.argv) > 1 and sys.argv[1] == "--recenter":
        bot.recenter_range()
    else:
        bot.loop()
