# -*- coding: utf-8 -*-
"""
24 小时 Hyperliquid 纯 Maker 动态波动网格机器人 (grid_bot.py)
核心设计原则：高抛低吸吃震荡价差 + 0 Gas 成本 + 7 层降损风控死守本金
"""

import json
import logging
import os
import sys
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
    analyze_grid_regime,
    build_desired_grid_orders,
    compute_dynamic_grid_params,
    evaluate_grid_risk,
    fetch_grid_candles_with_fallback,
    reconcile_grid_orders,
    round_hl_sz,
)
from risk_engine import format_hl_px_value, summarize_hl_funding_entries
from univ3_helpers import (
    ARB_USDC,
    ARB_USDT,
    ARB_WETH,
    build_resilient_arbitrum_web3,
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
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "parse_mode": "HTML"},
            timeout=10,
        )
    except Exception as e:
        logger.debug(f"Telegram 发送提示: {e}")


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

        self.info = Info(constants.MAINNET_API_URL, skip_ws=True)
        if _is_placeholder(hl_agent_key):
            if not self.arb_account or self.hl_main_addr.lower() != self.arb_account.address.lower():
                raise RuntimeError("分离钱包模式下请在 .env 中填写 HL_AGENT_PRIVATE_KEY")
            self.exchange = Exchange(self.arb_account, constants.MAINNET_API_URL)
        else:
            agent_acc = eth_account.Account.from_key(hl_agent_key)
            self.exchange = Exchange(agent_acc, constants.MAINNET_API_URL, account_address=self.hl_main_addr)

        self.sz_decimals = 4
        self.max_asset_lev = 20
        try:
            meta = self.info.meta()
            for a in meta.get("universe", []):
                if a.get("name") == self.coin:
                    self.sz_decimals = int(a.get("szDecimals", 4))
                    self.max_asset_lev = int(a.get("maxLeverage", 20))
                    break
        except Exception as e:
            logger.warning(f"读取 {self.coin} 精度失败，回退 szDecimals=4: {e}")

        self.w3 = None
        try:
            rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arbitrum-one-rpc.publicnode.com").strip()
            self.w3, _, _ = build_resilient_arbitrum_web3(primary_url=rpc_url, timeout=12)
        except Exception as e:
            logger.warning(f"Arbitrum 只读钱包余额连接跳过（不影响 HL 网格交易）: {e}")

        self.anchor_px: Optional[float] = None
        self.active_rung_offset: int = 0
        self.prev_szi: Optional[float] = None
        self.peak_equity_usd: float = 0.0
        self.out_of_band_since: Optional[float] = None
        self.last_recenter_ts: float = 0.0
        self.cooldown_until_ts: float = 0.0
        self.halted_reason: Optional[str] = None
        self.price_history: List[Tuple[float, float]] = []
        self.cached_regime: Dict[str, Any] = {"trend_bias": "NEUTRAL", "step_pct": 0.01, "annual_vol_pct": 0.0, "atr_4h_pct": 0.014}
        self.last_regime_fetch_ts: float = 0.0
        self.last_arb_check_ts: float = 0.0
        self.cached_arb_idle: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self.last_fills_fetch_ts: float = 0.0
        self.cached_fills_stats: Tuple[int, float, float] = (0, 0.0, 0.0)
        self.last_funding_fetch_ts: float = 0.0
        self.cached_funding_24h_usd: Optional[float] = None
        self.last_history_append_ts: float = 0.0
        self.last_alert_ts: Dict[str, float] = {}
        self._lev_synced: bool = False

        self._restore_prior_state()

    def _restore_prior_state(self) -> None:
        try:
            if not os.path.exists("bot_state.json"):
                return
            with open("bot_state.json", "r", encoding="utf-8") as f:
                prev = json.load(f)
            if isinstance(prev, dict) and prev.get("strategy_mode") == "hl_grid":
                g = prev.get("grid") or {}
                if str(g.get("coin") or "").upper() == self.coin:
                    peak = float(g.get("peak_equity_usd") or 0.0)
                    if peak > 0:
                        self.peak_equity_usd = peak
                    anc = float(g.get("anchor_px") or 0.0)
                    if anc > 0:
                        self.anchor_px = anc
                    self.active_rung_offset = int(g.get("active_rung_offset") or 0)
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
        self.poll_interval = max(10, min(120, int(float(os.getenv("GRID_POLL_SECONDS", "20") or "20"))))
        self.grid_levels = max(2, min(6, int(float(os.getenv("GRID_LEVELS", "4") or "4"))))
        self.max_leverage = max(0.5, min(2.0, float(os.getenv("GRID_MAX_LEVERAGE", "1.5") or "1.5")))
        self.max_drawdown_pct = max(2.5, min(15.0, float(os.getenv("GRID_MAX_DRAWDOWN_PCT", "6.0") or "6.0")))
        self.breakout_confirm_sec = max(60, int(float(os.getenv("GRID_BREAKOUT_CONFIRM_SECONDS", "180") or "180")))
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

    def rate_limited_alert(self, key: str, msg: str, interval_sec: int = 900) -> None:
        now = time.time()
        if now - self.last_alert_ts.get(key, 0.0) >= interval_sec:
            self.last_alert_ts[key] = now
            send_tg(msg)

    def _fetch_l2_top(self) -> Optional[Tuple[float, float]]:
        try:
            r = requests.post(
                f"{constants.MAINNET_API_URL}/info",
                json={"type": "l2Book", "coin": self.coin},
                timeout=4,
            )
            if not r.ok:
                return None
            lv = r.json().get("levels")
            if isinstance(lv, list) and len(lv) >= 2 and lv[0] and lv[1]:
                bid = float(lv[0][0]["px"])
                ask = float(lv[1][0]["px"])
                if bid > 0 and ask > bid:
                    return bid, ask
        except Exception:
            pass
        return None

    def _fetch_hl_state(self) -> Dict[str, Any]:
        hl_combo = get_hl_combined_account_state(self.info, self.hl_main_addr)
        user_state = hl_combo["user_state"]
        meta_and_ctxs = self.info.meta_and_asset_ctxs()
        universe = meta_and_ctxs[0]["universe"]
        idx = next(i for i, a in enumerate(universe) if a["name"] == self.coin)
        ctx = meta_and_ctxs[1][idx]

        mark_px = float(ctx["markPx"])
        hourly_funding = float(ctx.get("funding", 0.0) or 0.0)
        annual_funding_pct = hourly_funding * 24.0 * 365.0 * 100.0

        account_val = hl_combo["account_val"]
        margin_used = hl_combo["margin_used"]
        margin_ratio = hl_combo["margin_ratio"]

        szi = 0.0
        entry_px = 0.0
        unrealized_pnl = 0.0
        liq_px: Optional[float] = None
        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == self.coin:
                szi = float(pos.get("szi", 0.0))
                entry_px = float(pos.get("entryPx") or 0.0)
                unrealized_pnl = float(pos.get("unrealizedPnl", 0.0))
                liq_raw = pos.get("liquidationPx")
                liq_px = float(liq_raw) if liq_raw else None
                break

        notional_leverage = (abs(szi) * mark_px / account_val) if account_val > 0 else 0.0
        liq_distance_pct = (abs(liq_px - mark_px) / mark_px) if (liq_px and mark_px > 0) else None

        open_orders_raw = self.info.open_orders(self.hl_main_addr) or []
        coin_orders = [o for o in open_orders_raw if str(o.get("coin") or "").upper() == self.coin]

        return {
            "account_val": account_val,
            "margin_used": margin_used,
            "margin_ratio": margin_ratio,
            "mark_px": mark_px,
            "annual_funding_pct": annual_funding_pct,
            "szi": szi,
            "entry_px": entry_px,
            "unrealized_pnl": unrealized_pnl,
            "liq_px": liq_px,
            "notional_leverage": notional_leverage,
            "liq_distance_pct": liq_distance_pct,
            "open_orders": coin_orders,
        }

    def _fetch_24h_fills_and_funding(self) -> Tuple[int, float, float, Optional[float]]:
        now = time.time()
        if (now - self.last_fills_fetch_ts) >= 120:
            self.last_fills_fetch_ts = now
            try:
                cutoff_ms = int((now - 86400) * 1000)
                fills = self.info.user_fills_by_time(self.hl_main_addr, cutoff_ms)
                cnt = 0
                realized = 0.0
                fees = 0.0
                for fl in fills or []:
                    if str(fl.get("coin") or "").upper() != self.coin:
                        continue
                    cnt += 1
                    realized += float(fl.get("closedPnl") or 0.0)
                    fees += float(fl.get("fee") or 0.0)
                self.cached_fills_stats = (cnt, round(realized, 4), round(fees, 4))
            except Exception:
                pass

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
                    fs = summarize_hl_funding_entries(r.json(), now_ms=now_ms, coin=self.coin)
                    self.cached_funding_24h_usd = fs["funding_24h_usd"]
            except Exception:
                pass

        cnt, realized, fees = self.cached_fills_stats
        return cnt, realized, fees, self.cached_funding_24h_usd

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
            eth_ref = eth_px if self.coin == "ETH" else 1500.0
            idle_total = usdc_amt + usdt_amt + weth_amt * eth_ref
            self.cached_arb_idle = (gas_eth, usdc_amt, idle_total, weth_amt)
        except Exception:
            pass
        return self.cached_arb_idle

    def _cancel_all_coin_orders(self, open_orders: List[Dict[str, Any]]) -> None:
        if not open_orders:
            return
        if self.dry_run:
            logger.info(f"[DRY_RUN] 将撤销 {len(open_orders)} 笔 {self.coin} 网格挂单")
            return
        for o in open_orders:
            try:
                self.exchange.cancel(self.coin, int(o["oid"]))
            except Exception as e:
                logger.debug(f"撤单 #{o.get('oid')} 提示: {e}")

    def _close_fraction_ioc(self, current_szi: float, mark_px: float, fraction: float, reason: str) -> bool:
        if abs(current_szi) * mark_px < 10.5 or fraction <= 0:
            return True
        target_sz = round_hl_sz(abs(current_szi) * min(1.0, fraction), self.sz_decimals)
        if target_sz * mark_px < 10.5:
            target_sz = round_hl_sz(abs(current_szi), self.sz_decimals)
        is_buy = current_szi < 0
        if self.dry_run:
            limit_px = format_hl_px_value(mark_px * (1.015 if is_buy else 0.985), self.sz_decimals)
            logger.info(f"[DRY_RUN · {reason}] 将平仓 {target_sz} {self.coin} @ 限价 ${limit_px}")
            return True

        for idx_s, slip in enumerate((0.015, 0.04)):
            limit_px = format_hl_px_value(mark_px * (1.0 + slip if is_buy else 1.0 - slip), self.sz_decimals)
            logger.warning(f"🛡️ [{reason}] 正在市价减仓/平仓 {target_sz} {self.coin} (限价=${limit_px}, 滑点 {slip*100:.1f}%)...")
            try:
                res = self.exchange.order(
                    self.coin, is_buy, target_sz, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=True
                )
            except Exception as e:
                logger.warning(f"⚠️ 减仓请求异常 (滑点 {slip*100:.1f}%): {e}")
                time.sleep(0.4)
                continue

            if res.get("status") != "ok":
                logger.warning(f"⚠️ 减仓返回非 ok: {res}")
                time.sleep(0.4)
                continue

            statuses = res.get("response", {}).get("data", {}).get("statuses", [])
            rejected = next((st["error"] for st in statuses if isinstance(st, dict) and "error" in st), None)
            if rejected:
                if idx_s == 0:
                    logger.warning(f"⚠️ 1.5% IOC 未吃满 ({rejected})，切换 4.0% 极端应急滑点立即重试...")
                    time.sleep(0.4)
                    continue
                logger.error(f"❌ 4.0% 应急平仓仍被拒: {rejected}")
                return False

            logger.info(f"✅ 减仓成功: {res}")
            append_bot_event(
                {
                    "type": "grid_derisk",
                    "coin": self.coin,
                    "reason": reason,
                    "side": "BUY" if is_buy else "SELL",
                    "sz": target_sz,
                    "mark_px": mark_px,
                }
            )
            return True
        return False

    def run_once(self) -> None:
        self.reload_config_from_env()
        now_ts = time.time()

        if self.halted_reason:
            return

        if not self._lev_synced and not self.dry_run:
            try:
                lev_to_set = max(3, min(int(self.max_asset_lev), 5))
                self.exchange.update_leverage(lev_to_set, self.coin, is_cross=True)
                self._lev_synced = True
            except Exception:
                self._lev_synced = True

        hl = self._fetch_hl_state()
        mark_px = hl["mark_px"]
        l2_top = self._fetch_l2_top() or (mark_px * 0.9998, mark_px * 1.0002)

        self.price_history.append((now_ts, mark_px))
        self.price_history = [(t, p) for t, p in self.price_history if now_ts - t <= 7200]
        p30 = [p for t, p in self.price_history if now_ts - t <= 1800] or [mark_px]
        p2h = [p for t, p in self.price_history if now_ts - t <= 7200] or [mark_px]
        move_30m = (max(p30) - min(p30)) / min(p30) if min(p30) > 0 else 0.0
        move_2h = (max(p2h) - min(p2h)) / min(p2h) if min(p2h) > 0 else 0.0

        if (now_ts - self.last_regime_fetch_ts) >= 900 or self.last_regime_fetch_ts <= 0:
            candles, _ = fetch_grid_candles_with_fallback(self.coin)
            if len(candles) >= 6:
                self.cached_regime = analyze_grid_regime(candles)
                self.last_regime_fetch_ts = now_ts

        if self.anchor_px is None or self.anchor_px <= 0:
            self.anchor_px = mark_px
            self.last_recenter_ts = now_ts

        grid_params = compute_dynamic_grid_params(
            anchor_px=self.anchor_px,
            regime=self.cached_regime,
            levels_each_side=self.grid_levels,
            step_override_pct=self.step_override_pct,
            annual_funding_pct=hl["annual_funding_pct"],
        )

        arb_gas_eth, arb_idle_usdc, arb_idle_total_usd, _ = self._fetch_arb_idle(mark_px)
        total_portfolio_usd = hl["account_val"] + arb_idle_total_usd
        baseline = self.initial_capital_usd if self.initial_capital_usd > 0 else total_portfolio_usd
        if self.peak_equity_usd <= 0:
            self.peak_equity_usd = hl["account_val"]

        risk = evaluate_grid_risk(
            now_ts=now_ts,
            mark_px=mark_px,
            account_val_usd=hl["account_val"],
            peak_equity_usd=self.peak_equity_usd,
            margin_ratio=hl["margin_ratio"],
            notional_leverage=hl["notional_leverage"],
            liq_distance_pct=hl["liq_distance_pct"],
            current_szi=hl["szi"],
            anchor_px=self.anchor_px,
            band_lower=grid_params["band_lower"],
            band_upper=grid_params["band_upper"],
            base_step_pct=grid_params["base_step_pct"],
            price_move_30m_pct=move_30m,
            price_move_2h_pct=move_2h,
            out_of_band_since=self.out_of_band_since,
            last_recenter_ts=self.last_recenter_ts,
            max_drawdown_pct=self.max_drawdown_pct,
            max_leverage=self.max_leverage,
            breakout_confirm_sec=self.breakout_confirm_sec,
        )
        self.peak_equity_usd = risk["next_peak_equity_usd"]
        self.out_of_band_since = risk["out_of_band_since"]

        guard_status = "OK"
        desired_orders: List[Dict[str, Any]] = []
        action = risk["action"]

        if action in ("DRAWDOWN_STOP", "EMERGENCY_FLATTEN"):
            guard_status = "DRAWDOWN_HALTED" if action == "DRAWDOWN_STOP" else "EMERGENCY_EXIT"
            logger.error(f"🚨 [{action}] {risk['reason']}")
            self._cancel_all_coin_orders(hl["open_orders"])
            closed_ok = self._close_fraction_ioc(hl["szi"], mark_px, 1.0, action)
            if closed_ok:
                self.halted_reason = risk["reason"]
                send_tg(
                    f"🚨 <b>动态网格硬止损/避险熔断触发 ({action})</b>\n"
                    f"标的: {self.coin} | 原因: {risk['reason']}\n"
                    f"已撤单并平空/平多归零，机器已安全暂停。"
                )
            else:
                self.rate_limited_alert(
                    "halt_retry",
                    f"⚠️ <b>网格触发 {action} 但平仓未完全确认，下轮 20s 继续强制清仓！</b>\n{risk['reason']}",
                    60,
                )
        elif action == "BREAKOUT_DERISK":
            guard_status = "BREAKOUT_COOLDOWN"
            logger.warning(f"🛑 [破网风控减仓] {risk['reason']}")
            self._cancel_all_coin_orders(hl["open_orders"])
            # 破网深度 > 1.5x 格距则全平，否则先平半仓保本
            deep_break = (
                mark_px < grid_params["band_lower"] * (1.0 - 1.5 * grid_params["base_step_pct"])
                or mark_px > grid_params["band_upper"] * (1.0 + 1.5 * grid_params["base_step_pct"])
            )
            self._close_fraction_ioc(hl["szi"], mark_px, 1.0 if deep_break else 0.5, "BREAKOUT_DERISK")
            self.cooldown_until_ts = now_ts + 900.0
            self.anchor_px = mark_px
            self.active_rung_offset = 0
            self.prev_szi = None
            self.last_recenter_ts = now_ts
            self.rate_limited_alert(
                "breakout_derisk",
                f"🛡️ <b>网格破网止损保护</b>\n{self.coin}: {risk['reason']}\n已主动减仓并进入 15 分钟冷却。",
                600,
            )
        elif now_ts < self.cooldown_until_ts:
            guard_status = "BREAKOUT_COOLDOWN"
            self._cancel_all_coin_orders(hl["open_orders"])
            self.prev_szi = hl["szi"]
            logger.info(f"⏸️ 网格破网冷却中，剩余 {int(self.cooldown_until_ts - now_ts)}s...")
        else:
            if action == "RECENTER_GRID":
                logger.info(f"🔄 [重锚网格中心] {risk['reason']}")
                self.anchor_px = mark_px
                self.active_rung_offset = 0
                self.prev_szi = None
                self.last_recenter_ts = now_ts
                grid_params = compute_dynamic_grid_params(
                    anchor_px=self.anchor_px,
                    regime=self.cached_regime,
                    levels_each_side=self.grid_levels,
                    step_override_pct=self.step_override_pct,
                    annual_funding_pct=hl["annual_funding_pct"],
                )
            elif risk["shock_hold"]:
                guard_status = "SHOCK_BRAKE"

            prev_rung_offset = self.active_rung_offset
            self.active_rung_offset = advance_active_rung_offset(
                prev_offset=self.active_rung_offset,
                anchor_px=self.anchor_px,
                buy_step_pct=grid_params["buy_step_pct"],
                sell_step_pct=grid_params["sell_step_pct"],
                mark_px=mark_px,
                prev_szi=self.prev_szi,
                current_szi=hl["szi"],
                min_szi_delta=max(10 ** (-self.sz_decimals), 0.002),
            )
            if self.active_rung_offset != prev_rung_offset:
                logger.info(
                    f"📶 [网格跨档推进] 中心档位 {prev_rung_offset:+d} -> {self.active_rung_offset:+d} "
                    f"(现价=${mark_px:.2f}, 持仓={hl['szi']:+.4f} {self.coin})"
                )

            desired_orders = build_desired_grid_orders(
                account_val_usd=hl["account_val"],
                mark_px=mark_px,
                best_bid=l2_top[0],
                best_ask=l2_top[1],
                current_szi=hl["szi"],
                grid_params=grid_params,
                sz_decimals=self.sz_decimals,
                max_leverage=self.max_leverage,
                halt_buy_open=risk["halt_buy_open"],
                halt_sell_open=risk["halt_sell_open"],
                active_rung_offset=self.active_rung_offset,
            )

            diff = reconcile_grid_orders(
                existing_orders=hl["open_orders"],
                desired_orders=desired_orders,
            )

            if self.dry_run:
                if diff["to_cancel"] or diff["to_place"]:
                    logger.info(
                        f"[DRY_RUN · {self.coin}网格] 匹配={len(diff['matched'])} | 待撤={len(diff['to_cancel'])} | 待挂ALO={len(diff['to_place'])} "
                        f"| 趋势={grid_params['trend_bias']} 格距={grid_params['buy_step_pct']*100:.2f}%/{grid_params['sell_step_pct']*100:.2f}%"
                    )
            else:
                canceled_ok = 0
                placed_ok = 0
                for c in diff["to_cancel"]:
                    try:
                        self.exchange.cancel(self.coin, int(c["oid"]))
                        canceled_ok += 1
                    except Exception:
                        pass
                for p in diff["to_place"]:
                    try:
                        res = self.exchange.order(
                            self.coin,
                            bool(p["is_buy"]),
                            float(p["sz"]),
                            float(p["px"]),
                            {"limit": {"tif": "Alo"}},
                            reduce_only=bool(p["reduce_only"]),
                        )
                        if res.get("status") == "ok":
                            st = (res.get("response", {}).get("data", {}).get("statuses") or [{}])[0]
                            if isinstance(st, dict) and "error" in st:
                                logger.debug(f"网格 ALO 挂单跳过 ({p['side']} @ {p['px']}): {st['error']}")
                            else:
                                placed_ok += 1
                    except Exception as ord_err:
                        logger.debug(f"网格 ALO 下单提示: {ord_err}")
                if canceled_ok or placed_ok:
                    logger.info(
                        f"[网格挂单 · {self.coin}] 保留={len(diff['matched'])} | 撤单={canceled_ok}/{len(diff['to_cancel'])} | "
                        f"新挂ALO={placed_ok}/{len(diff['to_place'])} | 档位={self.active_rung_offset:+d}"
                    )

            self.prev_szi = hl["szi"]

        fills_24h, realized_24h_usd, maker_fees_24h_usd, funding_24h_usd = self._fetch_24h_fills_and_funding()
        net_pnl_usd = total_portfolio_usd - baseline
        net_pnl_pct = (net_pnl_usd / baseline * 100.0) if baseline > 0 else 0.0
        open_buys = sum(1 for o in (desired_orders if self.dry_run else hl["open_orders"]) if (o.get("side") == "B" or o.get("is_buy")))
        open_sells = sum(1 for o in (desired_orders if self.dry_run else hl["open_orders"]) if (o.get("side") == "A" or (o.get("is_buy") is False)))

        logger.info(
            f"[网格巡检 · {self.coin}] 总资产=${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%) | "
            f"现价=${mark_px:.2f} 锚点=${self.anchor_px:.2f} [{grid_params['band_lower']:.1f}, {grid_params['band_upper']:.1f}] | "
            f"持仓={hl['szi']:+.4f} {self.coin} (杠杆 {hl['notional_leverage']:.2f}x, 回撤 {risk['drawdown_pct']:.2f}%/{self.max_drawdown_pct:.1f}%) | "
            f"24h成交={fills_24h}笔 (已实现 {realized_24h_usd:+.2f}, 趋势={grid_params['trend_bias']})"
        )

        write_state_atomic(
            {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "strategy_mode": "hl_grid",
                "mode": "DRY_RUN" if self.dry_run else "LIVE",
                "wallet_address": self.hl_main_addr,
                "guard_status": guard_status,
                "effective_threshold_usd": 0.0,
                "trades_24h": fills_24h,
                "pnl": {
                    "initial_capital_usd": round(baseline, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "net_pnl_pct": round(net_pnl_pct, 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["unrealized_pnl"], 2),
                    "total_unclaimed_fees_usd": 0.0,
                    "eth_lp_fees_usd": 0.0,
                    "stable_pool_fees_usd": 0.0,
                    "hl_unrealized_pnl_usd": round(hl["unrealized_pnl"], 2),
                    "grid_realized_24h_usd": realized_24h_usd,
                    "arb_gas_eth": round(arb_gas_eth, 5),
                    "arb_idle_usdc": round(arb_idle_usdc, 2),
                    "arb_idle_total_usd": round(arb_idle_total_usd, 2),
                },
                "uniswap": None,
                "stable_pool": {},
                "hyperliquid": {
                    "account_val": round(hl["account_val"], 2),
                    "margin_ratio_pct": round(hl["margin_ratio"] * 100.0, 2),
                    "notional_leverage": round(hl["notional_leverage"], 2),
                    "cross_leverage_cap": self.max_leverage,
                    "liq_distance_pct": round(hl["liq_distance_pct"] * 100.0, 1) if hl["liq_distance_pct"] is not None else None,
                    "eth_szi": round(hl["szi"], 5),
                    "entry_px": round(hl["entry_px"], 2),
                    "unrealized_pnl": round(hl["unrealized_pnl"], 2),
                    "liquidation_px": round(hl["liq_px"], 2) if hl["liq_px"] else None,
                    "mark_px": round(mark_px, 2),
                    "annual_funding_pct": round(hl["annual_funding_pct"], 2),
                    "funding_24h_usd": funding_24h_usd,
                },
                "grid": {
                    "coin": self.coin,
                    "anchor_px": round(float(self.anchor_px), 4),
                    "active_rung_offset": int(self.active_rung_offset),
                    "band_lower": grid_params["band_lower"],
                    "band_upper": grid_params["band_upper"],
                    "base_step_pct": round(grid_params["base_step_pct"] * 100.0, 2),
                    "buy_step_pct": round(grid_params["buy_step_pct"] * 100.0, 2),
                    "sell_step_pct": round(grid_params["sell_step_pct"] * 100.0, 2),
                    "trend_bias": grid_params["trend_bias"],
                    "annual_vol_pct": float(self.cached_regime.get("annual_vol_pct") or 0.0),
                    "atr_4h_pct": round(float(self.cached_regime.get("atr_4h_pct") or 0.0) * 100.0, 2),
                    "max_leverage": self.max_leverage,
                    "max_drawdown_pct": self.max_drawdown_pct,
                    "peak_equity_usd": round(self.peak_equity_usd, 2),
                    "drawdown_pct": risk["drawdown_pct"],
                    "open_buy_orders": open_buys,
                    "open_sell_orders": open_sells,
                    "fills_24h": fills_24h,
                    "realized_pnl_24h_usd": realized_24h_usd,
                    "maker_fees_24h_usd": maker_fees_24h_usd,
                    "status_note": risk["reason"],
                    "orders": [
                        {
                            "side": o.get("side") or ("B" if o.get("is_buy") else "A"),
                            "px": round(float(o.get("limitPx") or o.get("px") or 0.0), 4),
                            "sz": round(float(o.get("sz") or 0.0), 5),
                        }
                        for o in (desired_orders if self.dry_run else hl["open_orders"])
                    ][:16],
                },
                "delta": {
                    "delta_eth": round(hl["szi"], 5),
                    "delta_usd": round(hl["szi"] * mark_px, 2),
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
                    "hl_unrealized_pnl_usd": round(hl["unrealized_pnl"], 2),
                    "lp_realized_pnl_usd": round(net_pnl_usd - hl["unrealized_pnl"], 2),
                    "unclaimed_fees_usd": 0.0,
                    "eth_price": round(mark_px, 2),
                    "annual_funding_pct": round(hl["annual_funding_pct"], 2),
                    "trades_24h": fills_24h,
                    "recenters_24h": 0,
                }
                with open("bot_history.jsonl", "a", encoding="utf-8") as hf:
                    hf.write(json.dumps(snap, ensure_ascii=False) + "\n")
            except Exception:
                pass

    def loop(self) -> None:
        send_tg(
            f"🤖 <b>纯 Maker 动态波动网格已启动</b>\n"
            f"模式: {'模拟 (DRY_RUN)' if self.dry_run else '实盘 LIVE'} | 标的: {self.coin}\n"
            f"杠杆上限: {self.max_leverage}x | 峰值硬止损回撤: -{self.max_drawdown_pct:.1f}%"
        )
        while True:
            if self.halted_reason:
                time.sleep(60)
                continue
            try:
                self.run_once()
            except Exception as e:
                logger.exception(f"网格主循环异常: {e}")
                self.rate_limited_alert("grid_err", f"⚠️ <b>网格运行异常</b>: <code>{str(e)[:200]}</code>", 900)
            time.sleep(self.poll_interval)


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
