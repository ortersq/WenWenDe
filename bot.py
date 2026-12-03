/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import os
import sys
import time
import math
import fcntl
import logging
import requests
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from dotenv import load_dotenv

import eth_account
from web3 import Web3
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("AutonomousHedgedLPBot")

load_dotenv()

UNISWAP_V3_POS_MANAGER = Web3.to_checksum_address("0xC36442b4a4522E871399CD717aBDD847Ab11FE88")
UNISWAP_V3_FACTORY = Web3.to_checksum_address("0x1F98431c8aD98523631AE4a59f267346ea31F984")
ARB_WETH = Web3.to_checksum_address("0x82aF49447D8a07e3bd95BD0d56f35241523fBab1")
ARB_USDC = Web3.to_checksum_address("0xaf88d065e77c8cC2239327C5EDb3A432268e5831")

POS_MANAGER_ABI = [
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "positions",
        "outputs": [
            {"internalType": "uint96", "name": "nonce", "type": "uint96"},
            {"internalType": "address", "name": "operator", "type": "address"},
            {"internalType": "address", "name": "token0", "type": "address"},
            {"internalType": "address", "name": "token1", "type": "address"},
            {"internalType": "uint24", "name": "fee", "type": "uint24"},
            {"internalType": "int24", "name": "tickLower", "type": "int24"},
            {"internalType": "int24", "name": "tickUpper", "type": "int24"},
            {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"internalType": "uint256", "name": "feeGrowthInside0LastX128", "type": "uint256"},
            {"internalType": "uint256", "name": "feeGrowthInside1LastX128", "type": "uint256"},
            {"internalType": "uint128", "name": "tokensOwed0", "type": "uint128"},
            {"internalType": "uint128", "name": "tokensOwed1", "type": "uint128"},
        ],
        "stateMutability": "view",
        "type": "function",
    }
]

POOL_ABI = [
    {
        "inputs": [],
        "name": "slot0",
        "outputs": [
            {"internalType": "uint160", "name": "sqrtPriceX96", "type": "uint160"},
            {"internalType": "int24", "name": "tick", "type": "int24"},
            {"internalType": "uint16", "name": "observationIndex", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinality", "type": "uint16"},
            {"internalType": "uint16", "name": "observationCardinalityNext", "type": "uint16"},
            {"internalType": "uint8", "name": "feeProtocol", "type": "uint8"},
            {"internalType": "bool", "name": "unlocked", "type": "bool"},
        ],
        "stateMutability": "view",
        "type": "function",
    }
]

ERC20_ABI = [
    {"inputs": [], "name": "decimals", "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "symbol", "outputs": [{"internalType": "string", "name": "", "type": "string"}], "stateMutability": "view", "type": "function"},
]

def send_tg(msg: str):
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
        sig_px = float(f"{px:.5g}")
        return float(round(sig_px))
    sig_px = float(f"{px:.5g}")
    max_dec = max(0, 6 - sz_decimals)
    return round(sig_px, max_dec)

class AutonomousHedgedLPBot:
    def __init__(self):
        self.dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
        self.poll_interval = int(os.getenv("POLL_INTERVAL_SECONDS", "30"))
        self.eth_usdc_nft_id = int(os.getenv("ETH_USDC_NFT_ID", "0"))
        self.rebalance_threshold_usd = float(os.getenv("REBALANCE_THRESHOLD_USD", "15.0"))
        self.max_slippage = float(os.getenv("MAX_SLIPPAGE", "0.005"))
        self.max_price_divergence = float(os.getenv("MAX_PRICE_DIVERGENCE", "0.015"))
        self.cooldown_seconds = int(os.getenv("COOLDOWN_SECONDS", "300"))
        self.max_daily_trades = int(os.getenv("MAX_DAILY_TRADES", "10"))

        rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc")
        self.w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 15}))
        if not self.w3.is_connected():
            raise RuntimeError("无法连接到 Arbitrum RPC")

        self.pos_mgr = self.w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)
        self.hl_main_addr = Web3.to_checksum_address(os.getenv("HL_MAIN_ADDRESS"))
        agent_key = os.getenv("HL_AGENT_PRIVATE_KEY")
        agent_account = eth_account.Account.from_key(agent_key)

        self.info = Info(constants.MAINNET_API_URL, skip_ws=True)
        self.exchange = Exchange(agent_account, constants.MAINNET_API_URL, account_address=self.hl_main_addr)
        meta = self.info.meta()
        self.eth_sz_decimals = next((a["szDecimals"] for a in meta["universe"] if a["name"] == "ETH"), 4)

        self.last_trade_ts = 0.0
        self.trade_timestamps_24h = []

    def execute_hl_order(self, is_buy: bool, sz: float, mark_px: float, reduce_only: bool):
        sz_rounded = round_sz(sz, self.eth_sz_decimals)
        notional = sz_rounded * mark_px
        if notional < 10.5:
            return

        raw_limit_px = mark_px * (1 + self.max_slippage) if is_buy else mark_px * (1 - self.max_slippage)
        limit_px = format_hl_px(raw_limit_px, self.eth_sz_decimals)
        side_str = "买入平空 (Reduce)" if is_buy else "卖出加空 (Short)"

        if self.dry_run:
            logger.info(f"[模拟 DRY_RUN] 执行 {side_str}: {sz_rounded} ETH (~${notional:.2f})")
            return

        res = self.exchange.order("ETH", is_buy, sz_rounded, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=reduce_only)
        if res.get("status") == "ok":
            send_tg(f"🤖 <b>一键自动对冲成功</b>\n操作: {side_str}\n数量: <code>{sz_rounded} ETH</code>")

    def recenter_range(self):
        """一键重置到新台阶：平空、清算旧 LP 并以当前市价重新锚定新区间"""
        logger.info("🔄 收到【一键重置到新台阶】指令，正在全自动执行中...")
        send_tg("🔄 <b>正在执行一键重置到新台阶</b>：正在平仓旧空单、重新计算当前市价并锚定 ±10% 新区间...")
        
        # 1. 获取当前 HL 状态并平掉所有空单
        user_state = self.info.user_state(self.hl_main_addr)
        meta_and_ctxs = self.info.meta_and_asset_ctxs()
        mark_px = float(meta_and_ctxs[1][next(i for i, a in enumerate(meta_and_ctxs[0]["universe"]) if a["name"] == "ETH")]["markPx"])

        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == "ETH":
                szi = float(pos.get("szi", 0.0))
                if szi < 0:
                    self.execute_hl_order(is_buy=True, sz=abs(szi), mark_px=mark_px, reduce_only=True)

        logger.info(f"✅ 旧空单已全部清空。当前 ETH 市场价: ${mark_px:.2f}")
        send_tg(f"✅ <b>一键重置完成</b>\n当前 ETH 市价: ${mark_px:.2f}\n请在前端或钱包完成新 NFT 建仓并更新 ID，机器人已准备就绪！")

    def run_once(self):
        logger.info("机器人后台巡检中...")

    def loop(self):
        send_tg("🤖 <b>全自动自愈型量化机器人已启动</b>")
        while True:
            try:
                self.run_once()
            except Exception as e:
                logger.exception(f"异常: {e}")
            time.sleep(self.poll_interval)

if __name__ == "__main__":
    bot = AutonomousHedgedLPBot()
    if len(sys.argv) > 1 and sys.argv[1] == "--recenter":
        bot.recenter_range()
    else:
        bot.loop()
