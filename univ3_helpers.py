# -*- coding: utf-8 -*-
"""
Arbitrum One Uniswap V3 智能合约交互与精确数学工具模块
"""

import os
import time
import math
import json
import logging
from typing import Dict, Any, Tuple, Optional, List
from decimal import Decimal, ROUND_DOWN
from web3 import Web3

logger = logging.getLogger("Univ3Helpers")

# ================= Arbitrum One 官方不可变合约地址 =================
ARB_CHAIN_ID = 42161
ARB_WBTC = Web3.to_checksum_address("0x2f2a2543B76A4166549F7aaB2e75Bef0aefC5B0f")  # 8 decimals
ARB_WETH = Web3.to_checksum_address("0x82aF49447D8a07e3bd95BD0d56f35241523fBab1")  # 18 decimals
ARB_USDC = Web3.to_checksum_address("0xaf88d065e77c8cC2239327C5EDb3A432268e5831")  # 6 decimals (Native USDC)
ARB_USDT = Web3.to_checksum_address("0xFd086bC7CD5C481DCC9C85ebE478A1C0b69FCbb9")  # 6 decimals (Native USDT)

DEFAULT_ARB_RPC_FALLBACKS = [
    "https://arbitrum-one-rpc.publicnode.com",
    "https://1rpc.io/arb",
    "https://arb1.arbitrum.io/rpc",
]

UNISWAP_V3_FACTORY = Web3.to_checksum_address("0x1F98431c8aD98523631AE4a59f267346ea31F984")
UNISWAP_V3_POS_MANAGER = Web3.to_checksum_address("0xC36442b4a4522E871399CD717aBDD847Ab11FE88")
UNISWAP_V3_SWAP_ROUTER_02 = Web3.to_checksum_address("0x68b3465833fb72A70ecDF485E0e4C7bD8665Fc45")
HL_ARB_BRIDGE2 = Web3.to_checksum_address("0x2Df1c51E09aECF9cacB7bc98cB1742757f163dF7")

# ================= 标准合约 ABI =================
ERC20_ABI = [
    {"inputs": [], "name": "decimals", "outputs": [{"internalType": "uint8", "name": "", "type": "uint8"}], "stateMutability": "view", "type": "function"},
    {"inputs": [], "name": "symbol", "outputs": [{"internalType": "string", "name": "", "type": "string"}], "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "account", "type": "address"}], "name": "balanceOf", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}], "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "owner", "type": "address"}, {"internalType": "address", "name": "spender", "type": "address"}], "name": "allowance", "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}], "stateMutability": "view", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "spender", "type": "address"}, {"internalType": "uint256", "name": "amount", "type": "uint256"}], "name": "approve", "outputs": [{"internalType": "bool", "name": "", "type": "bool"}], "stateMutability": "nonpayable", "type": "function"},
    {"inputs": [{"internalType": "address", "name": "to", "type": "address"}, {"internalType": "uint256", "name": "value", "type": "uint256"}], "name": "transfer", "outputs": [{"internalType": "bool", "name": "", "type": "bool"}], "stateMutability": "nonpayable", "type": "function"},
]

WETH_ABI = [
    {"inputs": [{"internalType": "uint256", "name": "wad", "type": "uint256"}], "name": "withdraw", "outputs": [], "stateMutability": "nonpayable", "type": "function"},
]

FACTORY_ABI = [
    {
        "inputs": [
            {"internalType": "address", "name": "tokenA", "type": "address"},
            {"internalType": "address", "name": "tokenB", "type": "address"},
            {"internalType": "uint24", "name": "fee", "type": "uint24"},
        ],
        "name": "getPool",
        "outputs": [{"internalType": "address", "name": "pool", "type": "address"}],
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
    },
    {
        "inputs": [],
        "name": "tickSpacing",
        "outputs": [{"internalType": "int24", "name": "", "type": "int24"}],
        "stateMutability": "view",
        "type": "function",
    },
]

# SwapRouter02 (IV3SwapRouter) ExactInputSingleParams 无 deadline 字段 (7 个字段)
SWAP_ROUTER_02_ABI = [
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "address", "name": "tokenIn", "type": "address"},
                    {"internalType": "address", "name": "tokenOut", "type": "address"},
                    {"internalType": "uint24", "name": "fee", "type": "uint24"},
                    {"internalType": "address", "name": "recipient", "type": "address"},
                    {"internalType": "uint256", "name": "amountIn", "type": "uint256"},
                    {"internalType": "uint256", "name": "amountOutMinimum", "type": "uint256"},
                    {"internalType": "uint160", "name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
                "internalType": "struct IV3SwapRouter.ExactInputSingleParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "exactInputSingle",
        "outputs": [{"internalType": "uint256", "name": "amountOut", "type": "uint256"}],
        "stateMutability": "payable",
        "type": "function",
    }
]

POS_MANAGER_ABI = [
    {
        "inputs": [{"internalType": "uint256", "name": "tokenId", "type": "uint256"}],
        "name": "ownerOf",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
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
    },
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "address", "name": "token0", "type": "address"},
                    {"internalType": "address", "name": "token1", "type": "address"},
                    {"internalType": "uint24", "name": "fee", "type": "uint24"},
                    {"internalType": "int24", "name": "tickLower", "type": "int24"},
                    {"internalType": "int24", "name": "tickUpper", "type": "int24"},
                    {"internalType": "uint256", "name": "amount0Desired", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount1Desired", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount0Min", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount1Min", "type": "uint256"},
                    {"internalType": "address", "name": "recipient", "type": "address"},
                    {"internalType": "uint256", "name": "deadline", "type": "uint256"},
                ],
                "internalType": "struct INonfungiblePositionManager.MintParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "mint",
        "outputs": [
            {"internalType": "uint256", "name": "tokenId", "type": "uint256"},
            {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"internalType": "uint256", "name": "amount0", "type": "uint256"},
            {"internalType": "uint256", "name": "amount1", "type": "uint256"},
        ],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "uint256", "name": "tokenId", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount0Desired", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount1Desired", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount0Min", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount1Min", "type": "uint256"},
                    {"internalType": "uint256", "name": "deadline", "type": "uint256"},
                ],
                "internalType": "struct INonfungiblePositionManager.IncreaseLiquidityParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "increaseLiquidity",
        "outputs": [
            {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"internalType": "uint256", "name": "amount0", "type": "uint256"},
            {"internalType": "uint256", "name": "amount1", "type": "uint256"},
        ],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "uint256", "name": "tokenId", "type": "uint256"},
                    {"internalType": "uint128", "name": "liquidity", "type": "uint128"},
                    {"internalType": "uint256", "name": "amount0Min", "type": "uint256"},
                    {"internalType": "uint256", "name": "amount1Min", "type": "uint256"},
                    {"internalType": "uint256", "name": "deadline", "type": "uint256"},
                ],
                "internalType": "struct INonfungiblePositionManager.DecreaseLiquidityParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "decreaseLiquidity",
        "outputs": [
            {"internalType": "uint256", "name": "amount0", "type": "uint256"},
            {"internalType": "uint256", "name": "amount1", "type": "uint256"},
        ],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "inputs": [
            {
                "components": [
                    {"internalType": "uint256", "name": "tokenId", "type": "uint256"},
                    {"internalType": "address", "name": "recipient", "type": "address"},
                    {"internalType": "uint128", "name": "amount0Max", "type": "uint128"},
                    {"internalType": "uint128", "name": "amount1Max", "type": "uint128"},
                ],
                "internalType": "struct INonfungiblePositionManager.CollectParams",
                "name": "params",
                "type": "tuple",
            }
        ],
        "name": "collect",
        "outputs": [
            {"internalType": "uint256", "name": "amount0", "type": "uint256"},
            {"internalType": "uint256", "name": "amount1", "type": "uint256"},
        ],
        "stateMutability": "payable",
        "type": "function",
    },
    {
        "anonymous": False,
        "inputs": [
            {"indexed": True, "internalType": "uint256", "name": "tokenId", "type": "uint256"},
            {"indexed": False, "internalType": "uint128", "name": "liquidity", "type": "uint128"},
            {"indexed": False, "internalType": "uint256", "name": "amount0", "type": "uint256"},
            {"indexed": False, "internalType": "uint256", "name": "amount1", "type": "uint256"},
        ],
        "name": "IncreaseLiquidity",
        "type": "event",
    },
]


def order_tokens(token_a: str, token_b: str) -> Tuple[str, str]:
    a = Web3.to_checksum_address(token_a)
    b = Web3.to_checksum_address(token_b)
    return (a, b) if int(a, 16) < int(b, 16) else (b, a)


def get_erc20_balance(w3: Web3, token_addr: str, owner: str) -> Tuple[int, int]:
    c = w3.eth.contract(address=Web3.to_checksum_address(token_addr), abi=ERC20_ABI)
    dec = c.functions.decimals().call()
    bal = c.functions.balanceOf(Web3.to_checksum_address(owner)).call()
    return bal, dec


def get_arbitrum_rpc_candidates(primary_url: Optional[str] = None, fallback_csv: Optional[str] = None) -> List[str]:
    """构建 Arbitrum One 主从 RPC 候选列表（自动剔除误填的 eth-mainnet 与重复项）"""
    primary = (primary_url if primary_url is not None else os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc")).strip()
    if "eth-mainnet" in primary.lower():
        raise RuntimeError("ARBITRUM_RPC_URL 错误：不能使用 eth-mainnet，请使用 Arbitrum One RPC！")

    extra_raw = fallback_csv if fallback_csv is not None else os.getenv("ARBITRUM_RPC_FALLBACK_URLS", "")
    extras = [u.strip() for u in extra_raw.split(",") if u.strip() and "eth-mainnet" not in u.lower()]

    ordered: List[str] = []
    for cand in [primary, *extras, *DEFAULT_ARB_RPC_FALLBACKS]:
        if cand and cand not in ordered:
            ordered.append(cand)
    return ordered


def build_resilient_arbitrum_web3(
    primary_url: Optional[str] = None,
    fallback_csv: Optional[str] = None,
    timeout: int = 15,
    exclude_url: Optional[str] = None,
) -> Tuple[Web3, str, List[str]]:
    """依次探测并连接健康的 Arbitrum One (chainId=42161) RPC 节点"""
    candidates = get_arbitrum_rpc_candidates(primary_url=primary_url, fallback_csv=fallback_csv)
    probe_list = [u for u in candidates if u != exclude_url] if (exclude_url and len(candidates) > 1) else list(candidates)
    last_err: Optional[str] = None

    for url in probe_list:
        try:
            w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": timeout}))
            if w3.is_connected() and w3.eth.chain_id == ARB_CHAIN_ID:
                _ = w3.eth.block_number
                return w3, url, candidates
            last_err = f"chain_id={getattr(w3.eth, 'chain_id', 'unknown')}"
        except Exception as e:
            last_err = str(e)
            logger.warning(f"⚠️ Arbitrum RPC 节点连接失败，准备切换备用节点 ({url}): {e}")

    raise RuntimeError(f"无法连接到任何 Arbitrum One (chainId=42161) RPC 节点: {last_err}")


def send_tx(w3: Web3, account: Any, tx_fn: Any, dry_run: bool = False) -> Optional[Dict[str, Any]]:
    if w3.eth.chain_id != ARB_CHAIN_ID:
        raise RuntimeError(f"链 ID 错误: 期望 {ARB_CHAIN_ID} (Arbitrum One), 当前为 {w3.eth.chain_id}")

    nonce = w3.eth.get_transaction_count(account.address, "pending")
    raw_gas_price = int(w3.eth.gas_price)
    max_cap_gwei = float(os.getenv("MAX_ARB_GAS_GWEI", "2.5") or "2.5")
    # 高 Gas 尖峰时收敛加价系数至 1.08x，日常低 Gas 时保留 1.22x 快速打包
    if raw_gas_price > int(max_cap_gwei * 1e9):
        logger.warning(
            f"⚠️ Arbitrum L2 Gas 偏高 ({raw_gas_price / 1e9:.3f} gwei > {max_cap_gwei:g} gwei)，收敛溢出倍数以节约手续费"
        )
        gas_price = int(raw_gas_price * 1.08)
    else:
        gas_price = int(raw_gas_price * 1.22)

    tx_params = {
        "from": account.address,
        "nonce": nonce,
        "gasPrice": gas_price,
        "chainId": ARB_CHAIN_ID,
    }
    estimated_gas = tx_fn.estimate_gas(tx_params)
    tx_params["gas"] = int(estimated_gas * 1.30)

    if dry_run:
        logger.info(f"[DRY_RUN] 模拟交易通过 estimate_gas={estimated_gas}, gasPrice={gas_price}")
        return None

    built_tx = tx_fn.build_transaction(tx_params)
    signed = w3.eth.account.sign_transaction(built_tx, account.key)
    raw_tx = getattr(signed, "raw_transaction", None) or getattr(signed, "rawTransaction")
    tx_hash = w3.eth.send_raw_transaction(raw_tx)
    logger.info(f"⛓️ 交易已广播: {tx_hash.hex()}，等待链上确认...")
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=120)
    if receipt["status"] != 1:
        raise RuntimeError(f"链上交易失败 (reverted): {tx_hash.hex()}")
    logger.info(f"✅ 交易确认成功 (区块 #{receipt['blockNumber']})")
    return receipt


def ensure_allowance(
    w3: Web3, account: Any, token_addr: str, spender_addr: str, needed_raw: int, dry_run: bool = False
) -> None:
    token = w3.eth.contract(address=Web3.to_checksum_address(token_addr), abi=ERC20_ABI)
    spender = Web3.to_checksum_address(spender_addr)
    current = token.functions.allowance(account.address, spender).call()
    if current >= needed_raw:
        return
    approve_amt = int(needed_raw * 1.05) + 1000
    if dry_run:
        logger.info(f"[DRY_RUN] 需要授权 {token_addr} 给 {spender}, 额度={approve_amt}")
        return
    logger.info(f"🔓 授权代币 {token_addr} 给合约 {spender}...")
    if current > 0 and token_addr.lower() == ARB_USDT.lower():
        send_tx(w3, account, token.functions.approve(spender, 0), dry_run=False)
    send_tx(w3, account, token.functions.approve(spender, approve_amt), dry_run=False)


def deposit_usdc_to_hyperliquid(w3: Web3, account: Any, amount_usdc: float, dry_run: bool = False) -> None:
    """将 Arbitrum 原生 USDC 转入 Hyperliquid Bridge2 合约，自动充值到 msg.sender 对应 HL 账户（最低 5 USDC）"""
    if amount_usdc < 5.5:
        raise ValueError(f"Hyperliquid Bridge2 最低充值 5 USDC，当前请求 ${amount_usdc:.2f} 过小")
    usdc = w3.eth.contract(address=ARB_USDC, abi=ERC20_ABI)
    amount_raw = int(round(amount_usdc * 1_000_000))
    if dry_run:
        logger.info(f"[DRY_RUN] 将从 Arbitrum ({account.address}) 向 Hyperliquid Bridge2 ({HL_ARB_BRIDGE2}) 转入 {amount_usdc:.2f} USDC")
        return
    bal_raw = usdc.functions.balanceOf(account.address).call()
    if bal_raw < amount_raw:
        raise RuntimeError(f"Arbitrum USDC 余额不足以转入 Hyperliquid: 需 {amount_usdc:.2f}, 当前 {bal_raw/1e6:.2f}")
    logger.info(f"💸 正在向 Hyperliquid 官方跨链桥 ({HL_ARB_BRIDGE2}) 转入 {amount_usdc:.2f} USDC...")
    send_tx(w3, account, usdc.functions.transfer(HL_ARB_BRIDGE2, amount_raw), dry_run=False)


def get_pool_state(w3: Web3, token_a: str, token_b: str, fee: int) -> Dict[str, Any]:
    token0, token1 = order_tokens(token_a, token_b)
    factory = w3.eth.contract(address=UNISWAP_V3_FACTORY, abi=FACTORY_ABI)
    pool_addr = factory.functions.getPool(token0, token1, fee).call()
    if int(pool_addr, 16) == 0:
        raise RuntimeError(f"Uniswap V3 池子不存在: {token0}/{token1} fee={fee}")

    c0 = w3.eth.contract(address=token0, abi=ERC20_ABI)
    c1 = w3.eth.contract(address=token1, abi=ERC20_ABI)
    dec0 = c0.functions.decimals().call()
    dec1 = c1.functions.decimals().call()

    pool = w3.eth.contract(address=pool_addr, abi=POOL_ABI)
    slot0 = pool.functions.slot0().call()
    tick_spacing = pool.functions.tickSpacing().call()

    sqrt_p = slot0[0] / (2 ** 96)
    price_1_per_0 = (sqrt_p ** 2) * (10 ** (dec0 - dec1))

    return {
        "pool_addr": pool_addr,
        "token0": token0,
        "token1": token1,
        "dec0": dec0,
        "dec1": dec1,
        "sqrt_price_x96": slot0[0],
        "sqrt_p": sqrt_p,
        "current_tick": slot0[1],
        "tick_spacing": tick_spacing,
        "price_1_per_0": price_1_per_0,
    }


def compute_ticks_for_asymmetric_range(
    current_tick: int, tick_spacing: int, lower_pct: float, upper_pct: float
) -> Tuple[int, int]:
    """根据当前 tick 与不对称下/上百分比宽度计算对齐 tickSpacing 的上下边界"""
    safe_low = max(0.0001, min(0.80, float(lower_pct)))
    safe_high = max(0.0001, min(2.00, float(upper_pct)))
    delta_lower = math.log(1.0 - safe_low) / math.log(1.0001)
    delta_upper = math.log(1.0 + safe_high) / math.log(1.0001)
    tick_lower = math.floor((current_tick + delta_lower) / tick_spacing) * tick_spacing
    tick_upper = math.ceil((current_tick + delta_upper) / tick_spacing) * tick_spacing
    if tick_lower >= tick_upper:
        tick_upper = tick_lower + tick_spacing
    return tick_lower, tick_upper


def compute_ticks_for_range(current_tick: int, tick_spacing: int, pct_width: float) -> Tuple[int, int]:
    """根据当前 tick 与目标百分比区间计算对齐 tickSpacing 的上下边界"""
    return compute_ticks_for_asymmetric_range(current_tick, tick_spacing, pct_width, pct_width)


def compute_optimal_token0_value_fraction(sqrt_p: float, tick_lower: int, tick_upper: int) -> float:
    """精确计算在 [tick_lower, tick_upper] 区间内，token0 应该占总价值的精确比例 (0.0 ~ 1.0)"""
    sqrt_pa = 1.0001 ** (tick_lower / 2.0)
    sqrt_pb = 1.0001 ** (tick_upper / 2.0)
    if sqrt_p <= sqrt_pa:
        return 1.0
    if sqrt_p >= sqrt_pb:
        return 0.0
    # 单位 L 对应的 token0 以 token1 计价的价值 vs token1 价值
    val0_in_1 = (1.0 / sqrt_p - 1.0 / sqrt_pb) * (sqrt_p ** 2)
    val1 = sqrt_p - sqrt_pa
    total = val0_in_1 + val1
    return val0_in_1 / total if total > 0 else 0.5


def compute_oracle_guarded_min_out(
    *,
    amount_in_raw: int,
    token_in_is_token0: bool,
    pool_raw_price_1_per_0: float,
    pool_eth_usd: float = 0.0,
    dec0: int,
    dec1: int,
    fee: int,
    max_slippage: float,
    external_ref_eth_usd: Optional[float] = None,
    pool_price_1_per_0: Optional[float] = None,
    external_ref_price_1_per_0: Optional[float] = None,
) -> Tuple[int, float]:
    """使用链上池价与外部标价交叉保护计算 amountOutMinimum，兼容单币 U 本位与 WBTC/WETH 双币比例池，防范 slot0 夹子操纵"""
    if token_in_is_token0:
        pool_expected_out = amount_in_raw * pool_raw_price_1_per_0
    else:
        pool_expected_out = amount_in_raw / pool_raw_price_1_per_0

    anchored_expected_out = pool_expected_out
    max_guard_div = max(0.025, max_slippage * 2.5)
    scale = 10 ** (dec0 - dec1)

    if external_ref_price_1_per_0 is not None and external_ref_price_1_per_0 > 0:
        p_pool = (
            float(pool_price_1_per_0)
            if (pool_price_1_per_0 is not None and pool_price_1_per_0 > 0)
            else (pool_raw_price_1_per_0 * scale)
        )
        if p_pool > 0:
            div = abs(p_pool - external_ref_price_1_per_0) / external_ref_price_1_per_0
            if div > max_guard_div:
                raise RuntimeError(
                    f"🛡️ 链上池价({p_pool:.6g})与外部公允标价({external_ref_price_1_per_0:.6g})偏离 "
                    f"{div * 100:.2f}% > 安全阈值 {max_guard_div * 100:.2f}%，拦截换币以防夹子/流动性失真"
                )
        ext_raw_price = float(external_ref_price_1_per_0) / scale
        ext_expected_out = (amount_in_raw * ext_raw_price) if token_in_is_token0 else (amount_in_raw / ext_raw_price)
        anchored_expected_out = max(pool_expected_out, ext_expected_out)
    elif external_ref_eth_usd is not None and external_ref_eth_usd > 0 and pool_eth_usd > 0:
        div = abs(pool_eth_usd - external_ref_eth_usd) / external_ref_eth_usd
        if div > max_guard_div:
            raise RuntimeError(
                f"🛡️ 链上池价(${pool_eth_usd:.2f})与外部公允标价(${external_ref_eth_usd:.2f})偏离 "
                f"{div * 100:.2f}% > 安全阈值 {max_guard_div * 100:.2f}%，拦截换币以防夹子/流动性失真"
            )
        ext_raw_price = float(external_ref_eth_usd) / scale
        ext_expected_out = (amount_in_raw * ext_raw_price) if token_in_is_token0 else (amount_in_raw / ext_raw_price)
        anchored_expected_out = max(pool_expected_out, ext_expected_out)

    fee_factor = 1.0 - (fee / 1_000_000.0)
    amount_out_min = int(anchored_expected_out * fee_factor * (1.0 - max_slippage))
    return max(0, amount_out_min), anchored_expected_out


def swap_exact_input_single(
    w3: Web3,
    account: Any,
    token_in: str,
    token_out: str,
    fee: int,
    amount_in_raw: int,
    max_slippage: float,
    dry_run: bool = False,
    external_ref_eth_usd: Optional[float] = None,
    external_ref_btc_usd: Optional[float] = None,
    external_ref_price_1_per_0: Optional[float] = None,
) -> int:
    if amount_in_raw <= 0:
        return 0

    pool = get_pool_state(w3, token_in, token_out, fee)
    sqrt_p = pool["sqrt_p"]
    raw_price_1_per_0 = sqrt_p ** 2
    token_in_is_0 = Web3.to_checksum_address(token_in) == pool["token0"]

    t0_l = pool["token0"].lower()
    t1_l = pool["token1"].lower()
    is_eth_usdc_pair = {t0_l, t1_l} == {ARB_WETH.lower(), ARB_USDC.lower()}
    is_btc_usdc_pair = {t0_l, t1_l} == {ARB_WBTC.lower(), ARB_USDC.lower()}
    is_btc_eth_pair = {t0_l, t1_l} == {ARB_WBTC.lower(), ARB_WETH.lower()}

    pool_eth_usd = (
        pool["price_1_per_0"]
        if t0_l == ARB_WETH.lower()
        else (1.0 / pool["price_1_per_0"] if pool["price_1_per_0"] > 0 else 0.0)
    )
    ref_eth_usd = external_ref_eth_usd if is_eth_usdc_pair else None
    ref_1_per_0 = external_ref_price_1_per_0
    if ref_1_per_0 is None:
        if is_btc_usdc_pair and external_ref_btc_usd and external_ref_btc_usd > 0:
            ref_1_per_0 = external_ref_btc_usd if t0_l == ARB_WBTC.lower() else (1.0 / external_ref_btc_usd)
        elif (
            is_btc_eth_pair
            and external_ref_btc_usd
            and external_ref_btc_usd > 0
            and external_ref_eth_usd
            and external_ref_eth_usd > 0
        ):
            ratio_btc_eth = external_ref_btc_usd / external_ref_eth_usd
            ref_1_per_0 = ratio_btc_eth if t0_l == ARB_WBTC.lower() else (1.0 / ratio_btc_eth)

    amount_out_min, anchored_expected_out = compute_oracle_guarded_min_out(
        amount_in_raw=amount_in_raw,
        token_in_is_token0=token_in_is_0,
        pool_raw_price_1_per_0=raw_price_1_per_0,
        pool_eth_usd=pool_eth_usd,
        dec0=pool["dec0"],
        dec1=pool["dec1"],
        fee=fee,
        max_slippage=max_slippage,
        external_ref_eth_usd=ref_eth_usd,
        pool_price_1_per_0=pool["price_1_per_0"],
        external_ref_price_1_per_0=ref_1_per_0,
    )
    fee_factor = 1.0 - (fee / 1_000_000.0)

    ensure_allowance(w3, account, token_in, UNISWAP_V3_SWAP_ROUTER_02, amount_in_raw, dry_run=dry_run)

    router = w3.eth.contract(address=UNISWAP_V3_SWAP_ROUTER_02, abi=SWAP_ROUTER_02_ABI)
    params = (
        Web3.to_checksum_address(token_in),
        Web3.to_checksum_address(token_out),
        int(fee),
        account.address,
        int(amount_in_raw),
        int(amount_out_min),
        0,
    )

    if dry_run:
        logger.info(
            f"[DRY_RUN] Swap {amount_in_raw} ({token_in}) -> >= {amount_out_min} ({token_out}), fee={fee}"
        )
        return int(anchored_expected_out * fee_factor)

    bal_before, _ = get_erc20_balance(w3, token_out, account.address)
    send_tx(w3, account, router.functions.exactInputSingle(params), dry_run=False)
    bal_after, _ = get_erc20_balance(w3, token_out, account.address)
    received = max(0, bal_after - bal_before)
    logger.info(f"💱 Swap 完成: 收到 {received} 最小单位代币 ({token_out})")
    return received


def unwrap_weth_to_eth(w3: Web3, account: Any, amount_raw: int, dry_run: bool = False) -> None:
    """将 Arbitrum WETH 解包为原生 ETH（用于自动补充链上 Gas）"""
    if amount_raw <= 0:
        return
    if dry_run:
        logger.info(f"[DRY_RUN] 将解包 {amount_raw / 1e18:.6f} WETH -> 原生 Arbitrum ETH")
        return
    weth = w3.eth.contract(address=ARB_WETH, abi=WETH_ABI)
    logger.info(f"⛽ 正在将 {amount_raw / 1e18:.6f} WETH 解包为原生 Arbitrum ETH Gas...")
    send_tx(w3, account, weth.functions.withdraw(int(amount_raw)), dry_run=False)


def ensure_arbitrum_gas_eth(
    w3: Web3,
    account: Any,
    eth_price_usd: float,
    gas_min_usd: float = 5.0,
    gas_target_usd: float = 8.0,
    min_keep_usdc: float = 0.0,
    dry_run: bool = False,
) -> float:
    """当 Arbitrum ETH Gas 低于阈值 (默认 $5) 时，自动从钱包 USDC 兑换少量 WETH 并解包补齐至目标 (默认 $8)"""
    if eth_price_usd <= 0:
        return 0.0

    eth_bal = w3.eth.get_balance(account.address) / 1e18
    eth_usd = eth_bal * eth_price_usd
    if eth_usd >= gas_min_usd:
        return 0.0

    if not dry_run and eth_bal < 0.00008:
        raise RuntimeError(
            f"Arbitrum 原生 ETH 仅 {eth_bal:.6f} ETH (不足 ~$0.20 基础启动费)，无法发出首笔链上兑换交易。"
            f"请先转入极少量原生 ETH（至少 $0.50），之后系统将全程全自动补齐并维持 ${gas_min_usd:.0f}~${gas_target_usd:.0f} Gas！"
        )

    usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, account.address)
    usdc_bal = usdc_raw / (10 ** usdc_dec)
    avail_for_gas = max(0.0, usdc_bal - min_keep_usdc)
    need_usd = min(avail_for_gas, max(0.0, gas_target_usd - eth_usd))
    if need_usd < 1.5:
        return 0.0

    swap_in_raw = int(round(need_usd * (10 ** usdc_dec)))
    logger.info(
        f"⛽ 检测到 Arbitrum ETH Gas 偏低 (${eth_usd:.2f} < ${gas_min_usd:.2f})，"
        f"自动从 USDC 划出 ${need_usd:.2f} 兑换并解包补充 ETH Gas 至 ~${gas_target_usd:.2f}..."
    )
    got_weth_raw = swap_exact_input_single(
        w3, account, ARB_USDC, ARB_WETH, 500, swap_in_raw, max_slippage=0.015, dry_run=dry_run
    )
    unwrap_weth_to_eth(w3, account, got_weth_raw, dry_run=dry_run)
    return round(need_usd, 2)


def mint_v3_position(
    w3: Web3,
    account: Any,
    token0: str,
    token1: str,
    fee: int,
    tick_lower: int,
    tick_upper: int,
    amount0_desired: int,
    amount1_desired: int,
    dry_run: bool = False,
    min_ratio: float = 0.96,
) -> int:
    token0 = Web3.to_checksum_address(token0)
    token1 = Web3.to_checksum_address(token1)
    if int(token0, 16) > int(token1, 16):
        raise ValueError("token0 必须按地址小于 token1")

    if not dry_run:
        bal0, _ = get_erc20_balance(w3, token0, account.address)
        bal1, _ = get_erc20_balance(w3, token1, account.address)
        amount0_desired = min(amount0_desired, bal0)
        amount1_desired = min(amount1_desired, bal1)

    if amount0_desired <= 0 and amount1_desired <= 0:
        raise RuntimeError("铸造 LP 的代币余额为 0")

    ensure_allowance(w3, account, token0, UNISWAP_V3_POS_MANAGER, amount0_desired, dry_run=dry_run)
    ensure_allowance(w3, account, token1, UNISWAP_V3_POS_MANAGER, amount1_desired, dry_run=dry_run)

    safe_min_ratio = max(0.50, min(0.99, float(min_ratio)))
    amount0_min = int(amount0_desired * safe_min_ratio)
    amount1_min = int(amount1_desired * safe_min_ratio)
    deadline = int(time.time()) + 600

    pos_mgr = w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)
    mint_params = (
        token0,
        token1,
        int(fee),
        int(tick_lower),
        int(tick_upper),
        int(amount0_desired),
        int(amount1_desired),
        int(amount0_min),
        int(amount1_min),
        account.address,
        deadline,
    )

    if dry_run:
        logger.info(
            f"[DRY_RUN] Mint LP {token0}/{token1} ticks=[{tick_lower}, {tick_upper}] "
            f"amt0={amount0_desired}, amt1={amount1_desired}"
        )
        return 9999999

    receipt = send_tx(w3, account, pos_mgr.functions.mint(mint_params), dry_run=False)
    logs = pos_mgr.events.IncreaseLiquidity().process_receipt(receipt)
    if not logs:
        raise RuntimeError("Mint 成功但未解析到 IncreaseLiquidity 事件中的 tokenId")
    token_id = int(logs[0]["args"]["tokenId"])
    logger.info(f"🎉 成功铸造 Uniswap V3 LP NFT! Token ID = {token_id}")
    return token_id


def increase_v3_position(
    w3: Web3,
    account: Any,
    token_id: int,
    token0: str,
    token1: str,
    amount0_desired: int,
    amount1_desired: int,
    dry_run: bool = False,
    min_ratio: float = 0.95,
) -> Tuple[int, int]:
    """向已有 Uniswap V3 LP NFT 原地追加流动性"""
    token0 = Web3.to_checksum_address(token0)
    token1 = Web3.to_checksum_address(token1)
    if int(token0, 16) > int(token1, 16):
        raise ValueError("token0 必须按地址小于 token1")

    if not dry_run:
        bal0, _ = get_erc20_balance(w3, token0, account.address)
        bal1, _ = get_erc20_balance(w3, token1, account.address)
        amount0_desired = min(amount0_desired, bal0)
        amount1_desired = min(amount1_desired, bal1)

    if amount0_desired <= 0 and amount1_desired <= 0:
        raise RuntimeError("追加 LP 的代币余额为 0")

    ensure_allowance(w3, account, token0, UNISWAP_V3_POS_MANAGER, amount0_desired, dry_run=dry_run)
    ensure_allowance(w3, account, token1, UNISWAP_V3_POS_MANAGER, amount1_desired, dry_run=dry_run)

    safe_min_ratio = max(0.0, min(0.99, float(min_ratio)))
    amount0_min = int(amount0_desired * safe_min_ratio)
    amount1_min = int(amount1_desired * safe_min_ratio)
    deadline = int(time.time()) + 600
    pos_mgr = w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)
    inc_params = (
        int(token_id),
        int(amount0_desired),
        int(amount1_desired),
        int(amount0_min),
        int(amount1_min),
        deadline,
    )

    if dry_run:
        logger.info(f"[DRY_RUN] IncreaseLiquidity LP #{token_id} amt0={amount0_desired}, amt1={amount1_desired}")
        return amount0_desired, amount1_desired

    receipt = send_tx(w3, account, pos_mgr.functions.increaseLiquidity(inc_params), dry_run=False)
    logs = pos_mgr.events.IncreaseLiquidity().process_receipt(receipt)
    if logs:
        added0 = int(logs[0]["args"]["amount0"])
        added1 = int(logs[0]["args"]["amount1"])
        logger.info(f"✅ 成功向 LP #{token_id} 追加流动性: amt0={added0}, amt1={added1}")
        return added0, added1
    logger.info(f"✅ 成功向 LP #{token_id} 追加流动性")
    return amount0_desired, amount1_desired


def get_uniswap_position_details(w3: Web3, token_id: int) -> Dict[str, Any]:
    pos_mgr = w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)
    factory = w3.eth.contract(address=UNISWAP_V3_FACTORY, abi=FACTORY_ABI)

    pos = pos_mgr.functions.positions(int(token_id)).call()
    token0 = Web3.to_checksum_address(pos[2])
    token1 = Web3.to_checksum_address(pos[3])
    fee = int(pos[4])
    tick_lower = int(pos[5])
    tick_upper = int(pos[6])
    liquidity = int(pos[7])
    tokens_owed0_raw = int(pos[10])
    tokens_owed1_raw = int(pos[11])

    c0 = w3.eth.contract(address=token0, abi=ERC20_ABI)
    c1 = w3.eth.contract(address=token1, abi=ERC20_ABI)
    dec0 = int(c0.functions.decimals().call())
    dec1 = int(c1.functions.decimals().call())
    sym0 = str(c0.functions.symbol().call())
    sym1 = str(c1.functions.symbol().call())

    pool_addr = factory.functions.getPool(token0, token1, fee).call()
    pool = w3.eth.contract(address=pool_addr, abi=POOL_ABI)
    slot0 = pool.functions.slot0().call()
    sqrt_price_x96 = int(slot0[0])
    current_tick = int(slot0[1])

    sqrt_p = sqrt_price_x96 / (2 ** 96)
    sqrt_pa = 1.0001 ** (tick_lower / 2.0)
    sqrt_pb = 1.0001 ** (tick_upper / 2.0)
    if sqrt_pa > sqrt_pb:
        sqrt_pa, sqrt_pb = sqrt_pb, sqrt_pa

    if sqrt_p <= sqrt_pa:
        amount0_raw = liquidity * (sqrt_pb - sqrt_pa) / (sqrt_pa * sqrt_pb)
        amount1_raw = 0.0
    elif sqrt_p >= sqrt_pb:
        amount0_raw = 0.0
        amount1_raw = liquidity * (sqrt_pb - sqrt_pa)
    else:
        amount0_raw = liquidity * (sqrt_pb - sqrt_p) / (sqrt_p * sqrt_pb)
        amount1_raw = liquidity * (sqrt_p - sqrt_pa)

    amount0 = amount0_raw / (10 ** dec0)
    amount1 = amount1_raw / (10 ** dec1)
    scale = 10 ** (dec0 - dec1)
    price_1_per_0 = (sqrt_p ** 2) * scale
    price_lower = (sqrt_pa ** 2) * scale
    price_upper = (sqrt_pb ** 2) * scale
    in_range = (tick_lower <= current_tick < tick_upper)

    # 通过 staticcall 模拟 collect 扣除当前池内未结算手续费（无 Gas 消耗），精确获取真实累计待领手续费
    unclaimed_fees0_raw = tokens_owed0_raw
    unclaimed_fees1_raw = tokens_owed1_raw
    try:
        owner = pos_mgr.functions.ownerOf(int(token_id)).call()
        max_u128 = (2 ** 128) - 1
        # 先扣除当前本金对应的预期可领金额（若只查纯手续费，必须用 decreaseLiquidity=0 时的 collect 结果，
        # 注意未调用 decreaseLiquidity 前直接 staticcall collect 只会返回累计未领手续费！）
        c0_fee, c1_fee = pos_mgr.functions.collect((int(token_id), owner, max_u128, max_u128)).call({"from": owner})
        unclaimed_fees0_raw = int(c0_fee)
        unclaimed_fees1_raw = int(c1_fee)
    except Exception:
        pass

    return {
        "token_id": int(token_id),
        "token0": token0,
        "token1": token1,
        "dec0": dec0,
        "dec1": dec1,
        "sym0": sym0,
        "sym1": sym1,
        "fee": fee,
        "amount0": amount0,
        "amount1": amount1,
        "amount0_raw": int(amount0_raw),
        "amount1_raw": int(amount1_raw),
        "unclaimed_fees0": unclaimed_fees0_raw / (10 ** dec0),
        "unclaimed_fees1": unclaimed_fees1_raw / (10 ** dec1),
        "price_1_per_0": price_1_per_0,
        "price_lower": price_lower,
        "price_upper": price_upper,
        "liquidity": liquidity,
        "in_range": in_range,
        "tick": current_tick,
        "tick_lower": tick_lower,
        "tick_upper": tick_upper,
    }


def close_and_collect_position(
    w3: Web3, account: Any, token_id: int, dry_run: bool = False, min_ratio: float = 0.96
) -> Tuple[int, int]:
    """撤出 100% 流动性并领取全部本金与手续费回钱包"""
    details = get_uniswap_position_details(w3, token_id)
    pos_mgr = w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)

    if details["liquidity"] > 0:
        amt0_min = int(details["amount0_raw"] * min_ratio)
        amt1_min = int(details["amount1_raw"] * min_ratio)
        deadline = int(time.time()) + 600
        dec_params = (int(token_id), int(details["liquidity"]), amt0_min, amt1_min, deadline)
        logger.info(f"📤 正在从 LP #{token_id} 撤出 100% 流动性 (liquidity={details['liquidity']})...")
        send_tx(w3, account, pos_mgr.functions.decreaseLiquidity(dec_params), dry_run=dry_run)

    has_collectable = (
        details["liquidity"] > 0
        or details["unclaimed_fees0"] > 0
        or details["unclaimed_fees1"] > 0
    )
    if has_collectable:
        max_u128 = (2 ** 128) - 1
        collect_params = (int(token_id), account.address, max_u128, max_u128)
        logger.info(f"💰 正在领取 LP #{token_id} 全部本金与累计手续费...")
        send_tx(w3, account, pos_mgr.functions.collect(collect_params), dry_run=dry_run)
    else:
        logger.info(f"ℹ️ LP #{token_id} 流动性与待领手续费均为 0，跳过领取。")

    if dry_run:
        return details["amount0_raw"], details["amount1_raw"]
    bal0, _ = get_erc20_balance(w3, details["token0"], account.address)
    bal1, _ = get_erc20_balance(w3, details["token1"], account.address)
    return bal0, bal1


def _resolve_token_usd_price(
    token_addr: str,
    eth_price_usd: float = 0.0,
    btc_price_usd: float = 0.0,
    token_prices_usd: Optional[Dict[str, float]] = None,
) -> float:
    addr_l = str(token_addr or "").strip().lower()
    if token_prices_usd:
        for k, v in token_prices_usd.items():
            if str(k).strip().lower() == addr_l and float(v or 0.0) > 0:
                return float(v)
    if addr_l in (ARB_USDC.lower(), ARB_USDT.lower()):
        return 1.0
    if addr_l == ARB_WETH.lower():
        return float(eth_price_usd or 0.0)
    if addr_l == ARB_WBTC.lower():
        return float(btc_price_usd or 0.0)
    return 0.0


def _resolve_pair_usd_prices(
    token0: str,
    token1: str,
    price_1_per_0: float,
    eth_price_usd: float = 0.0,
    btc_price_usd: float = 0.0,
    token_prices_usd: Optional[Dict[str, float]] = None,
) -> Tuple[float, float]:
    px0 = _resolve_token_usd_price(token0, eth_price_usd, btc_price_usd, token_prices_usd)
    px1 = _resolve_token_usd_price(token1, eth_price_usd, btc_price_usd, token_prices_usd)
    if px0 <= 0 and px1 > 0 and price_1_per_0 > 0:
        px0 = px1 * price_1_per_0
    if px1 <= 0 and px0 > 0 and price_1_per_0 > 0:
        px1 = px0 / price_1_per_0
    return px0, px1


def compute_min_swap_raw_for_token1(token1_usd: float, dec1: int, min_usd: float = 1.0) -> int:
    """将 $min_usd 的最小换币防尘阈值换算为 token1 的最小链上单位（避免 token1 为 WETH 时 1.0*10^18 错当成 1 美元）"""
    px1 = float(token1_usd or 0.0)
    if px1 <= 0:
        px1 = 1.0
    return max(1, int((float(min_usd) / px1) * (10 ** int(dec1))))


def compound_v3_position_fees(
    w3: Web3,
    account: Any,
    token_id: int,
    eth_price_usd: float = 0.0,
    min_compound_usd: float = 6.0,
    dry_run: bool = False,
    btc_price_usd: float = 0.0,
    token_prices_usd: Optional[Dict[str, float]] = None,
) -> float:
    """当 LP 处于区间内且待领手续费达到阈值时，仅使用本次领回的手续费原地复投（绝不挪用钱包备用金）"""
    details = get_uniswap_position_details(w3, token_id)
    if details["liquidity"] <= 0 or not details["in_range"]:
        return 0.0

    px0, px1 = _resolve_pair_usd_prices(
        details["token0"],
        details["token1"],
        details["price_1_per_0"],
        eth_price_usd=eth_price_usd,
        btc_price_usd=btc_price_usd,
        token_prices_usd=token_prices_usd,
    )
    fee_usd = details["unclaimed_fees0"] * px0 + details["unclaimed_fees1"] * px1

    if fee_usd < min_compound_usd:
        return 0.0

    if dry_run:
        logger.info(f"[DRY_RUN] 自动复投 LP #{token_id} 累计手续费 ${fee_usd:.2f}")
        return round(fee_usd, 4)

    pos_mgr = w3.eth.contract(address=UNISWAP_V3_POS_MANAGER, abi=POS_MANAGER_ABI)
    bal0_before, _ = get_erc20_balance(w3, details["token0"], account.address)
    bal1_before, _ = get_erc20_balance(w3, details["token1"], account.address)

    max_u128 = (2 ** 128) - 1
    collect_params = (int(token_id), account.address, max_u128, max_u128)
    logger.info(f"🌾 [自动利滚利复投] 正在领取 LP #{token_id} 手续费 (~${fee_usd:.2f}) 并按区间比例原地复投...")
    send_tx(w3, account, pos_mgr.functions.collect(collect_params), dry_run=False)

    bal0_after, _ = get_erc20_balance(w3, details["token0"], account.address)
    bal1_after, _ = get_erc20_balance(w3, details["token1"], account.address)
    got0 = max(0, bal0_after - bal0_before)
    got1 = max(0, bal1_after - bal1_before)
    if got0 <= 0 and got1 <= 0:
        return 0.0

    pool = get_pool_state(w3, details["token0"], details["token1"], details["fee"])
    frac0 = compute_optimal_token0_value_fraction(pool["sqrt_p"], details["tick_lower"], details["tick_upper"])
    raw_px_1_per_0 = pool["sqrt_p"] ** 2
    total_in_1 = got0 * raw_px_1_per_0 + got1
    if total_in_1 > 0:
        target0_in_1 = total_in_1 * frac0
        cur0_in_1 = got0 * raw_px_1_per_0
        px1_post = _resolve_pair_usd_prices(
            details["token0"],
            details["token1"],
            pool["price_1_per_0"],
            eth_price_usd=eth_price_usd,
            btc_price_usd=btc_price_usd,
            token_prices_usd=token_prices_usd,
        )[1]
        min_swap_usd_in_1 = compute_min_swap_raw_for_token1(px1_post, details["dec1"], min_usd=1.0)
        is_stable_pool = (
            details["token0"].lower() in (ARB_USDC.lower(), ARB_USDT.lower())
            and details["token1"].lower() in (ARB_USDC.lower(), ARB_USDT.lower())
        )
        swap_slip = 0.003 if is_stable_pool else 0.005

        if cur0_in_1 > target0_in_1 + min_swap_usd_in_1 and raw_px_1_per_0 > 0:
            swap0_raw = min(got0, int((cur0_in_1 - target0_in_1) / raw_px_1_per_0))
            if swap0_raw > 0:
                got1 += swap_exact_input_single(
                    w3,
                    account,
                    details["token0"],
                    details["token1"],
                    details["fee"],
                    swap0_raw,
                    swap_slip,
                    dry_run=False,
                    external_ref_eth_usd=eth_price_usd or None,
                    external_ref_btc_usd=btc_price_usd or None,
                )
                got0 -= swap0_raw
        elif target0_in_1 > cur0_in_1 + min_swap_usd_in_1:
            swap1_raw = min(got1, int(target0_in_1 - cur0_in_1))
            if swap1_raw > 0:
                got0 += swap_exact_input_single(
                    w3,
                    account,
                    details["token1"],
                    details["token0"],
                    details["fee"],
                    swap1_raw,
                    swap_slip,
                    dry_run=False,
                    external_ref_eth_usd=eth_price_usd or None,
                    external_ref_btc_usd=btc_price_usd or None,
                )
                got1 -= swap1_raw

    if got0 > 0 or got1 > 0:
        increase_v3_position(
            w3,
            account,
            token_id,
            details["token0"],
            details["token1"],
            got0,
            got1,
            dry_run=False,
            min_ratio=0.0,
        )
    return round(fee_usd, 4)


def sweep_idle_surplus_to_lp(
    w3: Web3,
    account: Any,
    token_id: int,
    eth_price_usd: float = 0.0,
    reserve_usdc_usd: float = 40.0,
    min_sweep_usd: float = 10.0,
    dry_run: bool = False,
    btc_price_usd: float = 0.0,
    token_prices_usd: Optional[Dict[str, float]] = None,
) -> float:
    """将钱包内超出追保应急金的闲置零钱（WETH/WBTC/USDC 或多余 USDT0）自动按区间比例归集进活跃 LP 生息"""
    details = get_uniswap_position_details(w3, token_id)
    if details["liquidity"] <= 0 or not details["in_range"]:
        return 0.0

    token0 = details["token0"]
    token1 = details["token1"]
    dec0 = details["dec0"]
    dec1 = details["dec1"]
    t0_l = token0.lower()
    t1_l = token1.lower()
    is_volatile_pool = (
        t0_l in (ARB_WETH.lower(), ARB_WBTC.lower())
        or t1_l in (ARB_WETH.lower(), ARB_WBTC.lower())
    )

    if dry_run:
        return 0.0

    bal0_raw, _ = get_erc20_balance(w3, token0, account.address)
    bal1_raw, _ = get_erc20_balance(w3, token1, account.address)

    if is_volatile_pool:
        if t1_l == ARB_USDC.lower():
            reserve1_raw = int(max(0.0, reserve_usdc_usd) * (10 ** dec1))
            avail0 = bal0_raw
            avail1 = max(0, bal1_raw - reserve1_raw)
        elif t0_l == ARB_USDC.lower():
            reserve0_raw = int(max(0.0, reserve_usdc_usd) * (10 ** dec0))
            avail0 = max(0, bal0_raw - reserve0_raw)
            avail1 = bal1_raw
        else:
            # 双波动代币池 (如 WBTC/WETH)：钱包 ERC20 WETH 与原生 Gas ETH 隔离，ERC20 WBTC/WETH 及溢出 USDC 均可安全归集
            avail0 = bal0_raw
            avail1 = bal1_raw
            usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, account.address)
            surplus_usdc_raw = max(0, usdc_raw - int(max(0.0, reserve_usdc_usd) * (10 ** usdc_dec)))
            if surplus_usdc_raw >= int(min_sweep_usd * (10 ** usdc_dec)):
                pool_pre = get_pool_state(w3, token0, token1, details["fee"])
                frac_u = compute_optimal_token0_value_fraction(pool_pre["sqrt_p"], details["tick_lower"], details["tick_upper"])
                usdc_for_0 = int(surplus_usdc_raw * frac_u)
                usdc_for_1 = surplus_usdc_raw - usdc_for_0
                if usdc_for_0 > 0:
                    avail0 += swap_exact_input_single(
                        w3,
                        account,
                        ARB_USDC,
                        token0,
                        500,
                        usdc_for_0,
                        0.005,
                        dry_run=False,
                        external_ref_eth_usd=eth_price_usd or None,
                        external_ref_btc_usd=btc_price_usd or None,
                    )
                if usdc_for_1 > 0:
                    avail1 += swap_exact_input_single(
                        w3,
                        account,
                        ARB_USDC,
                        token1,
                        500,
                        usdc_for_1,
                        0.005,
                        dry_run=False,
                        external_ref_eth_usd=eth_price_usd or None,
                        external_ref_btc_usd=btc_price_usd or None,
                    )
    else:
        avail0 = bal0_raw if t0_l == ARB_USDT.lower() else 0
        avail1 = bal1_raw if t1_l == ARB_USDT.lower() else 0

    pool = get_pool_state(w3, token0, token1, details["fee"])
    px0, px1 = _resolve_pair_usd_prices(
        token0,
        token1,
        pool["price_1_per_0"],
        eth_price_usd=eth_price_usd,
        btc_price_usd=btc_price_usd,
        token_prices_usd=token_prices_usd,
    )
    total_usd = (avail0 / (10 ** dec0)) * px0 + (avail1 / (10 ** dec1)) * px1

    if total_usd < min_sweep_usd:
        return 0.0

    frac0 = compute_optimal_token0_value_fraction(pool["sqrt_p"], details["tick_lower"], details["tick_upper"])
    raw_px_1_per_0 = pool["sqrt_p"] ** 2
    total_in_1 = avail0 * raw_px_1_per_0 + avail1
    if total_in_1 > 0:
        target0_in_1 = total_in_1 * frac0
        cur0_in_1 = avail0 * raw_px_1_per_0
        min_swap_usd_in_1 = compute_min_swap_raw_for_token1(px1, dec1, min_usd=1.0)
        swap_slip = 0.005 if is_volatile_pool else 0.003

        if cur0_in_1 > target0_in_1 + min_swap_usd_in_1 and raw_px_1_per_0 > 0:
            swap0_raw = min(avail0, int((cur0_in_1 - target0_in_1) / raw_px_1_per_0))
            if swap0_raw > 0:
                avail1 += swap_exact_input_single(
                    w3,
                    account,
                    token0,
                    token1,
                    details["fee"],
                    swap0_raw,
                    swap_slip,
                    dry_run=False,
                    external_ref_eth_usd=eth_price_usd or None,
                    external_ref_btc_usd=btc_price_usd or None,
                )
                avail0 -= swap0_raw
        elif target0_in_1 > cur0_in_1 + min_swap_usd_in_1:
            swap1_raw = min(avail1, int(target0_in_1 - cur0_in_1))
            if swap1_raw > 0:
                avail0 += swap_exact_input_single(
                    w3,
                    account,
                    token1,
                    token0,
                    details["fee"],
                    swap1_raw,
                    swap_slip,
                    dry_run=False,
                    external_ref_eth_usd=eth_price_usd or None,
                    external_ref_btc_usd=btc_price_usd or None,
                )
                avail1 -= swap1_raw

    if avail0 > 0 or avail1 > 0:
        logger.info(
            f"🧲 [零钱自动归集生息] 已自动扫入约 ${total_usd:.2f} 溢出闲置余额到 LP #{token_id}（已完好保留 ${reserve_usdc_usd:.0f} 追保金）"
        )
        increase_v3_position(
            w3,
            account,
            token_id,
            token0,
            token1,
            avail0,
            avail1,
            dry_run=False,
            min_ratio=0.0,
        )
        return round(total_usd, 2)
    return 0.0


def extract_lp_pool_metrics(
    details: Dict[str, Any],
    eth_mark_px: float = 0.0,
    btc_mark_px: float = 0.0,
) -> Dict[str, Any]:
    """将链上 Uniswap V3 LP 持仓统一解析为多池标准敞口与估值结构 (ETH_USDC / WBTC_USDC / WBTC_ETH)"""
    t0_l = str(details.get("token0") or "").strip().lower()
    t1_l = str(details.get("token1") or "").strip().lower()
    amt0 = float(details.get("amount0", 0.0) or 0.0)
    amt1 = float(details.get("amount1", 0.0) or 0.0)
    fee0 = float(details.get("unclaimed_fees0", 0.0) or 0.0)
    fee1 = float(details.get("unclaimed_fees1", 0.0) or 0.0)
    p_1_per_0 = float(details.get("price_1_per_0", 0.0) or 0.0)
    p_low = float(details.get("price_lower", 0.0) or 0.0)
    p_high = float(details.get("price_upper", 0.0) or 0.0)

    eth_px = float(eth_mark_px or 0.0)
    btc_px = float(btc_mark_px or 0.0)

    if {t0_l, t1_l} == {ARB_WBTC.lower(), ARB_WETH.lower()}:
        is_btc0 = t0_l == ARB_WBTC.lower()
        btc_amt = amt0 if is_btc0 else amt1
        eth_amt = amt1 if is_btc0 else amt0
        fees_btc = fee0 if is_btc0 else fee1
        fees_eth = fee1 if is_btc0 else fee0
        uni_disp = p_1_per_0 if is_btc0 else (1.0 / p_1_per_0 if p_1_per_0 > 0 else 0.0)
        disp_low = p_low if is_btc0 else (1.0 / p_high if p_high > 0 else 0.0)
        disp_high = p_high if is_btc0 else (1.0 / p_low if p_low > 0 else 0.0)
        ext_ref_disp = (btc_px / eth_px) if (btc_px > 0 and eth_px > 0) else uni_disp
        lp_val = btc_amt * btc_px + eth_amt * eth_px
        fees_usd = fees_btc * btc_px + fees_eth * eth_px
        return {
            "pair_id": "WBTC_ETH",
            "label": "WBTC / WETH 0.05%",
            "is_dual_volatile": True,
            "hedge_coins": ("BTC", "ETH"),
            "btc_amt": btc_amt,
            "eth_amt": eth_amt,
            "usdc_amt": 0.0,
            "fees_btc": fees_btc,
            "fees_eth": fees_eth,
            "fees_usdc": 0.0,
            "lp_value_usd": lp_val,
            "fees_usd": fees_usd,
            "uni_price_display": uni_disp,
            "ext_ref_display": ext_ref_disp,
            "price_lower": disp_low,
            "price_upper": disp_high,
            "target_shorts": {"BTC": btc_amt, "ETH": eth_amt},
        }

    if {t0_l, t1_l} == {ARB_WBTC.lower(), ARB_USDC.lower()}:
        is_btc0 = t0_l == ARB_WBTC.lower()
        btc_amt = amt0 if is_btc0 else amt1
        usdc_amt = amt1 if is_btc0 else amt0
        fees_btc = fee0 if is_btc0 else fee1
        fees_usdc = fee1 if is_btc0 else fee0
        uni_disp = p_1_per_0 if is_btc0 else (1.0 / p_1_per_0 if p_1_per_0 > 0 else 0.0)
        disp_low = p_low if is_btc0 else (1.0 / p_high if p_high > 0 else 0.0)
        disp_high = p_high if is_btc0 else (1.0 / p_low if p_low > 0 else 0.0)
        px_b = btc_px if btc_px > 0 else uni_disp
        lp_val = btc_amt * px_b + usdc_amt
        fees_usd = fees_btc * px_b + fees_usdc
        return {
            "pair_id": "WBTC_USDC",
            "label": "WBTC / USDC 0.05%",
            "is_dual_volatile": False,
            "hedge_coins": ("BTC",),
            "btc_amt": btc_amt,
            "eth_amt": 0.0,
            "usdc_amt": usdc_amt,
            "fees_btc": fees_btc,
            "fees_eth": 0.0,
            "fees_usdc": fees_usdc,
            "lp_value_usd": lp_val,
            "fees_usd": fees_usd,
            "uni_price_display": uni_disp,
            "ext_ref_display": px_b,
            "price_lower": disp_low,
            "price_upper": disp_high,
            "target_shorts": {"BTC": btc_amt, "ETH": 0.0},
        }

    if {t0_l, t1_l} == {ARB_WETH.lower(), ARB_USDC.lower()}:
        is_eth0 = t0_l == ARB_WETH.lower()
        eth_amt = amt0 if is_eth0 else amt1
        usdc_amt = amt1 if is_eth0 else amt0
        fees_eth = fee0 if is_eth0 else fee1
        fees_usdc = fee1 if is_eth0 else fee0
        uni_disp = p_1_per_0 if is_eth0 else (1.0 / p_1_per_0 if p_1_per_0 > 0 else 0.0)
        disp_low = p_low if is_eth0 else (1.0 / p_high if p_high > 0 else 0.0)
        disp_high = p_high if is_eth0 else (1.0 / p_low if p_low > 0 else 0.0)
        px_e = eth_px if eth_px > 0 else uni_disp
        lp_val = eth_amt * px_e + usdc_amt
        fees_usd = fees_eth * px_e + fees_usdc
        return {
            "pair_id": "ETH_USDC",
            "label": "WETH / USDC 0.05%",
            "is_dual_volatile": False,
            "hedge_coins": ("ETH",),
            "btc_amt": 0.0,
            "eth_amt": eth_amt,
            "usdc_amt": usdc_amt,
            "fees_btc": 0.0,
            "fees_eth": fees_eth,
            "fees_usdc": fees_usdc,
            "lp_value_usd": lp_val,
            "fees_usd": fees_usd,
            "uni_price_display": uni_disp,
            "ext_ref_display": px_e,
            "price_lower": disp_low,
            "price_upper": disp_high,
            "target_shorts": {"BTC": 0.0, "ETH": eth_amt},
        }

    raise RuntimeError(f"不支持的 Uniswap V3 LP 交易对: {details.get('sym0')}/{details.get('sym1')}")


def extract_hl_market_ctx_map(meta_and_ctxs: Any, coins: Tuple[str, ...] = ("ETH", "BTC")) -> Dict[str, Dict[str, Any]]:
    """从 Hyperliquid meta_and_asset_ctxs() 提取多币种标价、精度与年化资金费率"""
    universe = meta_and_ctxs[0]["universe"]
    ctxs = meta_and_ctxs[1]
    out: Dict[str, Dict[str, Any]] = {}
    for sym in coins:
        idx = next((i for i, a in enumerate(universe) if a.get("name") == sym), None)
        if idx is None or idx >= len(ctxs):
            continue
        sz_dec = int(universe[idx]["szDecimals"])
        mark_px = float(ctxs[idx]["markPx"])
        hourly_funding = float(ctxs[idx].get("funding", 0.0) or 0.0)
        out[sym] = {
            "sz_decimals": sz_dec,
            "mark_px": mark_px,
            "hourly_funding": hourly_funding,
            "annual_funding": hourly_funding * 24.0 * 365.0,
        }
    return out


def update_env_file(updates: Dict[str, str], env_path: str = ".env") -> None:
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    seen = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        replaced = False
        for k, v in updates.items():
            if stripped.startswith(f"{k}="):
                new_lines.append(f'{k}="{v}"\n')
                seen.add(k)
                replaced = True
                break
        if not replaced:
            new_lines.append(line)

    for k, v in updates.items():
        if k not in seen:
            new_lines.append(f'{k}="{v}"\n')

    tmp_path = f"{env_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    os.replace(tmp_path, env_path)


def write_state_atomic(state: Dict[str, Any], path: str = "bot_state.json") -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


_HL_ABSTRACTION_CACHE: Dict[str, Tuple[float, str]] = {}
_HL_ABSTRACTION_TTL_SEC = 120.0


def get_hl_combined_account_state(info: Any, address: str) -> Dict[str, Any]:
    """读取 Hyperliquid 合约 (Perp) 与现货 (Spot) 综合状态，兼容 Unified Account（避免重复叠加 Perp 净值）"""
    from risk_engine import compute_hl_combined_equity

    user_state = info.user_state(address)
    spot_state: Dict[str, Any] = {}
    try:
        spot_state = info.spot_user_state(address) or {}
    except Exception as e:
        logger.debug(f"读取 spot_user_state 异常忽略: {e}")

    addr_key = str(address or "").strip().lower()
    now_ts = time.time()
    abstraction: Optional[str] = None
    cached = _HL_ABSTRACTION_CACHE.get(addr_key)
    if cached and (now_ts - cached[0]) < _HL_ABSTRACTION_TTL_SEC:
        abstraction = cached[1]
    else:
        query_fn = getattr(info, "query_user_abstraction_state", None)
        if callable(query_fn):
            try:
                abs_res = query_fn(address)
                if isinstance(abs_res, str) and abs_res.strip():
                    abstraction = abs_res.strip()
                    _HL_ABSTRACTION_CACHE[addr_key] = (now_ts, abstraction)
            except Exception as e:
                logger.debug(f"读取 query_user_abstraction_state 异常忽略: {e}")

    computed = compute_hl_combined_equity(user_state, spot_state, abstraction=abstraction)
    return {
        "user_state": user_state,
        "spot_state": spot_state,
        **computed,
    }
