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
import time
import logging
import requests
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Dict, Any
from dotenv import load_dotenv

import eth_account
from web3 import Web3
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants

from univ3_helpers import (
    ARB_CHAIN_ID,
    ARB_WETH,
    ARB_USDC,
    ARB_USDT,
    get_erc20_balance,
    get_pool_state,
    compute_ticks_for_range,
    compute_optimal_token0_value_fraction,
    swap_exact_input_single,
    mint_v3_position,
    get_uniswap_position_details,
    close_and_collect_position,
    update_env_file,
    write_state_atomic,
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
    if px >= 10000:
        return float(round(float(f"{px:.5g}")))
    sig_px = float(f"{px:.5g}")
    return round(sig_px, max(0, 6 - sz_decimals))


class AutonomousHedgedLPBot:
    def __init__(self) -> None:
        load_dotenv(override=True)
        self.dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
        self.poll_interval = int(os.getenv("POLL_INTERVAL_SECONDS", "30"))
        self.eth_usdc_nft_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")
        self.stable_nft_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")

        init_cap_raw = os.getenv("INITIAL_CAPITAL_USD", "").strip()
        self.initial_capital_usd = float(init_cap_raw) if init_cap_raw else 0.0

        self.rebalance_threshold_usd = float(os.getenv("REBALANCE_THRESHOLD_USD", "15.0"))
        self.max_slippage = float(os.getenv("MAX_SLIPPAGE", "0.005"))
        self.max_price_divergence = float(os.getenv("MAX_PRICE_DIVERGENCE", "0.015"))
        self.cooldown_seconds = int(os.getenv("COOLDOWN_SECONDS", "300"))
        self.max_daily_trades = int(os.getenv("MAX_DAILY_TRADES", "10"))
        self.margin_usage_alert = float(os.getenv("MARGIN_USAGE_ALERT", "0.65"))

        rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc").strip()
        if "eth-mainnet" in rpc_url:
            raise RuntimeError("ARBITRUM_RPC_URL 错误：不能使用 eth-mainnet，请使用 Arbitrum One RPC！")

        self.w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 15}))
        if not self.w3.is_connected() or self.w3.eth.chain_id != ARB_CHAIN_ID:
            raise RuntimeError("无法连接到 Arbitrum One (chainId=42161) RPC")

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

        meta = self.info.meta()
        self.eth_sz_decimals = int(next((a["szDecimals"] for a in meta["universe"] if a["name"] == "ETH"), 4))

        self.last_trade_ts = 0.0
        self.trade_timestamps_24h = []
        self.was_in_range = True
        self.last_heartbeat_date = ""
        self.last_alert_ts: Dict[str, float] = {}

    def rate_limited_alert(self, key: str, msg: str, interval: int = 1800) -> None:
        now = time.time()
        if now - self.last_alert_ts.get(key, 0.0) > interval:
            send_tg(msg)
            self.last_alert_ts[key] = now

    def get_hl_eth_state(self) -> Dict[str, Any]:
        user_state = self.info.user_state(self.hl_main_addr)
        margin_summary = user_state["marginSummary"]
        account_val = float(margin_summary["accountValue"])
        margin_used = float(margin_summary["totalMarginUsed"])
        margin_ratio = (margin_used / account_val) if account_val > 0 else 0.0

        eth_szi = 0.0
        unrealized_pnl = 0.0
        entry_px = 0.0
        liquidation_px = None
        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == "ETH":
                eth_szi = float(pos.get("szi", 0.0))
                unrealized_pnl = float(pos.get("unrealizedPnl", 0.0))
                entry_px = float(pos.get("entryPx") or 0.0)
                liquidation_px = float(pos["liquidationPx"]) if pos.get("liquidationPx") else None
                break

        meta_and_ctxs = self.info.meta_and_asset_ctxs()
        universe = meta_and_ctxs[0]["universe"]
        ctxs = meta_and_ctxs[1]
        eth_idx = next(i for i, a in enumerate(universe) if a["name"] == "ETH")
        mark_px = float(ctxs[eth_idx]["markPx"])
        hourly_funding = float(ctxs[eth_idx]["funding"])

        return {
            "account_val": account_val,
            "margin_used": margin_used,
            "margin_ratio": margin_ratio,
            "eth_szi": eth_szi,
            "unrealized_pnl": unrealized_pnl,
            "entry_px": entry_px,
            "liquidation_px": liquidation_px,
            "mark_px": mark_px,
            "hourly_funding": hourly_funding,
            "annual_funding": hourly_funding * 24.0 * 365.0,
        }

    def check_circuit_breakers(self, uni_eth_px: float, hl_state: Dict[str, Any]) -> str:
        div = abs(uni_eth_px - hl_state["mark_px"]) / hl_state["mark_px"]
        if div > self.max_price_divergence:
            msg = (
                f"🚨 <b>价差熔断触发！暂停调仓</b>\n"
                f"Uniswap ETH: ${uni_eth_px:.2f} | Hyperliquid Mark: ${hl_state['mark_px']:.2f}\n"
                f"偏差: {div*100:.2f}% > {self.max_price_divergence*100:.2f}%"
            )
            logger.error(msg)
            self.rate_limited_alert("price_div", msg, 600)
            return "PRICE_DIVERGENCE_HALT"

        if hl_state["margin_ratio"] > self.margin_usage_alert:
            msg = (
                f"⚠️ <b>Hyperliquid 保证金预警</b>\n"
                f"保证金占用: {hl_state['margin_ratio']*100:.1f}% | 账户净值: ${hl_state['account_val']:.2f}"
            )
            logger.warning(msg)
            self.rate_limited_alert("margin_high", msg, 1800)

        if hl_state["annual_funding"] < -0.15:
            self.rate_limited_alert(
                "neg_funding",
                f"💸 <b>负资金费率警告</b>：空头当前年化倒贴 {hl_state['annual_funding']*100:.1f}%",
                14400,
            )

        now = time.time()
        self.trade_timestamps_24h = [t for t in self.trade_timestamps_24h if now - t < 86400]
        if len(self.trade_timestamps_24h) >= self.max_daily_trades:
            msg = f"🛑 <b>日内调仓次数达上限 ({self.max_daily_trades}次)！已冻结自动下单</b>"
            logger.error(msg)
            self.rate_limited_alert("daily_cap", msg, 3600)
            return "DAILY_CAP_HALT"

        return "OK"

    def execute_hl_order(self, is_buy: bool, sz: float, mark_px: float, reduce_only: bool) -> None:
        sz_rounded = round_sz(sz, self.eth_sz_decimals)
        notional = sz_rounded * mark_px
        if notional < 10.5:
            logger.info(f"下单金额 ${notional:.2f} 低于 Hyperliquid $10.5 安全门槛，跳过。")
            return

        raw_limit_px = mark_px * (1 + self.max_slippage) if is_buy else mark_px * (1 - self.max_slippage)
        limit_px = format_hl_px(raw_limit_px, self.eth_sz_decimals)
        side_str = "买入平空 (Reduce)" if is_buy else "卖出加空 (Short)"

        if self.dry_run:
            logger.info(f"[模拟 DRY_RUN] 计划执行 {side_str}: {sz_rounded} ETH (~${notional:.2f}), 限价=${limit_px}")
            return

        logger.info(f"⚡ 发送真实订单: {side_str} {sz_rounded} ETH (~${notional:.2f}), 限价=${limit_px}")
        res = self.exchange.order("ETH", is_buy, sz_rounded, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=reduce_only)
        if res.get("status") == "ok":
            self.last_trade_ts = time.time()
            self.trade_timestamps_24h.append(self.last_trade_ts)
            send_tg(f"🤖 <b>自动对冲执行成功</b>\n操作: {side_str}\n数量: <code>{sz_rounded} ETH</code> (~${notional:.2f})")
        else:
            logger.error(f"❌ 下单失败: {res}")
            send_tg(f"❌ <b>Hyperliquid 下单报错</b>: <code>{res}</code>")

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

    def recenter_range(self) -> None:
        """一键重置到新台阶：撤出旧 LP -> 兑换为最优比例 -> Mint 新 ±10% LP -> 更新 .env -> 对齐 HL 空单"""
        logger.info("🔄 正在执行【一键重置到新台阶】...")
        if self.eth_usdc_nft_id <= 0:
            raise RuntimeError("未配置 ETH_USDC_NFT_ID，无法重置")
        if not self.arb_account and not self.dry_run:
            raise RuntimeError("实盘重置需要配置 ARBITRUM_PRIVATE_KEY")

        hl = self.get_hl_eth_state()
        old_lp = get_uniswap_position_details(self.w3, self.eth_usdc_nft_id)
        old_val_usd = (
            (old_lp["amount0"] if old_lp["token0"] == ARB_WETH else old_lp["amount1"]) * hl["mark_px"]
            + (old_lp["amount1"] if old_lp["token0"] == ARB_WETH else old_lp["amount0"])
        )

        if self.arb_account and not self.dry_run:
            weth_before, _ = get_erc20_balance(self.w3, ARB_WETH, self.arb_account.address)
            usdc_before, _ = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            close_and_collect_position(self.w3, self.arb_account, self.eth_usdc_nft_id, dry_run=False)
            weth_after, _ = get_erc20_balance(self.w3, ARB_WETH, self.arb_account.address)
            usdc_after, _ = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            pos_weth_raw = max(0, weth_after - weth_before)
            pos_usdc_raw = max(0, usdc_after - usdc_before)
        else:
            pos_weth_raw = 0
            pos_usdc_raw = 0

        pool = get_pool_state(self.w3, ARB_WETH, ARB_USDC, 500)
        tick_l, tick_u = compute_ticks_for_range(pool["current_tick"], pool["tick_spacing"], 0.10)
        frac_weth = compute_optimal_token0_value_fraction(pool["sqrt_p"], tick_l, tick_u)

        if self.dry_run:
            logger.info(f"[DRY_RUN] 将以当前市价 ${pool['price_1_per_0']:.2f} 重置 ±10% 区间 [{tick_l}, {tick_u}]，目标 WETH 比例 {frac_weth*100:.1f}%")
            new_nft_id = self.eth_usdc_nft_id
            new_eth_amt = (old_val_usd * frac_weth) / pool["price_1_per_0"]
        else:
            weth_val_usd = (pos_weth_raw / 1e18) * pool["price_1_per_0"]
            usdc_val_usd = pos_usdc_raw / 1e6
            total_usd = weth_val_usd + usdc_val_usd
            target_weth_usd = total_usd * frac_weth

            if weth_val_usd < target_weth_usd - 2.0:
                swap_usdc_raw = min(pos_usdc_raw, int((target_weth_usd - weth_val_usd) * 1e6))
                got_weth = swap_exact_input_single(self.w3, self.arb_account, ARB_USDC, ARB_WETH, 500, swap_usdc_raw, self.max_slippage, dry_run=False)
                pos_usdc_raw -= swap_usdc_raw
                pos_weth_raw += got_weth
            elif weth_val_usd > target_weth_usd + 2.0:
                swap_weth_raw = min(pos_weth_raw, int(((weth_val_usd - target_weth_usd) / pool["price_1_per_0"]) * 1e18))
                got_usdc = swap_exact_input_single(self.w3, self.arb_account, ARB_WETH, ARB_USDC, 500, swap_weth_raw, self.max_slippage, dry_run=False)
                pos_weth_raw -= swap_weth_raw
                pos_usdc_raw += got_usdc

            new_nft_id = mint_v3_position(
                self.w3, self.arb_account, pool["token0"], pool["token1"], 500, tick_l, tick_u, pos_weth_raw, pos_usdc_raw, dry_run=False
            )
            update_env_file({"ETH_USDC_NFT_ID": str(new_nft_id)})
            self.eth_usdc_nft_id = new_nft_id
            new_lp = get_uniswap_position_details(self.w3, new_nft_id)
            new_eth_amt = new_lp["amount0"] if new_lp["token0"] == ARB_WETH else new_lp["amount1"]

        delta_eth = (-new_eth_amt) - hl["eth_szi"]
        if abs(delta_eth) * hl["mark_px"] >= 10.5:
            is_buy = delta_eth > 0
            self.execute_hl_order(is_buy, abs(delta_eth), hl["mark_px"], reduce_only=is_buy)

        send_tg(f"✅ <b>一键重置到新台阶完成</b>\n新 NFT ID: <code>{new_nft_id}</code>\n当前基准价: ${pool['price_1_per_0']:.2f}")

    def run_once(self) -> None:
        if self.eth_usdc_nft_id <= 0:
            raise ValueError("请在 .env 中填入有效的 ETH_USDC_NFT_ID（或先运行 python3 allocate.py 自动建仓）")

        lp = get_uniswap_position_details(self.w3, self.eth_usdc_nft_id)
        if lp["liquidity"] == 0:
            self.rate_limited_alert("lp_empty", "ℹ️ 检测到 ETH/USDC LP 流动性为 0（已撤池），对冲停止。", 3600)
            return

        if lp["token0"] == ARB_WETH:
            lp_eth_amt = lp["amount0"]
            lp_usdc_amt = lp["amount1"]
            uni_eth_px = lp["price_1_per_0"]
            price_lower = lp["price_lower"]
            price_upper = lp["price_upper"]
            fees_eth = lp["unclaimed_fees0"]
            fees_usdc = lp["unclaimed_fees1"]
        elif lp["token1"] == ARB_WETH:
            lp_eth_amt = lp["amount1"]
            lp_usdc_amt = lp["amount0"]
            uni_eth_px = 1.0 / lp["price_1_per_0"]
            price_lower = 1.0 / lp["price_upper"]
            price_upper = 1.0 / lp["price_lower"]
            fees_eth = lp["unclaimed_fees1"]
            fees_usdc = lp["unclaimed_fees0"]
        else:
            raise RuntimeError("指定的 NFT Token ID 不是 ETH 交易对！")

        hl = self.get_hl_eth_state()
        target_szi = -lp_eth_amt
        current_szi = hl["eth_szi"]
        delta_eth = target_szi - current_szi
        delta_usd = abs(delta_eth) * hl["mark_px"]
        lp_val = lp_eth_amt * hl["mark_px"] + lp_usdc_amt
        eth_lp_fees_usd = fees_eth * hl["mark_px"] + fees_usdc

        arb_gas_eth = 0.0
        arb_idle_usdc = 0.0
        arb_idle_usdt = 0.0
        arb_idle_weth = 0.0
        if self.arb_account:
            arb_gas_eth = self.w3.eth.get_balance(self.arb_account.address) / 1e18
            idle_usdc_raw, usdc_dec = get_erc20_balance(self.w3, ARB_USDC, self.arb_account.address)
            arb_idle_usdc = idle_usdc_raw / (10 ** usdc_dec)
            idle_usdt_raw, usdt_dec = get_erc20_balance(self.w3, ARB_USDT, self.arb_account.address)
            arb_idle_usdt = idle_usdt_raw / (10 ** usdt_dec)
            idle_weth_raw, weth_dec = get_erc20_balance(self.w3, ARB_WETH, self.arb_account.address)
            arb_idle_weth = idle_weth_raw / (10 ** weth_dec)
            if arb_gas_eth < 0.0003:
                self.rate_limited_alert(
                    "low_gas",
                    f"⛽ <b>Arbitrum ETH Gas 余额偏低</b>: 当前仅 {arb_gas_eth:.5f} ETH，请适时补充 $3~5 ETH。",
                    14400,
                )

        arb_idle_total_usd = arb_idle_usdc + arb_idle_usdt + arb_idle_weth * hl["mark_px"]
        stable_state = self.inspect_stable_pool()
        stable_val_usd = float(stable_state.get("value_usd", 0.0))
        stable_fees_usd = float(stable_state.get("unclaimed_fees_usd", 0.0))
        total_unclaimed_fees_usd = eth_lp_fees_usd + stable_fees_usd
        total_portfolio_usd = stable_val_usd + lp_val + total_unclaimed_fees_usd + hl["account_val"] + arb_idle_total_usd

        baseline_cap = self.initial_capital_usd if self.initial_capital_usd > 0 else total_portfolio_usd
        net_pnl_usd = total_portfolio_usd - baseline_cap
        net_pnl_pct = (net_pnl_usd / baseline_cap * 100.0) if baseline_cap > 0 else 0.0

        logger.info(
            f"[巡检] 总资产=${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%) | "
            f"LP={lp_eth_amt:.4f} ETH + {lp_usdc_amt:.2f} USDC (InRange={lp['in_range']}, "
            f"区间=[${price_lower:.0f}, ${price_upper:.0f}]) | "
            f"HL空单={current_szi:.4f} ETH (净值=${hl['account_val']:.2f}, 保证金={hl['margin_ratio']*100:.1f}%) | "
            f"偏差={delta_eth:+.4f} ETH (${delta_usd:.2f})"
        )

        if self.was_in_range and not lp["in_range"]:
            direction = "上涨突破上限（已全部变为 USDC）" if lp_eth_amt < 1e-6 else "下跌跌破下限（已全部变为 ETH，空单将保持 1:1 对冲保护）"
            send_tg(
                f"🔔 <b>ETH/USDC 池子已出圈！</b>\n"
                f"方向: {direction}\n"
                f"当前价格: ${uni_eth_px:.2f}\n"
                f"若需重新锚定新价格区间，可在服务器运行: <code>python3 bot.py --recenter</code>"
            )
        self.was_in_range = lp["in_range"]

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if today != self.last_heartbeat_date:
            send_tg(
                f"📊 <b>每日运行心跳 ({today})</b>\n"
                f"模式: {'模拟 DRY_RUN' if self.dry_run else '实盘 LIVE'}\n"
                f"总资产估值: ${total_portfolio_usd:.2f} (净盈亏 {net_pnl_usd:+.2f} / {net_pnl_pct:+.2f}%)\n"
                f"LP 价值: ${lp_val:.2f} (InRange={lp['in_range']})\n"
                f"HL 净值: ${hl['account_val']:.2f} | 空单: {current_szi:.4f} ETH\n"
                f"资金费率(年化): {hl['annual_funding']*100:+.2f}%"
            )
            self.last_heartbeat_date = today

        guard_status = self.check_circuit_breakers(uni_eth_px, hl)
        effective_threshold = max(11.0, min(self.rebalance_threshold_usd, lp_val * 0.25))

        if guard_status == "OK" and delta_usd >= effective_threshold:
            if time.time() - self.last_trade_ts < self.cooldown_seconds:
                logger.info(f"偏差 ${delta_usd:.2f} >= ${effective_threshold:.2f}，但处于冷却期 ({self.cooldown_seconds}s)，暂缓。")
            else:
                is_buy = delta_eth > 0
                reduce_only = (current_szi < 0) if is_buy else False
                trade_sz = min(delta_eth, abs(current_szi)) if (is_buy and reduce_only) else abs(delta_eth)
                self.execute_hl_order(is_buy, trade_sz, hl["mark_px"], reduce_only)

        write_state_atomic(
            {
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "mode": "DRY_RUN" if self.dry_run else "LIVE",
                "wallet_address": self.hl_main_addr,
                "guard_status": guard_status,
                "effective_threshold_usd": round(effective_threshold, 2),
                "trades_24h": len(self.trade_timestamps_24h),
                "pnl": {
                    "initial_capital_usd": round(baseline_cap, 2),
                    "total_portfolio_usd": round(total_portfolio_usd, 2),
                    "net_pnl_usd": round(net_pnl_usd, 2),
                    "net_pnl_pct": round(net_pnl_pct, 2),
                    "total_unclaimed_fees_usd": round(total_unclaimed_fees_usd, 4),
                    "eth_lp_fees_usd": round(eth_lp_fees_usd, 4),
                    "stable_pool_fees_usd": round(stable_fees_usd, 4),
                    "hl_unrealized_pnl_usd": round(hl["unrealized_pnl"], 2),
                    "arb_gas_eth": round(arb_gas_eth, 5),
                    "arb_idle_usdc": round(arb_idle_usdc, 2),
                    "arb_idle_usdt": round(arb_idle_usdt, 2),
                    "arb_idle_weth": round(arb_idle_weth, 6),
                    "arb_idle_total_usd": round(arb_idle_total_usd, 2),
                },
                "uniswap": {
                    "nft_id": self.eth_usdc_nft_id,
                    "eth_amt": round(lp_eth_amt, 6),
                    "usdc_amt": round(lp_usdc_amt, 2),
                    "lp_value_usd": round(lp_val, 2),
                    "eth_price": round(uni_eth_px, 2),
                    "price_lower": round(price_lower, 2),
                    "price_upper": round(price_upper, 2),
                    "in_range": lp["in_range"],
                    "unclaimed_fees_eth": round(fees_eth, 6),
                    "unclaimed_fees_usdc": round(fees_usdc, 4),
                },
                "stable_pool": stable_state,
                "hyperliquid": {
                    "account_val": round(hl["account_val"], 2),
                    "margin_ratio_pct": round(hl["margin_ratio"] * 100, 2),
                    "eth_szi": round(current_szi, 5),
                    "entry_px": round(hl["entry_px"], 2),
                    "unrealized_pnl": round(hl["unrealized_pnl"], 2),
                    "liquidation_px": round(hl["liquidation_px"], 2) if hl["liquidation_px"] else None,
                    "mark_px": round(hl["mark_px"], 2),
                    "annual_funding_pct": round(hl["annual_funding"] * 100, 2),
                },
                "delta": {
                    "delta_eth": round(delta_eth, 5),
                    "delta_usd": round(delta_usd, 2),
                },
            }
        )

    def loop(self) -> None:
        send_tg(f"🤖 <b>Delta 中性对冲机器人已启动</b>\n模式: {'模拟 (DRY_RUN)' if self.dry_run else '实盘 LIVE'}")
        while True:
            try:
                self.run_once()
            except Exception as e:
                logger.exception(f"主循环发生异常: {e}")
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
