# -*- coding: utf-8 -*-
"""
24 小时机构级 Hyperliquid 纯 Maker 动态波动网格机器人 (grid_bot.py)
核心特性：
  1. WebSocket 亚秒级成交唤醒 + REST 8~10s 自动容灾兜底（零漏单）
  2. 低相关性双币并行分仓（如 ETH + PAXG 黄金 / HYPE），数学级平滑净值回撤
  3. 内密外疏微格距 (1档 0.38%+) + 资金费率套利偏置 + 动态追踪锁盈（不坐过山车）
  4. 多层抗黑天鹅防线：1m/5m 脉冲刹车 + L2 盘口失衡避雷 + -1.75% 预减半仓 + -3.5% 硬止损与冷却后自动恢复
"""

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import eth_account
import requests
from dotenv import load_dotenv
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants
from web3 import Web3

from grid_engine import (
    advance_active_rung_offset,
    allocate_dual_grid_budgets,
    analyze_grid_regime,
    analyze_l2_microstructure,
    build_desired_grid_orders,
    build_hl_fill_key,
    compute_drawdown_throttle,
    compute_dual_weight_shift,
    compute_dynamic_grid_params,
    compute_grid_capital_split,
    evaluate_grid_risk,
    evaluate_halted_recovery,
    evaluate_trailing_profit_lock,
    extract_new_grid_fills,
    fetch_grid_candles_with_fallback,
    fetch_grid_short_candles,
    format_grid_fill_tg_message,
    reconcile_grid_orders,
    round_hl_sz,
    seed_price_history_from_candles,
)
from risk_engine import format_hl_px_value, summarize_hl_funding_entries
from univ3_helpers import (
    ARB_USDC,
    ARB_USDT,
    ARB_WETH,
    build_resilient_arbitrum_web3,
    deposit_usdc_to_hyperliquid,
    get_erc20_balance,
    get_hl_combined_account_state,
    write_state_atomic,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("AutonomousMakerGridBot")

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
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=10,
        )
        if not resp.ok:
            logger.warning(f"Telegram 推送返回异常 ({resp.status_code}): {resp.text[:200]}")
    except Exception as e:
        logger.warning(f"Telegram 推送失败: {e}")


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
    except Exception:
        pass


class AutonomousMakerGridBot:
    def __init__(self) -> None:
        self._env_mtime: float = 0.0
        self.tracks: Dict[str, Dict[str, Any]] = {}
        self.reload_config_from_env(force=True)

        self.arb_priv_key = os.getenv("ARBITRUM_PRIVATE_KEY", "").strip()
        self.arb_account = (
            eth_account.Account.from_key(self.arb_priv_key)
            if not _is_placeholder(self.arb_priv_key)
            else None
        )

        hl_main_raw = os.getenv("HL_MAIN_ADDRESS", "").strip()
        hl_agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()
        if _is_placeholder(hl_main_raw):
            if not self.arb_account:
                raise RuntimeError("请在 .env 中填写 ARBITRUM_PRIVATE_KEY 或 HL_MAIN_ADDRESS")
            self.hl_main_addr = self.arb_account.address
        else:
            self.hl_main_addr = Web3.to_checksum_address(hl_main_raw)

        self._ws_wake_event = threading.Event()
        self._ws_lock = threading.Lock()
        self._ws_last_msg_ts: float = 0.0
        self._ws_last_reconnect_ts: float = 0.0
        self._ws_fill_triggers: int = 0
        self._ws_fill_pending: bool = False
        self._ws_active: bool = False
        self._init_hl_clients()

        if _is_placeholder(hl_agent_key):
            if not self.arb_account or self.hl_main_addr.lower() != self.arb_account.address.lower():
                raise RuntimeError("分离钱包模式下请在 .env 中填写 HL_AGENT_PRIVATE_KEY")
            self.exchange = Exchange(self.arb_account, constants.MAINNET_API_URL)
        else:
            agent_acc = eth_account.Account.from_key(hl_agent_key)
            self.exchange = Exchange(agent_acc, constants.MAINNET_API_URL, account_address=self.hl_main_addr)

        self._universe_meta: Dict[str, Tuple[int, int]] = {}
        self._refresh_universe_meta()

        self.w3 = None
        try:
            rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arbitrum-one-rpc.publicnode.com").strip()
            self.w3, _, _ = build_resilient_arbitrum_web3(primary_url=rpc_url, timeout=12)
        except Exception as e:
            logger.warning(f"Arbitrum 只读钱包余额连接跳过（不影响 HL 网格交易）: {e}")

        self.peak_equity_usd: float = 0.0
        self.halted_reason: Optional[str] = None
        self.halted_since_ts: Optional[float] = None
        self._recovery_lev_until_ts: float = 0.0
        self.trailing_lock_count: int = 0

        self.last_arb_check_ts: float = 0.0
        self.cached_arb_idle: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self.last_fills_fetch_ts: float = 0.0
        self.cached_fills_by_coin: Dict[str, Tuple[int, float, float]] = {}
        self._fills_initialized: bool = False
        self._notified_fill_keys: set = set()
        self.last_funding_fetch_ts: float = 0.0
        self.cached_funding_24h_usd: Optional[float] = None
        self.last_history_append_ts: float = 0.0
        self.last_arb_sweep_ts: float = 0.0
        self.last_alert_ts: Dict[str, float] = {}
        self._fast_poll_active: bool = False

        self._ensure_track(self.coin)
        if self.secondary_coin and self.secondary_coin not in ("NONE", self.coin):
            self._ensure_track(self.secondary_coin)
        self._restore_prior_state()

    def _init_hl_clients(self) -> None:
        """初始化 Hyperliquid Info 客户端，优先开启 WebSocket 秒级推送并保留 REST 容灾"""
        self._ws_last_reconnect_ts = time.time()
        try:
            self.info = Info(constants.MAINNET_API_URL, skip_ws=False)
            self.info.subscribe({"type": "userFills", "user": self.hl_main_addr}, self._on_ws_user_fills)
            self.info.subscribe({"type": "allMids"}, self._on_ws_all_mids)
            self._ws_active = True
            self._ws_last_msg_ts = time.time()
            logger.info("⚡ 已启用 Hyperliquid WebSocket 亚秒级成交通道（断线自动降级 REST）")
        except Exception as e:
            self._ws_active = False
            logger.info(f"ℹ️ WebSocket 通道回退为高速 REST 轮询模式: {e}")
            self.info = Info(constants.MAINNET_API_URL, skip_ws=True)

    def _on_ws_all_mids(self, _msg: Any) -> None:
        with self._ws_lock:
            self._ws_last_msg_ts = time.time()
            self._ws_active = True

    def _on_ws_user_fills(self, msg: Any) -> None:
        now = time.time()
        with self._ws_lock:
            self._ws_last_msg_ts = now
            self._ws_active = True
        try:
            data = msg.get("data") if isinstance(msg, dict) else None
            if not isinstance(data, dict) or data.get("isSnapshot"):
                return
            fills = data.get("fills") or []
            active_coins = {self.coin}
            if self.secondary_coin and self.secondary_coin != "NONE":
                active_coins.add(self.secondary_coin)
            if any(str(f.get("coin") or "").upper() in active_coins for f in fills if isinstance(f, dict)):
                self._ws_fill_triggers += 1
                self._ws_fill_pending = True
                self._ws_wake_event.set()
        except Exception:
            pass

    def _refresh_universe_meta(self) -> None:
        try:
            meta = self.info.meta()
            for a in meta.get("universe", []):
                name = str(a.get("name") or "").upper()
                if name:
                    self._universe_meta[name] = (int(a.get("szDecimals", 4)), int(a.get("maxLeverage", 20)))
        except Exception as e:
            logger.warning(f"读取 Hyperliquid 标的精度失败: {e}")

    def _get_coin_meta(self, coin: str) -> Tuple[int, int]:
        sym = coin.upper()
        if sym not in self._universe_meta:
            self._refresh_universe_meta()
        return self._universe_meta.get(sym, (4, 20))

    def _ensure_track(self, coin: str) -> Dict[str, Any]:
        sym = (coin or "ETH").strip().upper()
        if sym not in self.tracks:
            sz_dec, max_lev = self._get_coin_meta(sym)
            self.tracks[sym] = {
                "coin": sym,
                "sz_decimals": sz_dec,
                "max_asset_lev": max_lev,
                "anchor_px": None,
                "active_rung_offset": 0,
                "prev_szi": None,
                "peak_unrealized_usd": 0.0,
                "out_of_band_since": None,
                "last_recenter_ts": 0.0,
                "cooldown_until_ts": 0.0,
                "open_freeze_until_ts": 0.0,
                "price_history": [],
                "history_seeded": False,
                "cached_regime": {"trend_bias": "NEUTRAL", "regime_style": "BALANCED", "efficiency_ratio": 0.45, "step_pct": 0.01, "annual_vol_pct": 0.0, "atr_4h_pct": 0.014},
                "last_regime_fetch_ts": 0.0,
                "lev_synced": False,
            }
        return self.tracks[sym]

    def _restore_prior_state(self) -> None:
        try:
            if not os.path.exists("bot_state.json"):
                return
            with open("bot_state.json", "r", encoding="utf-8") as f:
                prev = json.load(f)
            if not isinstance(prev, dict) or prev.get("strategy_mode") != "hl_grid":
                return
            root_grid = prev.get("grid")
            if not isinstance(root_grid, dict):
                return
            if str(root_grid.get("coin") or "").strip().upper() != self.coin:
                return
            allowed_coins = {self.coin}
            if self.secondary_coin and self.secondary_coin != "NONE":
                allowed_coins.add(self.secondary_coin)
            peak = float(root_grid.get("peak_equity_usd") or 0.0)
            if peak > 0:
                self.peak_equity_usd = peak

            for g in (root_grid, root_grid.get("secondary_grid")):
                if not isinstance(g, dict):
                    continue
                c_name = str(g.get("coin") or "").strip().upper()
                if not c_name or c_name not in allowed_coins:
                    continue
                tr = self._ensure_track(c_name)
                anc = float(g.get("anchor_px") or 0.0)
                if anc > 0:
                    tr["anchor_px"] = anc
                tr["active_rung_offset"] = int(g.get("active_rung_offset") or 0)
        except Exception:
            pass

    def reload_config_from_env(self, force: bool = False) -> None:
        try:
            mtime = os.path.getmtime(".env") if os.path.exists(".env") else 0.0
        except OSError:
            mtime = 0.0
        if not force and mtime == self._env_mtime:
            return
        self._env_mtime = mtime
        load_dotenv(override=True)

        self.dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
        self.coin = (os.getenv("GRID_COIN", "ETH").strip() or "ETH").upper()
        raw_sec = (os.getenv("GRID_SECONDARY_COIN", "PAXG").strip() or "PAXG").upper()
        self.secondary_coin = raw_sec if raw_sec in ("ETH", "BTC", "HYPE", "SOL", "PAXG") and raw_sec != self.coin else "NONE"
        self.primary_alloc_pct = max(50.0, min(85.0, float(os.getenv("GRID_PRIMARY_ALLOC_PCT", "65") or "65")))
        self.reserve_cfg = (os.getenv("GRID_ARB_RESERVE_USD", "lean").strip() or "lean").lower()
        self.poll_interval = max(6, min(60, int(float(os.getenv("GRID_POLL_SECONDS", "10") or "10"))))
        self.grid_levels = max(2, min(6, int(float(os.getenv("GRID_LEVELS", "5") or "5"))))
        self.max_leverage = max(0.5, min(2.0, float(os.getenv("GRID_MAX_LEVERAGE", "1.5") or "1.5")))
        self.max_drawdown_pct = max(2.5, min(15.0, float(os.getenv("GRID_MAX_DRAWDOWN_PCT", "3.5") or "3.5")))
        self.breakout_confirm_sec = max(60, int(float(os.getenv("GRID_BREAKOUT_CONFIRM_SECONDS", "180") or "180")))
        self.inner_dense = os.getenv("GRID_INNER_DENSE", "true").strip().lower() != "false"
        self.trailing_profit_lock = os.getenv("GRID_TRAILING_LOCK", "true").strip().lower() != "false"
        self.auto_resume = os.getenv("GRID_AUTO_RESUME", "true").strip().lower() != "false"
        self.auto_resume_cooldown_sec = max(1800, int(float(os.getenv("GRID_AUTO_RESUME_SECONDS", "7200") or "7200")))

        step_raw = (os.getenv("GRID_STEP_PCT", "auto").strip() or "auto").lower()
        self.step_override_pct: Optional[float] = None
        if step_raw != "auto":
            try:
                v = float(step_raw)
                if v > 0.2:
                    v /= 100.0
                self.step_override_pct = max(0.0055, min(0.03, v))
            except ValueError:
                self.step_override_pct = None
        init_raw = os.getenv("INITIAL_CAPITAL_USD", "").strip()
        self.initial_capital_usd = float(init_raw) if init_raw else 0.0

        if hasattr(self, "_universe_meta"):
            self._ensure_track(self.coin)
            if self.secondary_coin != "NONE":
                self._ensure_track(self.secondary_coin)

    def rate_limited_alert(self, key: str, msg: str, interval_sec: int = 900) -> None:
        now = time.time()
        if now - self.last_alert_ts.get(key, 0.0) >= interval_sec:
            self.last_alert_ts[key] = now
            send_tg(msg)

    def _fetch_l2_snapshot(self, coin: str, mark_px: float) -> Dict[str, Any]:
        fallback = {
            "best_bid": mark_px * 0.9998,
            "best_ask": mark_px * 1.0002,
            "spread_pct": 0.0004,
            "halt_buy_open": False,
            "halt_sell_open": False,
            "reason": "",
        }
        try:
            r = requests.post(
                f"{constants.MAINNET_API_URL}/info",
                json={"type": "l2Book", "coin": coin},
                timeout=4,
            )
            if not r.ok:
                return fallback
            lv = r.json().get("levels")
            l2 = analyze_l2_microstructure(lv, coin=coin)
            if l2["best_bid"] > 0 and l2["best_ask"] > l2["best_bid"]:
                return l2
        except Exception:
            pass
        return fallback

    def _fetch_hl_portfolio_state(self, active_coins: List[str]) -> Dict[str, Any]:
        hl_combo = get_hl_combined_account_state(self.info, self.hl_main_addr)
        user_state = hl_combo["user_state"]
        meta_and_ctxs = self.info.meta_and_asset_ctxs()
        universe = meta_and_ctxs[0]["universe"]
        ctxs = meta_and_ctxs[1]

        account_val = hl_combo["account_val"]
        margin_used = hl_combo["margin_used"]
        margin_ratio = hl_combo["margin_ratio"]
        open_orders_raw = self.info.open_orders(self.hl_main_addr) or []

        pos_map: Dict[str, Dict[str, Any]] = {}
        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            c_name = str(pos.get("coin") or "").upper()
            if c_name:
                pos_map[c_name] = pos

        coin_states: Dict[str, Dict[str, Any]] = {}
        total_notional = 0.0
        total_unrealized = 0.0
        min_liq_dist: Optional[float] = None

        for sym in active_coins:
            idx = next(i for i, a in enumerate(universe) if str(a.get("name") or "").upper() == sym)
            ctx = ctxs[idx]
            mark_px = float(ctx["markPx"])
            hourly_funding = float(ctx.get("funding", 0.0) or 0.0)
            annual_funding_pct = hourly_funding * 24.0 * 365.0 * 100.0

            pos = pos_map.get(sym, {})
            szi = float(pos.get("szi", 0.0) or 0.0)
            entry_px = float(pos.get("entryPx") or 0.0)
            unrealized_pnl = float(pos.get("unrealizedPnl", 0.0) or 0.0)
            liq_raw = pos.get("liquidationPx")
            liq_px = float(liq_raw) if liq_raw else None
            liq_dist = (abs(liq_px - mark_px) / mark_px) if (liq_px and mark_px > 0) else None
            if liq_dist is not None:
                min_liq_dist = liq_dist if min_liq_dist is None else min(min_liq_dist, liq_dist)

            coin_notional = abs(szi) * mark_px
            total_notional += coin_notional
            total_unrealized += unrealized_pnl
            coin_orders = [o for o in open_orders_raw if str(o.get("coin") or "").upper() == sym]

            coin_states[sym] = {
                "coin": sym,
                "mark_px": mark_px,
                "annual_funding_pct": annual_funding_pct,
                "szi": szi,
                "entry_px": entry_px,
                "unrealized_pnl": unrealized_pnl,
                "liq_px": liq_px,
                "liq_distance_pct": liq_dist,
                "notional_usd": coin_notional,
                "open_orders": coin_orders,
            }

        total_notional_lev = (total_notional / account_val) if account_val > 0 else 0.0
        return {
            "account_val": account_val,
            "margin_used": margin_used,
            "margin_ratio": margin_ratio,
            "total_notional_leverage": total_notional_lev,
            "total_unrealized_pnl": total_unrealized,
            "min_liq_distance_pct": min_liq_dist,
            "coins": coin_states,
            "all_open_orders": open_orders_raw,
        }

    def _fetch_24h_fills_and_funding(
        self,
        active_coins: List[str],
        *,
        force: bool = False,
    ) -> Tuple[Dict[str, Tuple[int, float, float]], Optional[float], List[Tuple[str, Dict[str, Any]]]]:
        now = time.time()
        new_fills: List[Tuple[str, Dict[str, Any]]] = []
        if force or (now - self.last_fills_fetch_ts) >= 25:
            self.last_fills_fetch_ts = now
            try:
                cutoff_ms = int((now - 86400) * 1000)
                fills = self.info.user_fills_by_time(self.hl_main_addr, cutoff_ms) or []
                grouped: Dict[str, List[Dict[str, Any]]] = {c: [] for c in active_coins}
                stats: Dict[str, Tuple[int, float, float]] = {}

                for fl in fills:
                    c_name = str(fl.get("coin") or "").upper()
                    if c_name in grouped:
                        grouped[c_name].append(fl)

                for sym in active_coins:
                    c_fills = grouped[sym]
                    realized = sum(float(fl.get("closedPnl") or 0.0) for fl in c_fills)
                    fees = sum(float(fl.get("fee") or 0.0) for fl in c_fills)
                    stats[sym] = (len(c_fills), round(realized, 4), round(fees, 4))
                    extracted = extract_new_grid_fills(
                        fills=c_fills,
                        coin=sym,
                        seen_keys=self._notified_fill_keys,
                        initialized=self._fills_initialized,
                    )
                    for fl in extracted:
                        new_fills.append((sym, fl))

                self.cached_fills_by_coin = stats
                if not self._fills_initialized:
                    self._fills_initialized = True
                elif len(self._notified_fill_keys) > 600:
                    self._notified_fill_keys = {
                        build_hl_fill_key(fl)
                        for fl in fills
                        if str(fl.get("coin") or "").upper() in grouped
                    }
            except Exception as e:
                logger.debug(f"读取成交明细重试中: {e}")

        if (now - self.last_funding_fetch_ts) >= 600:
            self.last_funding_fetch_ts = now
            try:
                now_ms = int(now * 1000)
                r = requests.post(
                    f"{constants.MAINNET_API_URL}/info",
                    json={"type": "userFunding", "user": self.hl_main_addr, "startTime": now_ms - 86_400_000, "endTime": now_ms},
                    timeout=5,
                )
                if r.ok and isinstance(r.json(), list):
                    fs = summarize_hl_funding_entries(r.json(), now_ms=now_ms, coin=None)
                    self.cached_funding_24h_usd = fs["funding_24h_usd"]
            except Exception:
                pass

        for sym in active_coins:
            if sym not in self.cached_fills_by_coin:
                self.cached_fills_by_coin[sym] = (0, 0.0, 0.0)
        return self.cached_fills_by_coin, self.cached_funding_24h_usd, new_fills

    def _fetch_arb_idle(self, eth_px: float) -> Tuple[float, float, float, float]:
        now = time.time()
        if not self.w3 or (now - self.last_arb_check_ts) < 180:
            return self.cached_arb_idle
        self.last_arb_check_ts = now
        try:
            addr = self.arb_account.address if self.arb_account else self.hl_main_addr
            gas_eth = self.w3.eth.get_balance(addr) / 1e18
            usdc_r, usdc_d = get_erc20_balance(self.w3, ARB_USDC, addr)
            usdt_r, usdt_d = get_erc20_balance(self.w3, ARB_USDT, addr)
            weth_r, _ = get_erc20_balance(self.w3, ARB_WETH, addr)
            usdc_amt = usdc_r / (10 ** usdc_d)
            usdt_amt = usdt_r / (10 ** usdt_d)
            weth_amt = weth_r / 1e18
            eth_ref = eth_px if eth_px > 500 else 1500.0
            idle_total = usdc_amt + usdt_amt + weth_amt * eth_ref
            self.cached_arb_idle = (gas_eth, usdc_amt, idle_total, weth_amt)
        except Exception:
            pass
        return self.cached_arb_idle

    def _cancel_coin_orders(self, coin: str, open_orders: List[Dict[str, Any]]) -> None:
        if not open_orders:
            return
        if self.dry_run:
            logger.info(f"[DRY_RUN] 将撤销 {len(open_orders)} 笔 {coin} 网格挂单")
            return
        for o in open_orders:
            try:
                self.exchange.cancel(coin, int(o["oid"]))
            except Exception as e:
                logger.debug(f"撤单 {coin} #{o.get('oid')} 提示: {e}")

    def _close_fraction_ioc(
        self,
        coin: str,
        sz_decimals: int,
        current_szi: float,
        mark_px: float,
        fraction: float,
        reason: str,
    ) -> bool:
        if abs(current_szi) * mark_px < 10.5 or fraction <= 0:
            return True
        target_sz = round_hl_sz(abs(current_szi) * min(1.0, fraction), sz_decimals)
        if target_sz * mark_px < 10.5:
            target_sz = round_hl_sz(abs(current_szi), sz_decimals)
        is_buy = current_szi < 0
        if self.dry_run:
            limit_px = format_hl_px_value(mark_px * (1.015 if is_buy else 0.985), sz_decimals)
            logger.info(f"[DRY_RUN · {coin} · {reason}] 将平仓 {target_sz} {coin} @ 限价 ${limit_px}")
            return True

        for idx_s, slip in enumerate((0.015, 0.04)):
            limit_px = format_hl_px_value(mark_px * (1.0 + slip if is_buy else 1.0 - slip), sz_decimals)
            logger.warning(f"🛡️ [{coin} · {reason}] 正在市价减仓/平仓 {target_sz} {coin} (限价=${limit_px}, 滑点 {slip*100:.1f}%)...")
            try:
                res = self.exchange.order(
                    coin, is_buy, target_sz, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=True
                )
            except Exception as e:
                logger.warning(f"⚠️ {coin} 减仓请求异常 (滑点 {slip*100:.1f}%): {e}")
                time.sleep(0.4)
                continue

            if res.get("status") != "ok":
                logger.warning(f"⚠️ {coin} 减仓返回非 ok: {res}")
                time.sleep(0.4)
                continue

            statuses = res.get("response", {}).get("data", {}).get("statuses", [])
            rejected = next((st["error"] for st in statuses if isinstance(st, dict) and "error" in st), None)
            if rejected:
                if idx_s == 0:
                    logger.warning(f"⚠️ {coin} 1.5% IOC 未吃满 ({rejected})，切换 4.0% 应急滑点重试...")
                    time.sleep(0.4)
                    continue
                logger.error(f"❌ {coin} 4.0% 应急平仓仍被拒: {rejected}")
                return False

            logger.info(f"✅ {coin} 减仓成功: {res}")
            append_bot_event(
                {
                    "type": "grid_derisk",
                    "coin": coin,
                    "reason": reason,
                    "side": "BUY" if is_buy else "SELL",
                    "sz": target_sz,
                    "mark_px": mark_px,
                }
            )
            return True
        return False

    def _maybe_recover_from_halt(self) -> bool:
        if not self.halted_reason:
            return True
        if not self.auto_resume or self.halted_since_ts is None:
            return False

        # 保护本金最后防线：若因组合峰值硬止损 (DRAWDOWN_STOP) 或强平高危 (EMERGENCY_FLATTEN) 停机，
        # 说明策略已执行严格止损护盘，绝不可自动静默重开并继续承受亏损！必须由用户亲自人工确认并在看板重启。
        if "DRAWDOWN_STOP" in str(self.halted_reason) or "EMERGENCY_FLATTEN" in str(self.halted_reason):
            return False

        now_ts = time.time()
        try:
            hl = self._fetch_hl_portfolio_state([self.coin])
            c_state = hl["coins"][self.coin]
            mark_px = c_state["mark_px"]
            l2 = self._fetch_l2_snapshot(self.coin, mark_px)
            tr = self._ensure_track(self.coin)
            tr["price_history"].append((now_ts, mark_px))
            tr["price_history"] = [(t, p) for t, p in tr["price_history"] if now_ts - t <= 7200]
            p5 = [p for t, p in tr["price_history"] if now_ts - t <= 300] or [mark_px]
            p30 = [p for t, p in tr["price_history"] if now_ts - t <= 1800] or [mark_px]
            move_5m = (max(p5) - min(p5)) / min(p5) if min(p5) > 0 else 0.0
            move_30m = (max(p30) - min(p30)) / min(p30) if min(p30) > 0 else 0.0

            rec = evaluate_halted_recovery(
                now_ts=now_ts,
                halted_since_ts=self.halted_since_ts,
                cooldown_sec=self.auto_resume_cooldown_sec,
                price_move_5m_pct=move_5m,
                price_move_30m_pct=move_30m,
                l2_spread_pct=l2["spread_pct"],
            )
            if rec["should_resume"]:
                logger.info(f"🌱 [熔断冷却自动恢复] {rec['reason']}")
                self.halted_reason = None
                self.halted_since_ts = None
                self.peak_equity_usd = hl["account_val"]
                self._recovery_lev_until_ts = now_ts + 14400.0
                for c in self.tracks.values():
                    c["anchor_px"] = None
                    c["active_rung_offset"] = 0
                    c["prev_szi"] = None
                    c["peak_unrealized_usd"] = 0.0
                    c["out_of_band_since"] = None
                send_tg(
                    f"🌱 <b>动态网格已通过冷静期风控自检，轻仓恢复运行</b>\n"
                    f"原因: {rec['reason']}\n"
                    f"接下来 4 小时以 <code>{self.max_leverage * 0.7:.2f}x</code> 轻杠杆运行，新净值峰值锚点已重置为 <code>${hl['account_val']:.2f}</code>。"
                )
                return True
        except Exception as e:
            logger.debug(f"熔断冷却检测中: {e}")
        return False

    def run_once(self) -> None:
        self.reload_config_from_env()
        now_ts = time.time()

        if self.halted_reason:
            if not self._maybe_recover_from_halt():
                return

        # 检查 WS 健康度（无崩溃、自动兜底重连）
        ws_age = now_ts - self._ws_last_msg_ts if self._ws_last_msg_ts > 0 else 999.0
        ws_healthy = bool(self._ws_active and ws_age <= 45.0)
        if not ws_healthy and (now_ts - self._ws_last_reconnect_ts) >= 300.0:
            try:
                self._init_hl_clients()
            except Exception:
                self._ws_last_reconnect_ts = now_ts

        # 获取当前 HL 净值与主副币动态波动效率偏移，决定低相关双币实时配比
        probe_hl = get_hl_combined_account_state(self.info, self.hl_main_addr)
        pri_tr = self._ensure_track(self.coin)
        sec_tr = self._ensure_track(self.secondary_coin) if self.secondary_coin != "NONE" else None
        weight_shift = (
            compute_dual_weight_shift(
                primary_regime=pri_tr["cached_regime"],
                secondary_regime=sec_tr["cached_regime"],
                primary_frozen=(now_ts < pri_tr["cooldown_until_ts"] or now_ts < pri_tr["open_freeze_until_ts"]),
                secondary_frozen=(now_ts < sec_tr["cooldown_until_ts"] or now_ts < sec_tr["open_freeze_until_ts"]),
            )
            if sec_tr is not None
            else 0.0
        )
        split = allocate_dual_grid_budgets(
            total_hl_usd=probe_hl["account_val"],
            primary_coin=self.coin,
            secondary_coin=self.secondary_coin,
            primary_alloc_pct=self.primary_alloc_pct,
            primary_weight_shift_pct=weight_shift,
        )
        active_coins = list(split["budgets_usd"].keys())

        for sym in active_coins:
            tr = self._ensure_track(sym)
            if not tr["lev_synced"] and not self.dry_run:
                try:
                    lev_to_set = max(3, min(int(tr["max_asset_lev"]), 5))
                    self.exchange.update_leverage(lev_to_set, sym, is_cross=True)
                except Exception:
                    pass
                tr["lev_synced"] = True

        hl = self._fetch_hl_portfolio_state(active_coins)
        account_val = hl["account_val"]
        if self.peak_equity_usd <= 0:
            self.peak_equity_usd = account_val
        next_global_peak = max(self.peak_equity_usd, account_val)
        global_dd_pct = ((next_global_peak - account_val) / next_global_peak * 100.0) if next_global_peak > 0 else 0.0
        self.peak_equity_usd = next_global_peak

        primary_px = hl["coins"][self.coin]["mark_px"]
        eth_ref_px = hl["coins"]["ETH"]["mark_px"] if "ETH" in hl["coins"] else primary_px
        arb_gas_eth, arb_idle_usdc, arb_idle_total_usd, _ = self._fetch_arb_idle(eth_ref_px)
        total_portfolio_usd = account_val + arb_idle_total_usd
        baseline = self.initial_capital_usd if self.initial_capital_usd > 0 else total_portfolio_usd

        # 组合级硬止损 & 强平紧急熔断（全币种联动平仓保护）
        emergency_hit = (
            hl["margin_ratio"] >= 0.78
            or hl["total_notional_leverage"] >= max(2.2, self.max_leverage * 1.45)
            or (hl["min_liq_distance_pct"] is not None and hl["min_liq_distance_pct"] <= 0.25)
        )
        drawdown_hit = next_global_peak > 50.0 and global_dd_pct >= max(2.0, self.max_drawdown_pct)

        if drawdown_hit or emergency_hit:
            action_tag = "DRAWDOWN_STOP" if drawdown_hit else "EMERGENCY_FLATTEN"
            reason = (
                f"组合触发峰值回撤硬止损 (-{global_dd_pct:.2f}% >= -{self.max_drawdown_pct:.1f}%，峰值 ${next_global_peak:.2f} -> ${account_val:.2f})"
                if drawdown_hit
                else f"组合保证金/强平高危 (占保={hl['margin_ratio']*100:.1f}%, 总杠杆={hl['total_notional_leverage']:.2f}x)"
            )
            logger.error(f"🚨 [{action_tag}] {reason}")
            all_closed = True
            for sym in active_coins:
                c_st = hl["coins"][sym]
                tr = self._ensure_track(sym)
                self._cancel_coin_orders(sym, c_st["open_orders"])
                if not self._close_fraction_ioc(sym, tr["sz_decimals"], c_st["szi"], c_st["mark_px"], 1.0, action_tag):
                    all_closed = False
            if all_closed:
                self.halted_reason = reason
                self.halted_since_ts = now_ts
                send_tg(
                    f"🚨 <b>动态网格组合熔断触发 ({action_tag})</b>\n"
                    f"组合标的: {'+'.join(active_coins)} | 原因: {reason}\n"
                    f"已撤单并平仓归零。{'将在波动回落冷静 2 小时后自动轻仓恢复。' if self.auto_resume else '机器已安全暂停。'}"
                )
            else:
                self.rate_limited_alert(
                    "halt_retry",
                    f"⚠️ <b>网格触发 {action_tag} 但部分平仓未完全确认，下轮快速重试强制清仓！</b>\n{reason}",
                    60,
                )
            return

        lev_scale = 0.70 if now_ts < self._recovery_lev_until_ts else 1.0
        dd_throttle = compute_drawdown_throttle(
            drawdown_pct=global_dd_pct,
            max_drawdown_pct=self.max_drawdown_pct,
        )
        effective_max_lev = max(0.45, round(self.max_leverage * lev_scale * dd_throttle["leverage_scale"], 2))
        if dd_throttle["zone"] != "FULL":
            logger.info(f"🛡️ [平滑回撤软降档] {dd_throttle['reason']} -> 有效杠杆上限 {effective_max_lev:.2f}x")
        any_szi_changed = False
        any_fast_poll = False
        overall_guard = "OK"
        coin_summaries: Dict[str, Dict[str, Any]] = {}

        for sym in active_coins:
            tr = self._ensure_track(sym)
            c_st = hl["coins"][sym]
            mark_px = c_st["mark_px"]
            coin_budget = max(50.0, split["budgets_usd"][sym])
            l2_snap = self._fetch_l2_snapshot(sym, mark_px)

            if not tr["history_seeded"]:
                tr["history_seeded"] = True
                short_candles = fetch_grid_short_candles(sym, interval="5m", lookback_hours=2)
                if short_candles:
                    seeded = seed_price_history_from_candles(short_candles, now_ts=now_ts, max_age_sec=7200)
                    if seeded:
                        tr["price_history"] = seeded
                        logger.debug(f"📊 {sym} 已冷启动预装 {len(seeded)} 条近 2h 脉冲基准点")

            tr["price_history"].append((now_ts, mark_px))
            tr["price_history"] = [(t, p) for t, p in tr["price_history"] if now_ts - t <= 7200]
            p1 = [p for t, p in tr["price_history"] if now_ts - t <= 65] or [mark_px]
            p5 = [p for t, p in tr["price_history"] if now_ts - t <= 300] or [mark_px]
            p30 = [p for t, p in tr["price_history"] if now_ts - t <= 1800] or [mark_px]
            p2h = [p for t, p in tr["price_history"] if now_ts - t <= 7200] or [mark_px]
            move_1m = (max(p1) - min(p1)) / min(p1) if min(p1) > 0 else 0.0
            move_5m = (max(p5) - min(p5)) / min(p5) if min(p5) > 0 else 0.0
            move_30m = (max(p30) - min(p30)) / min(p30) if min(p30) > 0 else 0.0
            move_2h = (max(p2h) - min(p2h)) / min(p2h) if min(p2h) > 0 else 0.0

            if (now_ts - tr["last_regime_fetch_ts"]) >= 900 or tr["last_regime_fetch_ts"] <= 0:
                candles, _ = fetch_grid_candles_with_fallback(sym)
                if len(candles) >= 6:
                    tr["cached_regime"] = analyze_grid_regime(candles)
                    tr["last_regime_fetch_ts"] = now_ts

            if tr["anchor_px"] is None or tr["anchor_px"] <= 0:
                tr["anchor_px"] = mark_px
                tr["last_recenter_ts"] = now_ts

            coin_levels = self.grid_levels
            if coin_budget < 420.0:
                coin_levels = min(coin_levels, 4)
            if coin_budget < 220.0:
                coin_levels = min(coin_levels, 3)

            grid_params = compute_dynamic_grid_params(
                anchor_px=tr["anchor_px"],
                regime=tr["cached_regime"],
                levels_each_side=coin_levels,
                step_override_pct=self.step_override_pct,
                annual_funding_pct=c_st["annual_funding_pct"],
                inner_dense=self.inner_dense,
            )

            # 1) 动态追踪止盈锁盈（波段浮盈曾达标但回吐 48% 时主动落袋，避免过山车）
            if self.trailing_profit_lock and now_ts >= tr["cooldown_until_ts"]:
                lock_eval = evaluate_trailing_profit_lock(
                    current_szi=c_st["szi"],
                    mark_px=mark_px,
                    unrealized_pnl_usd=c_st["unrealized_pnl"],
                    peak_unrealized_usd=tr["peak_unrealized_usd"],
                    allocated_equity_usd=coin_budget,
                )
                tr["peak_unrealized_usd"] = lock_eval["next_peak_unrealized_usd"]
                if lock_eval["should_lock"]:
                    logger.info(f"💎 [{sym} · 动态追踪锁盈] {lock_eval['reason']}")
                    if self._close_fraction_ioc(
                        sym, tr["sz_decimals"], c_st["szi"], mark_px, lock_eval["close_fraction"], "TRAILING_PROFIT_LOCK"
                    ):
                        self.trailing_lock_count += 1
                        self.rate_limited_alert(
                            f"trail_lock_{sym}",
                            f"💎 <b>{sym} 触发动态追踪锁盈落袋</b>\n{lock_eval['reason']}",
                            120,
                        )
            else:
                tr["peak_unrealized_usd"] = 0.0

            coin_lev = c_st["notional_usd"] / max(1.0, coin_budget)
            risk = evaluate_grid_risk(
                now_ts=now_ts,
                mark_px=mark_px,
                account_val_usd=coin_budget,
                peak_equity_usd=coin_budget,
                margin_ratio=hl["margin_ratio"],
                notional_leverage=coin_lev,
                liq_distance_pct=c_st["liq_distance_pct"],
                current_szi=c_st["szi"],
                anchor_px=tr["anchor_px"],
                band_lower=grid_params["band_lower"],
                band_upper=grid_params["band_upper"],
                base_step_pct=grid_params["base_step_pct"],
                price_move_30m_pct=move_30m,
                price_move_2h_pct=move_2h,
                out_of_band_since=tr["out_of_band_since"],
                last_recenter_ts=tr["last_recenter_ts"],
                max_drawdown_pct=99.0,  # 全局峰值硬止损已由组合级守门员统一执行
                max_leverage=effective_max_lev,
                breakout_confirm_sec=self.breakout_confirm_sec,
                price_move_1m_pct=move_1m,
                price_move_5m_pct=move_5m,
                unrealized_pnl_usd=c_st["unrealized_pnl"],
            )
            tr["out_of_band_since"] = risk["out_of_band_since"]

            if abs(c_st["szi"]) > 1e-6 or risk["shock_hold"]:
                any_fast_poll = True

            coin_guard = "OK"
            desired_orders: List[Dict[str, Any]] = []
            action = risk["action"]

            if action == "ADVERSE_PRE_CUT":
                coin_guard = "SHOCK_BRAKE"
                overall_guard = "SHOCK_BRAKE"
                logger.warning(f"🛡️ [{sym} · 异动预止损减半] {risk['reason']}")
                self._cancel_coin_orders(sym, c_st["open_orders"])
                self._close_fraction_ioc(sym, tr["sz_decimals"], c_st["szi"], mark_px, 0.5, "ADVERSE_PRE_CUT")
                tr["open_freeze_until_ts"] = now_ts + 300.0
                self.rate_limited_alert(
                    f"adverse_pre_{sym}",
                    f"🛡️ <b>{sym} 消息面脉冲预止损减仓 (保留止盈)</b>\n{risk['reason']}",
                    300,
                )
            elif action == "BREAKOUT_DERISK":
                coin_guard = "BREAKOUT_COOLDOWN"
                if overall_guard == "OK":
                    overall_guard = "BREAKOUT_COOLDOWN"
                logger.warning(f"🛑 [{sym} · 破网风控减仓] {risk['reason']}")
                self._cancel_coin_orders(sym, c_st["open_orders"])
                deep_break = (
                    mark_px < grid_params["band_lower"] * (1.0 - 1.5 * grid_params["base_step_pct"])
                    or mark_px > grid_params["band_upper"] * (1.0 + 1.5 * grid_params["base_step_pct"])
                )
                self._close_fraction_ioc(sym, tr["sz_decimals"], c_st["szi"], mark_px, 1.0 if deep_break else 0.5, "BREAKOUT_DERISK")
                tr["cooldown_until_ts"] = now_ts + 900.0
                tr["anchor_px"] = mark_px
                tr["active_rung_offset"] = 0
                tr["prev_szi"] = None
                tr["peak_unrealized_usd"] = 0.0
                tr["last_recenter_ts"] = now_ts
                self.rate_limited_alert(
                    f"breakout_{sym}",
                    f"🛡️ <b>{sym} 网格破网止损保护</b>\n{risk['reason']}\n已主动减仓并进入 15 分钟冷却。",
                    600,
                )
            elif now_ts < tr["cooldown_until_ts"]:
                coin_guard = "BREAKOUT_COOLDOWN"
                if overall_guard == "OK":
                    overall_guard = "BREAKOUT_COOLDOWN"
                self._cancel_coin_orders(sym, c_st["open_orders"])
                tr["prev_szi"] = c_st["szi"]
                logger.info(f"⏸️ {sym} 网格破网冷却中，剩余 {int(tr['cooldown_until_ts'] - now_ts)}s...")
            else:
                if action == "RECENTER_GRID":
                    logger.info(f"🔄 [{sym} · 重锚网格中心] {risk['reason']}")
                    tr["anchor_px"] = mark_px
                    tr["active_rung_offset"] = 0
                    tr["prev_szi"] = None
                    tr["last_recenter_ts"] = now_ts
                    grid_params = compute_dynamic_grid_params(
                        anchor_px=tr["anchor_px"],
                        regime=tr["cached_regime"],
                        levels_each_side=coin_levels,
                        step_override_pct=self.step_override_pct,
                        annual_funding_pct=c_st["annual_funding_pct"],
                        inner_dense=self.inner_dense,
                    )
                elif risk["shock_hold"] or now_ts < tr["open_freeze_until_ts"]:
                    coin_guard = "SHOCK_BRAKE"
                    overall_guard = "SHOCK_BRAKE"
                elif l2_snap["halt_buy_open"] or l2_snap["halt_sell_open"]:
                    coin_guard = "MICRO_GUARD"
                    if l2_snap["reason"]:
                        logger.info(f"🛡️ [{sym} 盘口微结构护栏] {l2_snap['reason']}")

                prev_rung_offset = tr["active_rung_offset"]
                tr["active_rung_offset"] = advance_active_rung_offset(
                    prev_offset=tr["active_rung_offset"],
                    anchor_px=tr["anchor_px"],
                    buy_step_pct=grid_params["buy_step_pct"],
                    sell_step_pct=grid_params["sell_step_pct"],
                    mark_px=mark_px,
                    prev_szi=tr["prev_szi"],
                    current_szi=c_st["szi"],
                    min_szi_delta=max(10 ** (-tr["sz_decimals"]), 0.002),
                    inner_dense=self.inner_dense,
                )
                if tr["active_rung_offset"] != prev_rung_offset:
                    logger.info(
                        f"📶 [{sym} 网格跨档推进] 中心档位 {prev_rung_offset:+d} -> {tr['active_rung_offset']:+d} "
                        f"(现价=${mark_px:.2f}, 持仓={c_st['szi']:+.4f} {sym})"
                    )

                open_frozen = now_ts < tr["open_freeze_until_ts"]
                desired_orders = build_desired_grid_orders(
                    account_val_usd=coin_budget,
                    mark_px=mark_px,
                    best_bid=l2_snap["best_bid"],
                    best_ask=l2_snap["best_ask"],
                    current_szi=c_st["szi"],
                    grid_params=grid_params,
                    sz_decimals=tr["sz_decimals"],
                    max_leverage=effective_max_lev,
                    halt_buy_open=bool(risk["halt_buy_open"] or l2_snap["halt_buy_open"] or open_frozen),
                    halt_sell_open=bool(risk["halt_sell_open"] or l2_snap["halt_sell_open"] or open_frozen),
                    active_rung_offset=tr["active_rung_offset"],
                )

                diff = reconcile_grid_orders(
                    existing_orders=c_st["open_orders"],
                    desired_orders=desired_orders,
                )

                if self.dry_run:
                    if diff["to_cancel"] or diff["to_place"]:
                        logger.info(
                            f"[DRY_RUN · {sym}网格] 预算=${coin_budget:.0f} | 匹配={len(diff['matched'])} | 待撤={len(diff['to_cancel'])} | 待挂ALO={len(diff['to_place'])} "
                            f"| 趋势={grid_params['trend_bias']} 1档微距={'0.38%+' if self.inner_dense else '标准'}"
                        )
                else:
                    canceled_ok = 0
                    placed_ok = 0
                    for c in diff["to_cancel"]:
                        try:
                            self.exchange.cancel(sym, int(c["oid"]))
                            canceled_ok += 1
                        except Exception:
                            pass
                    for p in diff["to_place"]:
                        try:
                            res = self.exchange.order(
                                sym,
                                bool(p["is_buy"]),
                                float(p["sz"]),
                                float(p["px"]),
                                {"limit": {"tif": "Alo"}},
                                reduce_only=bool(p["reduce_only"]),
                            )
                            if res.get("status") == "ok":
                                st = (res.get("response", {}).get("data", {}).get("statuses") or [{}])[0]
                                if isinstance(st, dict) and "error" in st:
                                    logger.debug(f"{sym} ALO 挂单跳过 ({p['side']} @ {p['px']}): {st['error']}")
                                else:
                                    placed_ok += 1
                        except Exception as ord_err:
                            logger.debug(f"{sym} ALO 下单提示: {ord_err}")
                    if canceled_ok or placed_ok:
                        logger.info(
                            f"[网格挂单 · {sym}] 保留={len(diff['matched'])} | 撤单={canceled_ok}/{len(diff['to_cancel'])} | "
                            f"新挂ALO={placed_ok}/{len(diff['to_place'])} | 档位={tr['active_rung_offset']:+d}"
                        )

            if tr["prev_szi"] is not None and abs(c_st["szi"] - tr["prev_szi"]) >= max(10 ** (-tr["sz_decimals"]) * 0.5, 1e-5):
                any_szi_changed = True
            if action in ("RUN", "RECENTER_GRID") and now_ts >= tr["cooldown_until_ts"]:
                tr["prev_szi"] = c_st["szi"]

            orders_src = desired_orders if self.dry_run else c_st["open_orders"]
            open_buys = sum(1 for o in orders_src if (o.get("side") == "B" or o.get("is_buy")))
            open_sells = sum(1 for o in orders_src if (o.get("side") == "A" or (o.get("is_buy") is False)))
            coin_summaries[sym] = {
                "coin": sym,
                "alloc_pct": round(split["allocs"][sym] * 100.0, 1),
                "budget_usd": round(coin_budget, 2),
                "mark_px": round(mark_px, 4),
                "szi": round(c_st["szi"], 5),
                "entry_px": round(c_st["entry_px"], 2),
                "unrealized_pnl": round(c_st["unrealized_pnl"], 2),
                "anchor_px": round(float(tr["anchor_px"]), 4),
                "active_rung_offset": int(tr["active_rung_offset"]),
                "band_lower": grid_params["band_lower"],
                "band_upper": grid_params["band_upper"],
                "base_step_pct": round(grid_params["base_step_pct"] * 100.0, 2),
                "buy_step_pct": round(grid_params["buy_step_pct"] * 100.0, 2),
                "sell_step_pct": round(grid_params["sell_step_pct"] * 100.0, 2),
                "trend_bias": grid_params["trend_bias"],
                "regime_style": grid_params.get("regime_style", "BALANCED"),
                "efficiency_ratio": grid_params.get("efficiency_ratio", 0.45),
                "annual_vol_pct": float(tr["cached_regime"].get("annual_vol_pct") or 0.0),
                "atr_4h_pct": round(float(tr["cached_regime"].get("atr_4h_pct") or 0.0) * 100.0, 2),
                "open_buy_orders": open_buys,
                "open_sell_orders": open_sells,
                "guard": coin_guard,
                "status_note": l2_snap["reason"] or risk["reason"],
                "orders": [
                    {
                        "side": o.get("side") or ("B" if o.get("is_buy") else "A"),
                        "px": round(float(o.get("limitPx") or o.get("px") or 0.0), 4),
                        "sz": round(float(o.get("sz") or 0.0), 5),
                    }
                    for o in orders_src
                ][:14],
            }

        # 周期性 Arbitrum 闲置资金自动跨链归集生息（消除零收益死钱）
        if (
            not self.dry_run
            and overall_guard == "OK"
            and self.w3 is not None
            and self.arb_account is not None
            and self.arb_account.address.lower() == self.hl_main_addr.lower()
            and (now_ts - self.last_arb_sweep_ts) >= 1800
        ):
            self.last_arb_sweep_ts = now_ts
            cap_split = compute_grid_capital_split(
                total_capital_usd=total_portfolio_usd,
                reserve_cfg=self.reserve_cfg,
            )
            excess_arb = round(arb_idle_usdc - cap_split["arb_reserve_usd"], 2)
            if excess_arb >= 35.0:
                try:
                    logger.info(
                        f"🌉 [网格闲置自动归集] Arbitrum 闲置 ${arb_idle_usdc:.2f} 超出安全垫 ${cap_split['arb_reserve_usd']:.2f}，"
                        f"自动转入 ${excess_arb:.2f} USDC 到 HL 提高资金利用率..."
                    )
                    deposit_usdc_to_hyperliquid(self.w3, self.arb_account, excess_arb, dry_run=False)
                    self.peak_equity_usd += excess_arb
                    self.rate_limited_alert(
                        "arb_sweep",
                        f"🌉 <b>网格自动归集闲置资金生息</b>\n已将 Arbitrum 多余 <code>${excess_arb:.2f} USDC</code> 转入 Hyperliquid 网格。",
                        1800,
                    )
                except Exception as sw_err:
                    logger.warning(f"⚠️ 网格闲置跨链归集提示: {sw_err}")

        self._fast_poll_active = any_fast_poll
        ws_triggered = self._ws_fill_pending or self._ws_wake_event.is_set()
        self._ws_fill_pending = False
        fills_by_coin, funding_24h_usd, new_fills = self._fetch_24h_fills_and_funding(
            active_coins, force=(any_szi_changed or ws_triggered)
        )

        if new_fills:
            total_realized_all = sum(fills_by_coin.get(s, (0, 0.0, 0.0))[1] for s in active_coins)
            for sym, fl in new_fills:
                fl_side = "BUY" if str(fl.get("side") or "").upper() == "B" else "SELL"
                fl_px = float(fl.get("px") or 0.0)
                fl_sz = float(fl.get("sz") or 0.0)
                fl_pnl = float(fl.get("closedPnl") or 0.0)
                c_st = hl["coins"].get(sym, {})
                logger.info(
                    f"🔔 [网格成交 · {sym}] {fl_side} {fl_sz:.4f} @ ${fl_px:.2f} | "
                    f"已实现={fl_pnl:+.4f} | 持仓={c_st.get('szi', 0.0):+.4f}"
                )
                append_bot_event(
                    {
                        "type": "grid_fill",
                        "coin": sym,
                        "side": fl_side,
                        "px": fl_px,
                        "sz": fl_sz,
                        "closed_pnl_usd": round(fl_pnl, 4),
                        "fee_usd": round(float(fl.get("fee") or 0.0), 4),
                    }
                )
                if not self.dry_run:
                    send_tg(
                        format_grid_fill_tg_message(
                            fill=fl,
                            coin=sym,
                            current_szi=float(c_st.get("szi") or 0.0),
                            entry_px=float(c_st.get("entry_px") or 0.0),
                            notional_leverage=hl["total_notional_leverage"],
                            account_val_usd=account_val,
                            realized_24h_usd=total_realized_all,
                        )
                    )

        total_fills_24h = sum(fills_by_coin.get(s, (0, 0.0, 0.0))[0] for s in active_coins)
        total_realized_24h = round(sum(fills_by_coin.get(s, (0, 0.0, 0.0))[1] for s in active_coins), 4)
        total_maker_fees_24h = round(sum(fills_by_coin.get(s, (0, 0.0, 0.0))[2] for s in active_coins), 4)
        total_open_buys = sum(coin_summaries[s]["open_buy_orders"] for s in active_coins)
        total_open_sells = sum(coin_summaries[s]["open_sell_orders"] for s in active_coins)

        net_pnl_usd = total_portfolio_usd - baseline
        net_pnl_pct = (net_pnl_usd / baseline * 100.0) if baseline > 0 else 0.0

        pri = coin_summaries[self.coin]
        sec = coin_summaries.get(self.secondary_coin) if split["dual_active"] else None
        pri_fills, pri_real, pri_fees = fills_by_coin.get(self.coin, (0, 0.0, 0.0))
        sec_info_str = f" + {sec['coin']}({sec['szi']:+.4f})" if sec else ""

        logger.info(
            f"[网格巡检 · {'+'.join(active_coins)}] 总资产=${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%) | "
            f"{self.coin}=${pri['mark_px']:.2f} 持仓={pri['szi']:+.4f}{sec_info_str} | "
            f"总杠杆={hl['total_notional_leverage']:.2f}x 回撤={global_dd_pct:.2f}%/{self.max_drawdown_pct:.1f}% | "
            f"24h成交={total_fills_24h}笔 (已实现 {total_realized_24h:+.2f}) | WS={'实时' if ws_healthy else 'REST'}"
        )

        pri_hl = hl["coins"][self.coin]
        secondary_grid_payload = None
        if sec:
            sec_fills, sec_real, sec_fees = fills_by_coin.get(sec["coin"], (0, 0.0, 0.0))
            secondary_grid_payload = {
                **sec,
                "fills_24h": sec_fills,
                "realized_pnl_24h_usd": sec_real,
                "maker_fees_24h_usd": sec_fees,
            }

        write_state_atomic(
            {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "strategy_mode": "hl_grid",
                "mode": "DRY_RUN" if self.dry_run else "LIVE",
                "wallet_address": self.hl_main_addr,
                "guard_status": overall_guard,
                "effective_threshold_usd": 0.0,
                "trades_24h": total_fills_24h,
                "pnl": {
                    "initial_capital_usd": round(baseline, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "net_pnl_pct": round(net_pnl_pct, 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["total_unrealized_pnl"], 2),
                    "total_unclaimed_fees_usd": 0.0,
                    "eth_lp_fees_usd": 0.0,
                    "stable_pool_fees_usd": 0.0,
                    "hl_unrealized_pnl_usd": round(hl["total_unrealized_pnl"], 2),
                    "grid_realized_24h_usd": total_realized_24h,
                    "arb_gas_eth": round(arb_gas_eth, 5),
                    "arb_idle_usdc": round(arb_idle_usdc, 2),
                    "arb_idle_total_usd": round(arb_idle_total_usd, 2),
                },
                "uniswap": None,
                "stable_pool": {},
                "hyperliquid": {
                    "account_val": round(account_val, 2),
                    "margin_ratio_pct": round(hl["margin_ratio"] * 100.0, 2),
                    "notional_leverage": round(hl["total_notional_leverage"], 2),
                    "cross_leverage_cap": effective_max_lev,
                    "liq_distance_pct": round(hl["min_liq_distance_pct"] * 100.0, 1) if hl["min_liq_distance_pct"] is not None else None,
                    "eth_szi": round(pri_hl["szi"], 5),
                    "entry_px": round(pri_hl["entry_px"], 2),
                    "unrealized_pnl": round(hl["total_unrealized_pnl"], 2),
                    "liquidation_px": round(pri_hl["liq_px"], 2) if pri_hl["liq_px"] else None,
                    "mark_px": round(pri_hl["mark_px"], 2),
                    "annual_funding_pct": round(pri_hl["annual_funding_pct"], 2),
                    "funding_24h_usd": funding_24h_usd,
                },
                "grid": {
                    "coin": self.coin,
                    "dual_active": split["dual_active"],
                    "secondary_coin": sec["coin"] if sec else None,
                    "ws_connected": ws_healthy,
                    "ws_fill_triggers": self._ws_fill_triggers,
                    "inner_dense": self.inner_dense,
                    "trailing_profit_lock": self.trailing_profit_lock,
                    "trailing_lock_count": self.trailing_lock_count,
                    "auto_resume": self.auto_resume,
                    "dd_throttle_zone": dd_throttle["zone"],
                    "dd_leverage_scale": dd_throttle["leverage_scale"],
                    "regime_style": pri.get("regime_style", "BALANCED"),
                    "efficiency_ratio": pri.get("efficiency_ratio", 0.45),
                    "anchor_px": pri["anchor_px"],
                    "active_rung_offset": pri["active_rung_offset"],
                    "band_lower": pri["band_lower"],
                    "band_upper": pri["band_upper"],
                    "base_step_pct": pri["base_step_pct"],
                    "buy_step_pct": pri["buy_step_pct"],
                    "sell_step_pct": pri["sell_step_pct"],
                    "trend_bias": pri["trend_bias"],
                    "annual_vol_pct": pri["annual_vol_pct"],
                    "atr_4h_pct": pri["atr_4h_pct"],
                    "max_leverage": effective_max_lev,
                    "max_drawdown_pct": self.max_drawdown_pct,
                    "peak_equity_usd": round(self.peak_equity_usd, 2),
                    "drawdown_pct": round(global_dd_pct, 2),
                    "open_buy_orders": total_open_buys,
                    "open_sell_orders": total_open_sells,
                    "fills_24h": total_fills_24h,
                    "realized_pnl_24h_usd": total_realized_24h,
                    "maker_fees_24h_usd": total_maker_fees_24h,
                    "primary_fills_24h": pri_fills,
                    "primary_realized_24h_usd": pri_real,
                    "status_note": dd_throttle["reason"] if dd_throttle["zone"] != "FULL" else pri["status_note"],
                    "orders": pri["orders"],
                    "secondary_grid": secondary_grid_payload,
                },
                "delta": {
                    "delta_eth": round(pri_hl["szi"], 5),
                    "delta_usd": round(sum(hl["coins"][s]["szi"] * hl["coins"][s]["mark_px"] for s in active_coins), 2),
                },
            }
        )

        if (now_ts - self.last_history_append_ts) >= 180:
            self.last_history_append_ts = now_ts
            try:
                snap = {
                    "ts": int(now_ts * 1000),
                    "initial_capital_usd": round(baseline, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "hl_unrealized_pnl_usd": round(hl["total_unrealized_pnl"], 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["total_unrealized_pnl"], 2),
                    "unclaimed_fees_usd": 0.0,
                    "eth_price": round(pri_hl["mark_px"], 2),
                    "annual_funding_pct": round(pri_hl["annual_funding_pct"], 2),
                    "trades_24h": total_fills_24h,
                    "recenters_24h": 0,
                }
                with open("bot_history.jsonl", "a", encoding="utf-8") as hf:
                    hf.write(json.dumps(snap, ensure_ascii=False) + "\n")
            except Exception:
                pass

    def loop(self) -> None:
        sec_str = f" + {self.secondary_coin}" if self.secondary_coin != "NONE" else ""
        send_tg(
            f"🤖 <b>机构级纯 Maker 网格已启动</b>\n"
            f"模式: {'模拟 (DRY_RUN)' if self.dry_run else '实盘 LIVE'} | 组合: <b>{self.coin}{sec_str}</b>\n"
            f"WS秒级补单: {'开启' if self._ws_active else 'REST容灾'} | 追踪锁盈: {'开启' if self.trailing_profit_lock else '关闭'}\n"
            f"杠杆上限: {self.max_leverage}x | 峰值硬止损: -{self.max_drawdown_pct:.1f}%"
        )
        while True:
            try:
                self.run_once()
            except Exception as e:
                logger.exception(f"网格主循环异常: {e}")
                self.rate_limited_alert("grid_err", f"⚠️ <b>网格运行异常</b>: <code>{str(e)[:200]}</code>", 900)
            sleep_sec = 60 if self.halted_reason else (min(self.poll_interval, 8) if self._fast_poll_active else self.poll_interval)
            self._ws_wake_event.wait(timeout=sleep_sec)
            self._ws_wake_event.clear()


if __name__ == "__main__":
    if os.name == "posix":
        import fcntl
        lock_file = open("/tmp/hedged_lp_bot.lock", "w")
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except IOError:
            print("错误：已有另一个策略机器人实例正在运行，已阻止重复启动！")
            sys.exit(1)

    AutonomousMakerGridBot().loop()
