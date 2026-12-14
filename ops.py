# -*- coding: utf-8 -*-
"""
一键全生命周期调度引擎 (ops.py)
提供三种安全、原子化的一键执行模式：
  1. deploy    : 一键执行（无仓位时自动全额建仓；已有仓位且钱包新转入 USDC 时自动 40/40/20 原地追加资金并重启守护）
  2. emergency : 黑天鹅/极端行情一键避险（立即停止机器人 -> 市价平掉 HL 空单 -> 撤出双池 LP -> 全部兑换回安全 USDC）
  3. restart   : 一键重新开始（清理旧仓位与旧空单 -> 重置基线 -> 按当前总资金重新建仓并启动 24h 守护）
"""

import os
import sys
import time
import shutil
import logging
import subprocess
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Dict, Any, Tuple
from dotenv import load_dotenv

import eth_account
from web3 import Web3
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants

from univ3_helpers import (
    ARB_CHAIN_ID,
    ARB_WBTC,
    ARB_USDC,
    ARB_USDT,
    ARB_WETH,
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
    increase_v3_position,
    get_uniswap_position_details,
    close_and_collect_position,
    extract_lp_pool_metrics,
    extract_hl_market_ctx_map,
    update_env_file,
    write_state_atomic,
    get_hl_combined_account_state,
)
from allocate import full_autonomous_allocate
from bot import AutonomousHedgedLPBot, send_tg
from grid_engine import compute_grid_capital_split
from barbell_engine import compute_barbell_capital_split, normalize_barbell_coin
from risk_engine import (
    get_lp_pool_spec,
    fetch_adaptive_eth_range_pct,
    fetch_adaptive_eth_range_bounds,
    compute_capital_reserves,
    resolve_rebalance_threshold_config,
    compute_adaptive_rebalance_threshold,
    resolve_alloc_pcts_config,
    validate_and_balance_alloc_pcts,
    compute_adaptive_hl_cross_leverage,
    resolve_idle_reserve_config,
    compute_adaptive_idle_reserve_usd,
    compute_waterfill_topup_allocation,
    compute_topup_capital_adjustment,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("OpsController")


def _is_placeholder(val: str) -> bool:
    v = val.strip()
    return not v or "您的" in v or "请填入" in v or "example" in v.lower()


def _round_sz(sz: float, sz_decimals: int) -> float:
    d = Decimal(str(abs(sz))).quantize(Decimal(10) ** (-sz_decimals), rounding=ROUND_DOWN)
    return float(d)


def _format_hl_px(px: float, sz_decimals: int) -> float:
    if px >= 10000:
        return float(round(float(f"{px:.5g}")))
    sig_px = float(f"{px:.5g}")
    return round(sig_px, max(0, 6 - sz_decimals))


def _get_strategy_mode() -> str:
    load_dotenv(override=True)
    mode = (os.getenv("STRATEGY_MODE", "lp_hedge").strip() or "lp_hedge").lower()
    return "hl_grid" if mode == "hl_grid" else "lp_hedge"


def stop_daemon_if_running() -> None:
    if not shutil.which("pm2"):
        logger.info("ℹ️ 当前环境未安装 PM2，跳过进程暂停。")
        return
    res = subprocess.run(["pm2", "stop", "hedged-lp-bot"], capture_output=True, text=True, check=False)
    if res.returncode == 0:
        logger.info("⏸️ 已暂停 24 小时守护进程 (hedged-lp-bot)，防止操作冲突。")
        time.sleep(1.5)


def start_daemon_if_available() -> None:
    strategy_mode = _get_strategy_mode()
    script_file = "grid_bot.py" if strategy_mode == "hl_grid" else "bot.py"
    if not shutil.which("pm2"):
        logger.info(f"ℹ️ 当前环境未安装 PM2，请手动运行 python3 {script_file} 启动守护。")
        return
    subprocess.run(["pm2", "delete", "hedged-lp-bot"], capture_output=True, text=True, check=False)
    logger.info(f"🚀 注册并启动 PM2 守护进程 hedged-lp-bot ({script_file})...")
    start_res = subprocess.run(
        ["pm2", "start", script_file, "-f", "--interpreter", sys.executable, "--name", "hedged-lp-bot"],
        capture_output=True,
        text=True,
        check=False,
    )
    if start_res.returncode != 0:
        logger.warning(f"⚠️ PM2 启动 hedged-lp-bot 返回异常: {start_res.stderr or start_res.stdout}")
        return
    subprocess.run(["pm2", "save"], capture_output=True, text=True, check=False)
    logger.info(f"✅ 24 小时守护机器人 ({script_file}) 已在后台运行并固化。")


def _build_clients() -> Dict[str, Any]:
    load_dotenv(override=True)
    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc").strip()
    if "eth-mainnet" in rpc_url:
        raise RuntimeError("ARBITRUM_RPC_URL 不能为 eth-mainnet，请使用 Arbitrum One RPC")

    priv_key = os.getenv("ARBITRUM_PRIVATE_KEY", "").strip()
    if _is_placeholder(priv_key):
        raise RuntimeError("未配置 ARBITRUM_PRIVATE_KEY")

    w3, _, _ = build_resilient_arbitrum_web3(primary_url=rpc_url, timeout=20)

    arb_account = eth_account.Account.from_key(priv_key)
    hl_main_raw = os.getenv("HL_MAIN_ADDRESS", "").strip()
    hl_main_addr = arb_account.address if _is_placeholder(hl_main_raw) else Web3.to_checksum_address(hl_main_raw)

    hl_agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()
    if _is_placeholder(hl_agent_key):
        if hl_main_addr.lower() != arb_account.address.lower():
            raise RuntimeError("分离钱包模式必须在 .env 中配置 HL_AGENT_PRIVATE_KEY")
        exchange = Exchange(arb_account, constants.MAINNET_API_URL)
    else:
        agent_acc = eth_account.Account.from_key(hl_agent_key)
        exchange = Exchange(agent_acc, constants.MAINNET_API_URL, account_address=hl_main_addr)

    info = Info(constants.MAINNET_API_URL, skip_ws=True)
    meta_and_ctxs = None
    last_err = None
    for attempt in range(2):
        try:
            meta_and_ctxs = info.meta_and_asset_ctxs()
            break
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.8)
    if meta_and_ctxs is None:
        raise RuntimeError(f"Hyperliquid 市场元数据获取失败: {last_err}")

    mkt_map = extract_hl_market_ctx_map(meta_and_ctxs, ("ETH", "BTC"))
    eth_sz_decimals = mkt_map["ETH"]["sz_decimals"]
    mark_px = mkt_map["ETH"]["mark_px"]
    btc_sz_decimals = mkt_map["BTC"]["sz_decimals"]
    btc_mark_px = mkt_map["BTC"]["mark_px"]

    return {
        "dry_run": dry_run,
        "w3": w3,
        "arb_account": arb_account,
        "hl_main_addr": hl_main_addr,
        "info": info,
        "exchange": exchange,
        "mkt_map": mkt_map,
        "eth_sz_decimals": eth_sz_decimals,
        "mark_px": mark_px,
        "btc_sz_decimals": btc_sz_decimals,
        "btc_mark_px": btc_mark_px,
    }


def _close_hl_coin_position(ctx: Dict[str, Any], coin: str, slippage: float) -> None:
    dry_run = ctx["dry_run"]
    info: Info = ctx["info"]
    exchange: Exchange = ctx["exchange"]
    hl_main_addr: str = ctx["hl_main_addr"]
    sym = (coin or "ETH").strip().upper()

    meta_and_ctxs = info.meta_and_asset_ctxs()
    universe = meta_and_ctxs[0]["universe"]
    idx = next(i for i, a in enumerate(universe) if a["name"] == sym)
    sz_dec = int(universe[idx]["szDecimals"])
    mark_px = float(meta_and_ctxs[1][idx]["markPx"])

    if not dry_run:
        try:
            open_orders = info.open_orders(hl_main_addr) or []
            for o in open_orders:
                if str(o.get("coin") or "").upper() == sym and o.get("oid"):
                    exchange.cancel(sym, int(o["oid"]))
        except Exception as cancel_err:
            logger.warning(f"⚠️ 清理 {sym} 挂单提示: {cancel_err}")

    user_state = info.user_state(hl_main_addr)
    coin_szi = 0.0
    for p in user_state.get("assetPositions", []):
        pos = p.get("position", {})
        if pos.get("coin") == sym:
            coin_szi = float(pos.get("szi", 0.0))
            break

    if abs(coin_szi) < (10 ** (-sz_dec)) or abs(coin_szi) * mark_px < 10.5:
        logger.info(f"ℹ️ Hyperliquid 当前无 {sym} 永续持仓，跳过平仓。")
        return

    is_buy = coin_szi < 0
    sz = _round_sz(abs(coin_szi), sz_dec)
    slip_candidates = [slippage, max(slippage * 2.0, 0.04)] if slippage >= 0.015 else [slippage]

    for idx_s, cur_slip in enumerate(slip_candidates):
        raw_px = mark_px * (1 + cur_slip) if is_buy else mark_px * (1 - cur_slip)
        limit_px = _format_hl_px(raw_px, sz_dec)

        if dry_run:
            logger.info(f"[DRY_RUN] 将在 Hyperliquid {'买入平空' if is_buy else '卖出平多'} {sz} {sym} (滑点上限 {cur_slip*100:.1f}%, 限价=${limit_px})")
            return

        logger.info(f"⚡ 正在市价级滑点平掉 Hyperliquid {sym} 仓位: {sz} {sym} (限价=${limit_px}, 滑点 {cur_slip*100:.1f}%)...")
        res = exchange.order(sym, is_buy, sz, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=True)
        logger.info(f"✅ Hyperliquid 平仓响应: {res}")
        if res.get("status") != "ok":
            if idx_s < len(slip_candidates) - 1:
                time.sleep(0.5)
                continue
            raise RuntimeError(f"Hyperliquid {sym} 平仓失败: {res}")
        statuses = res.get("response", {}).get("data", {}).get("statuses", [])
        rejected = next((st["error"] for st in statuses if isinstance(st, dict) and "error" in st), None)
        if rejected:
            if idx_s < len(slip_candidates) - 1:
                logger.warning(f"⚠️ IOC 平仓未立即吃满 ({rejected})，正在提高紧急滑点至 {slip_candidates[idx_s+1]*100:.1f}% 重试...")
                time.sleep(0.5)
                continue
            raise RuntimeError(f"Hyperliquid {sym} 平仓被拒: {rejected}")
        return


def _close_hl_eth_position(ctx: Dict[str, Any], slippage: float) -> None:
    _close_hl_coin_position(ctx, "ETH", slippage)


def unwind_all_to_usdc(emergency: bool = False) -> Dict[str, Any]:
    """安全撤出所有策略仓位：先平 Hyperliquid 空单 -> 撤双池 LP -> 判断锚定方向后再决定是否换回 USDC"""
    ctx = _build_clients()
    dry_run = ctx["dry_run"]
    w3: Web3 = ctx["w3"]
    arb_account = ctx["arb_account"]
    info: Info = ctx["info"]
    hl_main_addr: str = ctx["hl_main_addr"]

    hl_slip = 0.02 if emergency else max(float(os.getenv("MAX_SLIPPAGE", "0.005")), 0.008)
    swap_slip = 0.015 if emergency else max(float(os.getenv("MAX_SLIPPAGE", "0.005")), 0.008)
    min_ratio = 0.75 if emergency else 0.88

    # 检查 USDC/USDT0 实时汇率，防止若“USDC 自身脱锚暴跌”时盲目将安全的 USDT0 换给贬值的 USDC
    usdt_per_usdc = 1.0
    try:
        pool_st = get_pool_state(w3, ARB_USDC, ARB_USDT, 100)
        usdt_per_usdc = (
            pool_st["price_1_per_0"]
            if pool_st["token0"].lower() == ARB_USDC.lower()
            else (1.0 / pool_st["price_1_per_0"])
        )
    except Exception as e:
        logger.warning(f"⚠️ 无法预先读取 USDC/USDT0 池汇率，默认按正常锚定处理: {e}")

    # 1. 先平 Hyperliquid ETH + BTC 空单（及杠铃进攻币种/旧网格币种残余仓位），避免撤出 LP 后出现反向裸单/强平风险
    _close_hl_coin_position(ctx, "ETH", slippage=hl_slip)
    _close_hl_coin_position(ctx, "BTC", slippage=hl_slip)
    barbell_coin = normalize_barbell_coin(os.getenv("BARBELL_COIN", "SOL"))
    if barbell_coin not in ("ETH", "BTC"):
        try:
            _close_hl_coin_position(ctx, barbell_coin, slippage=hl_slip)
        except Exception as bb_close_err:
            logger.warning(f"⚠️ 清理杠铃币种 {barbell_coin} 仓位提示: {bb_close_err}")
    grid_coin = (os.getenv("GRID_COIN", "ETH").strip() or "ETH").upper()
    if grid_coin not in ("ETH", "BTC", barbell_coin):
        try:
            _close_hl_coin_position(ctx, grid_coin, slippage=hl_slip)
        except Exception as gd_close_err:
            logger.warning(f"⚠️ 清理网格币种 {grid_coin} 仓位提示: {gd_close_err}")

    # 2. 撤出主策略 LP (ETH/USDC | WBTC/USDC | WBTC/WETH) 与稳健池 (USDC/USDT0) LP 并领取全部本金与手续费
    eth_nft_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")
    stable_nft_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")

    if eth_nft_id > 0:
        try:
            close_and_collect_position(w3, arb_account, eth_nft_id, dry_run=dry_run, min_ratio=min_ratio)
        except Exception as e:
            logger.warning(f"⚠️ 撤出主策略 LP #{eth_nft_id} 时提示: {e}")

    if stable_nft_id > 0:
        try:
            close_and_collect_position(w3, arb_account, stable_nft_id, dry_run=dry_run, min_ratio=min_ratio)
        except Exception as e:
            logger.warning(f"⚠️ 撤出 USDC/USDT0 LP #{stable_nft_id} 时提示: {e}")

    # 3. 将钱包中的 WBTC 与 WETH 兑换为安全 USDC（应急滑点失败时自动放宽至 3% 重试）
    wbtc_raw, _ = get_erc20_balance(w3, ARB_WBTC, arb_account.address)
    if wbtc_raw > 1000:  # > 0.00001 WBTC (~$1)
        try:
            logger.info(f"🔄 正在将 {wbtc_raw / 1e8:.6f} WBTC 兑换为安全 USDC...")
            swap_exact_input_single(
                w3,
                arb_account,
                ARB_WBTC,
                ARB_USDC,
                500,
                wbtc_raw,
                max_slippage=swap_slip,
                dry_run=dry_run,
                external_ref_btc_usd=ctx["btc_mark_px"],
            )
        except Exception as e:
            if emergency and not dry_run:
                try:
                    logger.warning(f"⚠️ WBTC -> USDC 首次滑点不足，启用 3% 应急滑点重试: {e}")
                    swap_exact_input_single(
                        w3,
                        arb_account,
                        ARB_WBTC,
                        ARB_USDC,
                        500,
                        wbtc_raw,
                        max_slippage=0.03,
                        dry_run=False,
                        external_ref_btc_usd=ctx["btc_mark_px"],
                    )
                except Exception as retry_err:
                    logger.warning(f"⚠️ WBTC -> USDC 应急兑换暂未全成（WBTC 仍安全留在钱包）: {retry_err}")
            else:
                logger.warning(f"⚠️ WBTC -> USDC 兑换受滑点或流动性限制暂未全成（代币仍安全留在钱包）: {e}")

    weth_raw, _ = get_erc20_balance(w3, ARB_WETH, arb_account.address)
    if weth_raw > 10 ** 14:  # > 0.0001 WETH
        try:
            logger.info(f"🔄 正在将 {weth_raw / 1e18:.6f} WETH 兑换为安全 USDC...")
            swap_exact_input_single(
                w3,
                arb_account,
                ARB_WETH,
                ARB_USDC,
                500,
                weth_raw,
                max_slippage=swap_slip,
                dry_run=dry_run,
                external_ref_eth_usd=ctx["mark_px"],
            )
        except Exception as e:
            if emergency and not dry_run:
                try:
                    logger.warning(f"⚠️ WETH -> USDC 首次滑点不足，启用 3% 应急滑点重试: {e}")
                    swap_exact_input_single(
                        w3,
                        arb_account,
                        ARB_WETH,
                        ARB_USDC,
                        500,
                        weth_raw,
                        max_slippage=0.03,
                        dry_run=False,
                        external_ref_eth_usd=ctx["mark_px"],
                    )
                except Exception as retry_err:
                    logger.warning(f"⚠️ WETH -> USDC 应急兑换暂未全成（WETH 仍安全留在钱包）: {retry_err}")
            else:
                logger.warning(f"⚠️ WETH -> USDC 兑换受滑点或流动性限制暂未全成（代币仍安全留在钱包）: {e}")

    # 方向保护：仅当 USDC >= 0.992 USDT0 时才将 USDT0 换回 USDC；若 USDC 本身正脱锚下跌，保留更值钱的 USDT0！
    usdt_raw, usdt_dec = get_erc20_balance(w3, ARB_USDT, arb_account.address)
    if usdt_raw > 10 ** (usdt_dec - 1):  # > 0.1 USDT0
        if usdt_per_usdc < 0.992:
            logger.warning(
                f"🛡️ [脱锚反向保护] 当前 1 USDC = {usdt_per_usdc:.4f} USDT0（USDC 偏弱/疑似脱锚），已安全保留 {usdt_raw / (10 ** usdt_dec):.2f} USDT0 在钱包中，避免逆向损毁本金！"
            )
        else:
            try:
                logger.info(f"🔄 正在将 {usdt_raw / (10 ** usdt_dec):.4f} USDT0 兑换为安全 USDC...")
                swap_exact_input_single(w3, arb_account, ARB_USDT, ARB_USDC, 100, usdt_raw, max_slippage=swap_slip, dry_run=dry_run)
            except Exception as e:
                if emergency and not dry_run:
                    try:
                        logger.warning(f"⚠️ USDT0 -> USDC 首次滑点不足，启用 3% 应急滑点重试: {e}")
                        swap_exact_input_single(w3, arb_account, ARB_USDT, ARB_USDC, 100, usdt_raw, max_slippage=0.03, dry_run=False)
                    except Exception as retry_err:
                        logger.warning(f"⚠️ USDT0 -> USDC 应急兑换受滑点限制暂未成（USDT0 仍安全留在钱包）: {retry_err}")
                else:
                    logger.warning(f"⚠️ USDT0 -> USDC 兑换受滑点限制暂未成（USDT0 仍安全留在钱包）: {e}")

    # 4. 读取最新安全港余额并更新 .env / bot_state.json
    if not dry_run:
        update_env_file({"ETH_USDC_NFT_ID": "", "USDC_USDT_NFT_ID": ""})
        os.environ["ETH_USDC_NFT_ID"] = ""
        os.environ["USDC_USDT_NFT_ID"] = ""

    usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, arb_account.address)
    usdt_after_raw, _ = get_erc20_balance(w3, ARB_USDT, arb_account.address)
    weth_after_raw, _ = get_erc20_balance(w3, ARB_WETH, arb_account.address)
    wbtc_after_raw, _ = get_erc20_balance(w3, ARB_WBTC, arb_account.address)
    arb_usdc = usdc_raw / (10 ** usdc_dec)
    arb_usdt = usdt_after_raw / (10 ** usdt_dec)
    arb_weth = weth_after_raw / 1e18
    arb_wbtc = wbtc_after_raw / 1e8
    arb_gas = w3.eth.get_balance(arb_account.address) / 1e18

    hl_combo = get_hl_combined_account_state(info, hl_main_addr)
    hl_val = hl_combo["account_val"]

    idle_total = arb_usdc + arb_usdt + arb_weth * ctx["mark_px"] + arb_wbtc * ctx["btc_mark_px"]
    total_portfolio = hl_val + idle_total
    init_cap_raw = os.getenv("INITIAL_CAPITAL_USD", "").strip()
    baseline = float(init_cap_raw) if init_cap_raw else total_portfolio
    net_pnl = total_portfolio - baseline
    net_pct = (net_pnl / baseline * 100.0) if baseline > 0 else 0.0

    write_state_atomic(
        {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mode": "DRY_RUN" if dry_run else "LIVE",
            "status": "emergency_stopped" if emergency else "unwound",
            "wallet_address": hl_main_addr,
            "guard_status": "EMERGENCY_EXIT" if emergency else "UNWOUND_PENDING_REDEPLOY",
            "effective_threshold_usd": compute_adaptive_rebalance_threshold(
                total_portfolio_usd=total_portfolio,
                lp_val_usd=0.0,
                config_value=resolve_rebalance_threshold_config(os.getenv("REBALANCE_THRESHOLD_USD", "auto"))[0],
            )[0],
            "trades_24h": 0,
            "pnl": {
                "initial_capital_usd": round(baseline, 2),
                "total_portfolio_usd": round(total_portfolio, 2),
                "net_pnl_usd": round(net_pnl, 2),
                "net_pnl_pct": round(net_pct, 2),
                "total_unclaimed_fees_usd": 0.0,
                "eth_lp_fees_usd": 0.0,
                "stable_pool_fees_usd": 0.0,
                "hl_unrealized_pnl_usd": 0.0,
                "arb_gas_eth": round(arb_gas, 5),
                "arb_idle_usdc": round(arb_usdc, 2),
                "arb_idle_usdt": round(arb_usdt, 2),
                "arb_idle_weth": round(arb_weth, 6),
                "arb_idle_wbtc": round(arb_wbtc, 8),
                "arb_idle_total_usd": round(idle_total, 2),
            },
            "uniswap": None,
            "stable_pool": None,
            "hyperliquid": {
                "account_val": round(hl_val, 2),
                "margin_ratio_pct": 0.0,
                "eth_szi": 0.0,
                "btc_szi": 0.0,
                "entry_px": 0.0,
                "unrealized_pnl": 0.0,
                "liquidation_px": None,
                "mark_px": round(ctx["mark_px"], 2),
                "btc_mark_px": round(ctx["btc_mark_px"], 2),
                "annual_funding_pct": 0.0,
            },
            "delta": {"delta_eth": 0.0, "delta_btc": 0.0, "delta_usd": 0.0},
        }
    )

    return {
        "arb_usdc": arb_usdc,
        "hl_val": hl_val,
        "total_portfolio": total_portfolio,
        "dry_run": dry_run,
    }


def _topup_existing_positions(
    ctx: Dict[str, Any], stable_id: int, eth_id: int, internal_redeploy_usd: float = 0.0
) -> None:
    """当双池已在运行且钱包/账户新增投入 USDC 或调整分配比例时，自动维护 Gas 与自适应备用金，再按缺口优先比例原地追加"""
    dry_run = ctx["dry_run"]
    w3: Web3 = ctx["w3"]
    arb_account = ctx["arb_account"]
    info: Info = ctx["info"]
    exchange: Exchange = ctx["exchange"]
    hl_main_addr: str = ctx["hl_main_addr"]
    mkt_map = ctx["mkt_map"]
    mark_px = mkt_map["ETH"]["mark_px"]
    btc_mark_px = mkt_map["BTC"]["mark_px"]
    eth_det = get_uniswap_position_details(w3, eth_id)
    eth_m = extract_lp_pool_metrics(eth_det, eth_mark_px=mark_px, btc_mark_px=btc_mark_px)
    pool_spec = get_lp_pool_spec(eth_m["pair_id"])
    lp_efficiency_mode = (os.getenv("LP_CAPITAL_EFFICIENCY", "standard").strip() or "standard").lower()

    auto_gas_topup = os.getenv("AUTO_GAS_TOPUP", "true").lower() == "true"
    gas_min_usd = float(os.getenv("GAS_MIN_USD", "5.0"))
    gas_target_usd = float(os.getenv("GAS_TARGET_USD", "8.0"))
    idle_reserve_cfg, idle_reserve_migrated = resolve_idle_reserve_config(os.getenv("IDLE_USDC_RESERVE_USD", "auto"))
    if idle_reserve_migrated and not dry_run and os.path.exists(".env"):
        update_env_file({"IDLE_USDC_RESERVE_USD": "auto"})
        os.environ["IDLE_USDC_RESERVE_USD"] = "auto"

    raw_st, raw_lp, raw_hl, alloc_migrated = resolve_alloc_pcts_config(
        os.getenv("ALLOC_STABLE_PCT"),
        os.getenv("ALLOC_HEDGED_LP_PCT"),
        os.getenv("ALLOC_HL_MARGIN_PCT"),
        efficiency_mode=lp_efficiency_mode,
        pool_pair=pool_spec["pair_id"],
    )
    stable_pct, hedged_pct, margin_pct, alloc_safety_note = validate_and_balance_alloc_pcts(
        raw_st,
        raw_lp,
        raw_hl,
        efficiency_mode=lp_efficiency_mode,
        pool_pair=pool_spec["pair_id"],
    )
    if alloc_safety_note:
        logger.warning(f"🛡️ [比例安全自适应] {alloc_safety_note}")
    if (alloc_migrated or alloc_safety_note) and not dry_run and os.path.exists(".env"):
        update_env_file(
            {
                "ALLOC_STABLE_PCT": f"{stable_pct:g}",
                "ALLOC_HEDGED_LP_PCT": f"{hedged_pct:g}",
                "ALLOC_HL_MARGIN_PCT": f"{margin_pct:g}",
            }
        )

    hl_cross_lev_cfg = os.getenv("HL_CROSS_LEVERAGE", "auto").strip() or "auto"
    hl_cross_lev, hl_lev_reason = compute_adaptive_hl_cross_leverage(
        hl_cross_lev_cfg,
        hedged_pct=hedged_pct,
        margin_pct=margin_pct,
        is_dual_volatile=bool(pool_spec["is_dual_volatile"]),
    )

    stable_det = None
    deployed_stable_val = 0.0
    if stable_id > 0:
        try:
            stable_det = get_uniswap_position_details(w3, stable_id)
            if stable_det["liquidity"] > 0:
                deployed_stable_val = stable_det["amount0"] + stable_det["amount1"]
            else:
                stable_det = None
        except Exception:
            stable_det = None

    deployed_eth_val = eth_m["lp_value_usd"]

    hl_combo = get_hl_combined_account_state(info, hl_main_addr)
    user_state = hl_combo["user_state"]
    hl_val = hl_combo["account_val"]
    hl_withdrawable = hl_combo["withdrawable"]
    cur_positions = {"ETH": 0.0, "BTC": 0.0}
    for p in user_state.get("assetPositions", []):
        pos = p.get("position", {})
        c_name = str(pos.get("coin") or "").upper()
        if c_name in cur_positions:
            cur_positions[c_name] = float(pos.get("szi", 0.0))

    usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, arb_account.address)
    arb_usdc = usdc_raw / (10 ** usdc_dec)
    usdt_pre_raw, usdt_pre_dec = get_erc20_balance(w3, ARB_USDT, arb_account.address)
    weth_pre_raw, weth_pre_dec = get_erc20_balance(w3, ARB_WETH, arb_account.address)
    wbtc_pre_raw, wbtc_pre_dec = get_erc20_balance(w3, ARB_WBTC, arb_account.address)
    pre_arb_usdc = arb_usdc
    pre_stable_val = deployed_stable_val
    pre_total_portfolio_est = (
        deployed_stable_val
        + deployed_eth_val
        + hl_val
        + arb_usdc
        + (usdt_pre_raw / (10 ** usdt_pre_dec))
        + ((weth_pre_raw / (10 ** weth_pre_dec)) * mark_px)
        + ((wbtc_pre_raw / (10 ** wbtc_pre_dec)) * btc_mark_px)
    )

    # 若配比已去掉稳健池 (0%) 且链上仍有旧稳健池，先自动撤出并换回 USDC 集中投入主策略
    if stable_pct <= 0 and stable_id > 0 and stable_det is not None and not dry_run:
        logger.info(f"🧹 检测到稳健池配比已设为 0%，自动撤出旧稳健池 #{stable_id} 并合并资金进 {pool_spec['label']} 主池...")
        close_and_collect_position(w3, arb_account, stable_id, dry_run=False)
        usdt_now, usdt_dec = get_erc20_balance(w3, ARB_USDT, arb_account.address)
        if usdt_now > 10 ** (usdt_dec - 1):
            try:
                pool_st_chk = get_pool_state(w3, ARB_USDC, ARB_USDT, 100)
                usdt_per_usdc = (
                    pool_st_chk["price_1_per_0"]
                    if pool_st_chk["token0"].lower() == ARB_USDC.lower()
                    else (1.0 / pool_st_chk["price_1_per_0"])
                )
                if usdt_per_usdc >= 0.992:
                    swap_exact_input_single(w3, arb_account, ARB_USDT, ARB_USDC, 100, usdt_now, max_slippage=0.005, dry_run=False)
            except Exception as sw_err:
                logger.warning(f"⚠️ 合并稳健池 USDT0 -> USDC 提示: {sw_err}")
        update_env_file({"USDC_USDT_NFT_ID": ""})
        os.environ["USDC_USDT_NFT_ID"] = ""
        stable_id = 0
        stable_det = None
        deployed_stable_val = 0.0
        usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, arb_account.address)
        arb_usdc = usdc_raw / (10 ** usdc_dec)

    arb_gas_usd = (w3.eth.get_balance(arb_account.address) / 1e18) * mark_px

    prev_idle_usdc = 0.0
    prev_total_portfolio = 0.0
    prev_stable_val_state = 0.0
    had_prev_state = False
    try:
        import json
        if os.path.exists("bot_state.json"):
            with open("bot_state.json", "r", encoding="utf-8") as bf:
                prev_state = json.load(bf)
                had_prev_state = isinstance(prev_state, dict) and isinstance(prev_state.get("pnl"), dict)
                prev_idle_usdc = float(prev_state.get("pnl", {}).get("arb_idle_usdc", 0.0) or 0.0)
                prev_total_portfolio = float(prev_state.get("pnl", {}).get("total_portfolio_usd", 0.0) or 0.0)
                prev_stable_val_state = float((prev_state.get("stable_pool") or {}).get("value_usd", 0.0) or 0.0)
    except Exception:
        prev_idle_usdc = 0.0
        prev_total_portfolio = 0.0
        prev_stable_val_state = 0.0
        had_prev_state = False

    old_init = float(os.getenv("INITIAL_CAPITAL_USD", "0") or "0")
    total_portfolio_est = deployed_stable_val + deployed_eth_val + hl_val + arb_usdc
    idle_usdc_reserve_target, idle_reserve_reason = compute_adaptive_idle_reserve_usd(total_portfolio_est, idle_reserve_cfg)

    barbell_enabled = os.getenv("BARBELL_ENABLED", "false").lower() == "true"
    barbell_alloc_pct = float(os.getenv("BARBELL_ALLOC_PCT", "20") or "20")
    split = compute_barbell_capital_split(
        total_capital_usd=max(0.0, total_portfolio_est - idle_usdc_reserve_target),
        barbell_enabled=barbell_enabled,
        barbell_alloc_pct=barbell_alloc_pct,
        cash_cow_stable_pct=stable_pct,
        cash_cow_hedged_pct=hedged_pct,
        cash_cow_hl_pct=margin_pct,
    )
    eff_st_pct = float(split["effective_stable_pct"])
    eff_lp_pct = float(split["effective_hedged_lp_pct"])
    eff_hl_pct = float(split["effective_total_hl_pct"])
    barbell_budget_usd = float(split["barbell_budget_usd"])

    hl_bridged_in = 0.0
    if arb_account.address.lower() == hl_main_addr.lower():
        total_short_notional = abs(cur_positions["ETH"]) * mark_px + abs(cur_positions["BTC"]) * btc_mark_px
        target_hl_margin_now = max(
            (total_portfolio_est - idle_usdc_reserve_target) * (eff_hl_pct / 100.0),
            total_short_notional * 0.70 + barbell_budget_usd,
        )
        excess_hl = hl_val - target_hl_margin_now
        if excess_hl >= 25.0 and hl_withdrawable >= 25.0:
            withdraw_amt = round(min(excess_hl, hl_withdrawable - 1.5), 2)
            if withdraw_amt >= 20.0:
                if dry_run:
                    logger.info(f"[DRY_RUN] 检测到 Hyperliquid 账户多余保证金，将自动提现 ${withdraw_amt:.2f} USDC 到 Arbitrum 参与 {eff_st_pct:g}/{eff_lp_pct:g}/{eff_hl_pct:g} 均衡分配...")
                    arb_usdc += withdraw_amt
                    hl_val = max(0.0, hl_val - withdraw_amt)
                    hl_bridged_in = withdraw_amt
                else:
                    logger.info(f"💸 检测到 Hyperliquid 账户存在可释放/新充资金，正在自动提现 ${withdraw_amt:.2f} USDC 回 Arbitrum 统一分配...")
                    main_ex = Exchange(arb_account, constants.MAINNET_API_URL)
                    wres = main_ex.withdraw_from_bridge(withdraw_amt, arb_account.address)
                    if isinstance(wres, dict) and wres.get("status") == "ok":
                        target_arb = arb_usdc + withdraw_amt - 2.0
                        for _ in range(72):
                            time.sleep(5)
                            cur_r, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                            arb_usdc = cur_r / (10 ** usdc_dec)
                            if arb_usdc >= target_arb:
                                break
                        hl_val = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
                        hl_bridged_in = withdraw_amt
                    else:
                        logger.warning(f"⚠️ 从 Hyperliquid 提现盈余提示: {wres}")

    reserves = compute_capital_reserves(
        total_capital_est_usd=total_portfolio_est,
        available_usdc_usd=arb_usdc,
        arb_gas_usd=arb_gas_usd,
        is_topup=True,
        auto_gas_topup=auto_gas_topup,
        gas_min_usd=gas_min_usd,
        gas_target_usd=gas_target_usd,
        idle_usdc_reserve_target=idle_usdc_reserve_target,
    )

    actual_gas_spent = 0.0
    if auto_gas_topup and reserves["gas_topup_usd"] >= 1.5:
        try:
            actual_gas_spent = ensure_arbitrum_gas_eth(
                w3,
                arb_account,
                mark_px,
                gas_min_usd=gas_min_usd,
                gas_target_usd=gas_target_usd,
                min_keep_usdc=0.0 if arb_gas_usd < 2.5 else reserves["reserve_usdc_usd"],
                dry_run=dry_run,
            )
            if not dry_run:
                usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                arb_usdc = usdc_raw / (10 ** usdc_dec)
            else:
                arb_usdc = max(0.0, arb_usdc - actual_gas_spent)
        except Exception as gas_err:
            logger.warning(f"⚠️ 自动补充 Gas 提示: {gas_err}")

    deployable_usdc = round(max(0.0, arb_usdc - reserves["reserve_usdc_usd"]), 2)
    if deployable_usdc < 10.0:
        logger.info(
            f"ℹ️ 钱包当前闲置 {arb_usdc:.2f} USDC（{idle_reserve_reason}），"
            f"超出部分 ${deployable_usdc:.2f} (< $10)，不挪用应急金，直接核对空单并恢复 24h 守护。"
        )
        return

    logger.info(
        f"💰 检测到可追加资金 ${deployable_usdc:.2f} USDC（预留 ${reserves['reserve_usdc_usd']:.2f} 备用金 | {hl_lev_reason}），"
        f"开始按 {eff_st_pct:g}/{eff_lp_pct:g}/{eff_hl_pct:g} 缺口优先自适应分配..."
    )

    if hl_bridged_in > 0 and (eff_st_pct + eff_lp_pct) > 0:
        lp_sum = eff_st_pct + eff_lp_pct
        wf_pools = compute_waterfill_topup_allocation(
            cur_stable_usd=deployed_stable_val,
            cur_eth_lp_usd=deployed_eth_val,
            cur_hl_usd=0.0,
            deployable_usd=deployable_usdc,
            stable_pct=(eff_st_pct / lp_sum) * 100.0,
            hedged_pct=(eff_lp_pct / lp_sum) * 100.0,
            margin_pct=0.0,
        )
        add_hl_usd = 0.0
        add_stable_usd = wf_pools["add_stable_usd"]
        add_eth_usd = wf_pools["add_eth_usd"]
    else:
        wf = compute_waterfill_topup_allocation(
            cur_stable_usd=deployed_stable_val,
            cur_eth_lp_usd=deployed_eth_val,
            cur_hl_usd=hl_val,
            deployable_usd=deployable_usdc,
            stable_pct=eff_st_pct,
            hedged_pct=eff_lp_pct,
            margin_pct=eff_hl_pct,
        )
        add_hl_usd = wf["add_hl_usd"]
        add_stable_usd = wf["add_stable_usd"]
        add_eth_usd = wf["add_eth_usd"]

    if add_hl_usd >= 5.5 and arb_account.address.lower() == hl_main_addr.lower():
        before_hl = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
        if dry_run:
            deposit_usdc_to_hyperliquid(w3, arb_account, add_hl_usd, dry_run=True)
        else:
            deposit_usdc_to_hyperliquid(w3, arb_account, add_hl_usd, dry_run=False)
            logger.info("等待追加保证金到账 Hyperliquid...")
            now_hl = before_hl
            for _ in range(60):
                time.sleep(5)
                now_hl = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
                if now_hl >= before_hl + add_hl_usd * 0.8:
                    break
            logger.info(f"✅ Hyperliquid 追加保证金已到账 (当前净值 ${now_hl:.2f})")
    elif add_hl_usd > 0:
        logger.info(f"ℹ️ 本次 {margin_pct:.0f}% 保证金份额 (${add_hl_usd:.2f}) 低于 HL Bridge2 最低 $5.5 门槛，跳过小额跨链。")

    if stable_pct > 0:
        pool_st = get_pool_state(w3, ARB_USDC, ARB_USDT, 100)
        cur_usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
        max_avail_for_pools_raw = max(0, cur_usdc_raw - int(reserves["reserve_usdc_usd"] * (10 ** usdc_dec)))
        use_st_raw = int(add_stable_usd * (10 ** usdc_dec)) if dry_run else min(int(add_stable_usd * (10 ** usdc_dec)), max_avail_for_pools_raw)

        if use_st_raw > 1_000_000:
            if stable_id > 0 and stable_det is not None and stable_det["in_range"]:
                tick_l, tick_u = stable_det["tick_lower"], stable_det["tick_upper"]
                frac_0 = compute_optimal_token0_value_fraction(pool_st["sqrt_p"], tick_l, tick_u)
                swap_raw = int(use_st_raw * (1.0 - frac_0))
                keep_usdc_raw = use_st_raw - swap_raw
                got_usdt_raw = swap_exact_input_single(w3, arb_account, ARB_USDC, ARB_USDT, 100, swap_raw, max_slippage=0.003, dry_run=dry_run)
                increase_v3_position(w3, arb_account, stable_id, pool_st["token0"], pool_st["token1"], keep_usdc_raw, got_usdt_raw, dry_run=dry_run)
            else:
                stable_range_pct = max(0.0002, min(0.005, float(os.getenv("STABLE_RANGE_PCT", "0.0004"))))
                prev_st_val = 0.0
                if stable_id > 0 and stable_det is not None:
                    logger.info(f"ℹ️ 策略一稳定币池已偏离区间，自动撤出旧池并以 ±{stable_range_pct*100:.2f}% 新中心价重铸...")
                    close_and_collect_position(w3, arb_account, stable_id, dry_run=dry_run)
                    prev_st_val = stable_det["amount0"] + stable_det["amount1"]
                tick_l, tick_u = compute_ticks_for_range(pool_st["current_tick"], pool_st["tick_spacing"], stable_range_pct)
                frac_0 = compute_optimal_token0_value_fraction(pool_st["sqrt_p"], tick_l, tick_u)
                usdc_now, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                usdt_now, _ = get_erc20_balance(w3, ARB_USDT, arb_account.address)
                avail_st = min(max(0, usdc_now - int(reserves["reserve_usdc_usd"] * (10 ** usdc_dec))), int((add_stable_usd + prev_st_val) * (10 ** usdc_dec)))
                swap_raw = max(0, int(avail_st * (1.0 - frac_0)) - usdt_now)
                got_usdt = swap_exact_input_single(w3, arb_account, ARB_USDC, ARB_USDT, 100, swap_raw, 0.003, dry_run=dry_run) if swap_raw > 500_000 else 0
                new_st_id = mint_v3_position(w3, arb_account, pool_st["token0"], pool_st["token1"], 100, tick_l, tick_u, avail_st - swap_raw, usdt_now + got_usdt, dry_run=dry_run)
                if not dry_run:
                    update_env_file({"USDC_USDT_NFT_ID": str(new_st_id)})

    # 3. 追加策略二主池 (WETH/USDC | WBTC/USDC | WBTC/WETH)
    pool_main = get_pool_state(w3, eth_det["token0"], eth_det["token1"], eth_det["fee"])
    max_div = float(os.getenv("MAX_PRICE_DIVERGENCE", "0.02"))
    ext_ref_px = eth_m["ext_ref_display"]
    if ext_ref_px > 0 and abs(pool_main["price_1_per_0"] - ext_ref_px) / ext_ref_px > max_div:
        raise RuntimeError(f"价差熔断触发：Uniswap={pool_main['price_1_per_0']:.5g} vs HL={ext_ref_px:.5g} (>{max_div*100:.1f}%)，已中止追加。")

    cur_usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
    avail_after_reserve_raw = max(0, cur_usdc_raw - int(reserves["reserve_usdc_usd"] * (10 ** usdc_dec)))
    use_eth_raw = int(add_eth_usd * (10 ** usdc_dec)) if dry_run else min(int(add_eth_usd * (10 ** usdc_dec)), avail_after_reserve_raw)

    eth_range_profile = (os.getenv("ETH_RANGE_PROFILE", "turbo").strip() or "turbo").lower()
    funding_guard_enabled = os.getenv("ETH_RANGE_FUNDING_GUARD", "true").lower() == "true"
    cur_funding_ann = (
        (mkt_map["BTC"]["annual_funding"] + mkt_map["ETH"]["annual_funding"]) * 50.0
        if pool_spec["is_dual_volatile"]
        else mkt_map[pool_spec["base_coin"]]["annual_funding"] * 100.0
    )
    range_bounds = fetch_adaptive_eth_range_bounds(
        os.getenv("ETH_RANGE_PCT", "auto"),
        profile=eth_range_profile,
        annual_funding_pct=cur_funding_ann,
        funding_guard_enabled=funding_guard_enabled,
        pool_pair=pool_spec["pair_id"],
    )
    eth_range_pct = float(range_bounds["sym_pct"])
    eth_range_reason = str(range_bounds["reason"])
    p_low = eth_m["price_lower"]
    p_high = eth_m["price_upper"]
    cur_eth_width = ((p_high - p_low) / (p_high + p_low)) if (p_high > p_low > 0) else 0.0
    too_wide_legacy = cur_eth_width >= eth_range_pct * 1.40

    active_eth_id = eth_id
    if use_eth_raw > 1_000_000 or too_wide_legacy:
        if eth_det["in_range"] and not too_wide_legacy:
            tick_l, tick_u = eth_det["tick_lower"], eth_det["tick_upper"]
            frac0 = compute_optimal_token0_value_fraction(pool_main["sqrt_p"], tick_l, tick_u)
            if pool_spec["is_dual_volatile"]:
                sw0 = int(use_eth_raw * frac0)
                sw1 = use_eth_raw - sw0
                got0_raw = swap_exact_input_single(
                    w3, arb_account, ARB_USDC, pool_main["token0"], 500, sw0, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px
                )
                got1_raw = swap_exact_input_single(
                    w3, arb_account, ARB_USDC, pool_main["token1"], 500, sw1, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px
                )
                increase_v3_position(w3, arb_account, eth_id, pool_main["token0"], pool_main["token1"], got0_raw, got1_raw, dry_run=dry_run)
            else:
                swap_raw = int(use_eth_raw * frac0)
                keep_usdc_raw = use_eth_raw - swap_raw
                got0_raw = swap_exact_input_single(
                    w3, arb_account, ARB_USDC, pool_main["token0"], 500, swap_raw, max_slippage=0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px
                )
                increase_v3_position(w3, arb_account, eth_id, pool_main["token0"], pool_main["token1"], got0_raw, keep_usdc_raw, dry_run=dry_run)
        else:
            logger.info(f"ℹ️ 策略二 {pool_spec['label']} 池需重铸 ({'区间显著宽于集中目标，收窄提效' if too_wide_legacy else '已出圈'} | {eth_range_reason})...")
            close_and_collect_position(w3, arb_account, eth_id, dry_run=dry_run)
            tick_l, tick_u = compute_ticks_for_asymmetric_range(
                pool_main["current_tick"], pool_main["tick_spacing"], float(range_bounds["lower_pct"]), float(range_bounds["upper_pct"])
            )
            frac0 = compute_optimal_token0_value_fraction(pool_main["sqrt_p"], tick_l, tick_u)
            tok0_now, dec0 = get_erc20_balance(w3, pool_main["token0"], arb_account.address)
            tok1_now, dec1 = get_erc20_balance(w3, pool_main["token1"], arb_account.address)
            usdc_now, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
            usable_usdc_now = max(0, usdc_now - int(reserves["reserve_usdc_usd"] * (10 ** usdc_dec)))

            if pool_spec["is_dual_volatile"]:
                # 新追加的 USDC 先按目标 frac0 / (1-frac0) 分别兑换成 WBTC 与 WETH，再微调存量差额
                if usable_usdc_now > 1_000_000:
                    add0_u = int(usable_usdc_now * frac0)
                    add1_u = usable_usdc_now - add0_u
                    tok0_now += swap_exact_input_single(w3, arb_account, ARB_USDC, pool_main["token0"], 500, add0_u, 0.005, dry_run=dry_run, external_ref_btc_usd=btc_mark_px)
                    tok1_now += swap_exact_input_single(w3, arb_account, ARB_USDC, pool_main["token1"], 500, add1_u, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px)
                v0_usd = (tok0_now / (10 ** dec0)) * btc_mark_px
                v1_usd = (tok1_now / (10 ** dec1)) * mark_px
                tot_usd = v0_usd + v1_usd
                target0_usd = tot_usd * frac0
                if v0_usd < target0_usd - 2.0 and mark_px > 0:
                    sw1 = min(tok1_now, int(((target0_usd - v0_usd) / mark_px) * (10 ** dec1)))
                    tok0_now += swap_exact_input_single(w3, arb_account, pool_main["token1"], pool_main["token0"], 500, sw1, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px)
                    tok1_now -= sw1
                elif v0_usd > target0_usd + 2.0 and btc_mark_px > 0:
                    sw0 = min(tok0_now, int(((v0_usd - target0_usd) / btc_mark_px) * (10 ** dec0)))
                    tok1_now += swap_exact_input_single(w3, arb_account, pool_main["token0"], pool_main["token1"], 500, sw0, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px)
                    tok0_now -= sw0
                amt0_mint, amt1_mint = tok0_now, tok1_now
            else:
                base_usd_px = btc_mark_px if pool_spec["base_coin"] == "BTC" else mark_px
                v0_usd = (tok0_now / (10 ** dec0)) * base_usd_px
                tot_usd = v0_usd + (usable_usdc_now / (10 ** usdc_dec))
                target0_usd = tot_usd * frac0
                if v0_usd < target0_usd - 2.0:
                    sw_u = min(usable_usdc_now, int((target0_usd - v0_usd) * (10 ** usdc_dec)))
                    tok0_now += swap_exact_input_single(w3, arb_account, ARB_USDC, pool_main["token0"], 500, sw_u, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px)
                    usable_usdc_now -= sw_u
                elif v0_usd > target0_usd + 2.0 and base_usd_px > 0:
                    sw_0 = min(tok0_now, int(((v0_usd - target0_usd) / base_usd_px) * (10 ** dec0)))
                    usable_usdc_now += swap_exact_input_single(w3, arb_account, pool_main["token0"], ARB_USDC, 500, sw_0, 0.005, dry_run=dry_run, external_ref_eth_usd=mark_px, external_ref_btc_usd=btc_mark_px)
                    tok0_now -= sw_0
                amt0_mint, amt1_mint = tok0_now, usable_usdc_now

            active_eth_id = mint_v3_position(w3, arb_account, pool_main["token0"], pool_main["token1"], 500, tick_l, tick_u, amt0_mint, amt1_mint, dry_run=dry_run)
            if not dry_run:
                update_env_file({"ETH_USDC_NFT_ID": str(active_eth_id)})

    if not dry_run:
        cap_adj = compute_topup_capital_adjustment(
            old_init_usd=old_init,
            pre_total_portfolio_usd=pre_total_portfolio_est,
            prev_total_portfolio_usd=prev_total_portfolio,
            pre_arb_usdc=pre_arb_usdc,
            prev_arb_idle_usdc=prev_idle_usdc,
            internal_redeploy_usd=internal_redeploy_usd,
            reserve_usdc_usd=reserves["reserve_usdc_usd"],
            actual_gas_spent_usd=actual_gas_spent,
            had_prev_state=had_prev_state,
            prev_stable_val_usd=prev_stable_val_state,
            pre_stable_val_usd=pre_stable_val,
        )
        new_init = cap_adj["new_init_usd"]
        if abs(new_init - old_init) >= 0.01 or old_init <= 0.0:
            update_env_file({"INITIAL_CAPITAL_USD": f"{new_init:.2f}"})
            os.environ["INITIAL_CAPITAL_USD"] = f"{new_init:.2f}"
            logger.info(
                f"💾 已更新初始本金基准 INITIAL_CAPITAL_USD: ${old_init:.2f} -> ${new_init:.2f} "
                f"(外部净增 ${cap_adj['gross_external_added_usd']:.2f} - 补充Gas ${actual_gas_spent:.2f})"
            )
        else:
            logger.info(
                f"ℹ️ 本次补投/合并为内部存量资金重分配，维持初始本金基准 INITIAL_CAPITAL_USD=${old_init:.2f} 不变"
            )

    # 5. 对齐 Hyperliquid 空单（单币或双币双腿）
    lp_now = get_uniswap_position_details(w3, active_eth_id)
    lp_now_m = extract_lp_pool_metrics(lp_now, eth_mark_px=mark_px, btc_mark_px=btc_mark_px)
    target_shorts = lp_now_m["target_shorts"]
    user_state = info.user_state(hl_main_addr)
    latest_pos = {"ETH": 0.0, "BTC": 0.0}
    for p in user_state.get("assetPositions", []):
        pos = p.get("position", {})
        c_name = str(pos.get("coin") or "").upper()
        if c_name in latest_pos:
            latest_pos[c_name] = float(pos.get("szi", 0.0))

    for coin in ("BTC", "ETH"):
        target_amt = float(target_shorts.get(coin, 0.0) or 0.0)
        cur_c_szi = latest_pos[coin]
        coin_mark = mkt_map[coin]["mark_px"]
        coin_sz_dec = mkt_map[coin]["sz_decimals"]
        delta_coin = (-target_amt) - cur_c_szi
        if abs(delta_coin) * coin_mark >= 10.5:
            is_buy = delta_coin > 0
            sz = _round_sz(abs(delta_coin), coin_sz_dec)
            limit_px = _format_hl_px(coin_mark * (1.005 if is_buy else 0.995), coin_sz_dec)
            if dry_run:
                logger.info(f"[DRY_RUN] 追加后对齐 {coin} 空单: {'买入平空' if is_buy else '卖出加空'} {sz} {coin}")
            else:
                exchange.update_leverage(hl_cross_lev, coin, is_cross=True)
                res = exchange.order(coin, is_buy, sz, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=is_buy)
                logger.info(f"✅ 追加后 HL {coin} 空单对齐结果: {res}")


def _deploy_hl_grid() -> None:
    from grid_bot import AutonomousMakerGridBot

    ctx = _build_clients()
    dry_run = ctx["dry_run"]
    w3: Web3 = ctx["w3"]
    arb_account = ctx["arb_account"]
    info: Info = ctx["info"]
    hl_main_addr: str = ctx["hl_main_addr"]
    grid_coin = (os.getenv("GRID_COIN", "ETH").strip() or "ETH").upper()
    sec_raw = (os.getenv("GRID_SECONDARY_COIN", "PAXG").strip() or "PAXG").upper()
    secondary_coin = sec_raw if sec_raw in ("ETH", "BTC", "HYPE", "SOL", "PAXG") and sec_raw != grid_coin else ""

    eth_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")
    stable_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")
    has_lp = False
    for nid in (eth_id, stable_id):
        if nid > 0:
            try:
                if get_uniswap_position_details(w3, nid)["liquidity"] > 0:
                    has_lp = True
                    break
            except Exception:
                pass

    if has_lp:
        logger.info("🔄 检测到旧 Uniswap V3 LP 仍在持仓，先安全平空并撤出全部 LP 换回 USDC，再统一转入 Hyperliquid 网格...")
        unwind_all_to_usdc(emergency=False)
        ctx = _build_clients()
        w3 = ctx["w3"]
        arb_account = ctx["arb_account"]
        info = ctx["info"]
    else:
        # 切换网格币种（如 HYPE -> ETH+PAXG）或重启网格时，清理全币种遗留挂单与残余持仓，防止旧挂单锁死保证金
        try:
            open_orders = info.open_orders(hl_main_addr) or []
            for o in open_orders:
                sym = str(o.get("coin") or "").upper()
                oid = o.get("oid")
                if sym and oid:
                    if dry_run:
                        logger.info(f"[DRY_RUN] 将撤销遗留网格挂单 {sym} #{oid}")
                    else:
                        ctx["exchange"].cancel(sym, int(oid))
            if open_orders and not dry_run:
                logger.info(f"🧹 已清理 {len(open_orders)} 笔历史遗留 Hyperliquid 挂单，释放占用保证金。")
        except Exception as cancel_err:
            logger.warning(f"⚠️ 清理历史挂单提示: {cancel_err}")

        stale_coins = {grid_coin}
        if secondary_coin:
            stale_coins.add(secondary_coin)
        try:
            user_st = info.user_state(hl_main_addr)
            for p in user_st.get("assetPositions", []):
                pos = p.get("position", {})
                c_name = str(pos.get("coin") or "").upper()
                if c_name and abs(float(pos.get("szi", 0.0) or 0.0)) > 0:
                    stale_coins.add(c_name)
        except Exception:
            pass

        for sym in sorted(stale_coins):
            _close_hl_coin_position(ctx, sym, slippage=0.01)

    if not dry_run and os.path.exists("bot_state.json"):
        try:
            import json
            with open("bot_state.json", "r", encoding="utf-8") as bf:
                old_st = json.load(bf)
            old_mode = str(old_st.get("strategy_mode") or "")
            old_grid = old_st.get("grid") or {}
            old_pri = str(old_grid.get("coin") or "").upper()
            old_sec = str(old_grid.get("secondary_coin") or "").upper()
            target_sec = secondary_coin or ""
            if old_mode != "hl_grid" or old_pri != grid_coin or old_sec != target_sec:
                os.remove("bot_state.json")
                logger.info("🧹 检测到策略模式或网格币种切换，已重置旧状态快照与净值峰值锚点。")
        except Exception:
            pass

    usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, arb_account.address)
    arb_usdc = usdc_raw / (10 ** usdc_dec)
    gas_eth = w3.eth.get_balance(arb_account.address) / 1e18
    gas_usd = gas_eth * ctx["mark_px"]
    if gas_usd < 4.5 and arb_usdc >= 12.0:
        try:
            ensure_arbitrum_gas_eth(w3, arb_account, ctx["mark_px"], gas_min_usd=4.5, gas_target_usd=7.0, min_keep_usdc=8.0, dry_run=dry_run)
            if not dry_run:
                usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                arb_usdc = usdc_raw / (10 ** usdc_dec)
        except Exception as ge:
            logger.warning(f"⚠️ 补充 Gas 提示: {ge}")

    hl_now_val = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
    total_grid_cap_est = hl_now_val + arb_usdc
    reserve_cfg = os.getenv("GRID_ARB_RESERVE_USD", "lean").strip() or "lean"
    split = compute_grid_capital_split(total_capital_usd=total_grid_cap_est, reserve_cfg=reserve_cfg)
    reserve_arb = split["arb_reserve_usd"]
    bridge_amt = round(max(0.0, arb_usdc - reserve_arb), 2)
    logger.info(
        f"💼 网格资金配置 ({reserve_cfg}): 总资产≈${total_grid_cap_est:.2f} -> 保留 Arbitrum 安全垫 ${reserve_arb:.2f} USDC (+Gas ${gas_usd:.2f}), "
        f"目标 Hyperliquid 网格资金 ${split['target_hl_usd']:.2f} (本次需跨链 ${bridge_amt:.2f})"
    )
    if bridge_amt >= 10.0 and arb_account.address.lower() == hl_main_addr.lower():
        before_hl = hl_now_val
        if dry_run:
            logger.info(f"[DRY_RUN] 将把 Arbitrum 钱包超出安全垫的 ${bridge_amt:.2f} USDC 自动划转至 Hyperliquid 参与动态网格...")
        else:
            logger.info(f"🌉 正在将 Arbitrum 超出安全垫的 ${bridge_amt:.2f} USDC 跨链划转至 Hyperliquid 网格保证金账户...")
            deposit_usdc_to_hyperliquid(w3, arb_account, bridge_amt, dry_run=False)
            for _ in range(60):
                time.sleep(5)
                now_hl = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
                if now_hl >= before_hl + bridge_amt * 0.8:
                    break
            logger.info("✅ Hyperliquid 网格保证金划转已到账。")

    if not dry_run and not os.getenv("INITIAL_CAPITAL_USD", "").strip():
        usdc_now_r, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
        hl_now = get_hl_combined_account_state(info, hl_main_addr)["account_val"]
        init_est = hl_now + (usdc_now_r / (10 ** usdc_dec))
        update_env_file({"INITIAL_CAPITAL_USD": f"{init_est:.2f}"})
        os.environ["INITIAL_CAPITAL_USD"] = f"{init_est:.2f}"

    AutonomousMakerGridBot().run_once()


def _flatten_all_hl_positions(ctx: Dict[str, Any], slippage: float) -> None:
    """取消所有 Hyperliquid 未成交挂单并清平主/副币及所有残余永续持仓"""
    dry_run = ctx["dry_run"]
    info: Info = ctx["info"]
    hl_main_addr: str = ctx["hl_main_addr"]
    grid_coin = (os.getenv("GRID_COIN", "ETH").strip() or "ETH").upper()
    sec_raw = (os.getenv("GRID_SECONDARY_COIN", "PAXG").strip() or "PAXG").upper()

    try:
        open_orders = info.open_orders(hl_main_addr) or []
        for o in open_orders:
            sym = str(o.get("coin") or "").upper()
            oid = o.get("oid")
            if sym and oid:
                if dry_run:
                    logger.info(f"[DRY_RUN] 将撤销挂单 {sym} #{oid}")
                else:
                    ctx["exchange"].cancel(sym, int(oid))
    except Exception as cancel_err:
        logger.warning(f"⚠️ 批量撤单提示: {cancel_err}")

    coins_to_close = {grid_coin}
    if sec_raw in ("ETH", "BTC", "HYPE", "SOL", "PAXG") and sec_raw != grid_coin:
        coins_to_close.add(sec_raw)
    try:
        user_st = info.user_state(hl_main_addr)
        for p in user_st.get("assetPositions", []):
            pos = p.get("position", {})
            c_name = str(pos.get("coin") or "").upper()
            if c_name and abs(float(pos.get("szi", 0.0) or 0.0)) > 0:
                coins_to_close.add(c_name)
    except Exception:
        pass

    for sym in sorted(coins_to_close):
        try:
            _close_hl_coin_position(ctx, sym, slippage=slippage)
        except Exception as err:
            logger.warning(f"⚠️ 清平 {sym} 持仓提示: {err}")


def action_deploy() -> None:
    strategy_mode = _get_strategy_mode()
    logger.info("==========================================================")
    logger.info(f"🚀 执行模式 1：【一键智能建仓 / 启动守护 ({strategy_mode})】")
    logger.info("==========================================================")
    stop_daemon_if_running()

    if strategy_mode == "hl_grid":
        _deploy_hl_grid()
        start_daemon_if_available()
        logger.info("🎉 纯 Maker 动态波动网格部署与 24h 守护已全部完成！")
        return

    ctx = _build_clients()

    pool_spec = get_lp_pool_spec(os.getenv("LP_POOL_PAIR", "ETH_USDC"))
    lp_efficiency_mode = (os.getenv("LP_CAPITAL_EFFICIENCY", "standard").strip() or "standard").lower()

    stable_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")
    eth_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")
    has_active_stable = False
    has_active_eth = False
    active_lp_pair = None

    if stable_id > 0:
        try:
            has_active_stable = get_uniswap_position_details(ctx["w3"], stable_id)["liquidity"] > 0
        except Exception:
            pass
    if eth_id > 0:
        try:
            eth_det = get_uniswap_position_details(ctx["w3"], eth_id)
            has_active_eth = eth_det["liquidity"] > 0
            if has_active_eth:
                active_lp_pair = extract_lp_pool_metrics(eth_det, ctx["mark_px"], ctx["btc_mark_px"])["pair_id"]
        except Exception:
            pass

    raw_st, raw_lp, raw_hl, _ = resolve_alloc_pcts_config(
        os.getenv("ALLOC_STABLE_PCT"),
        os.getenv("ALLOC_HEDGED_LP_PCT"),
        os.getenv("ALLOC_HL_MARGIN_PCT"),
        efficiency_mode=lp_efficiency_mode,
        pool_pair=pool_spec["pair_id"],
    )
    stable_pct, _, _, _ = validate_and_balance_alloc_pcts(
        raw_st,
        raw_lp,
        raw_hl,
        efficiency_mode=lp_efficiency_mode,
        pool_pair=pool_spec["pair_id"],
    )
    need_stable_pool = stable_pct > 0

    if has_active_eth and active_lp_pair and active_lp_pair != pool_spec["pair_id"]:
        logger.info(
            f"🔄 检测到目标主池已由 {active_lp_pair} 切换为 {pool_spec['pair_id']} ({pool_spec['label']})，自动安全平仓并重建新池..."
        )
        unwind_all_to_usdc(emergency=False)
        full_autonomous_allocate()
    elif not has_active_eth or (need_stable_pool and not has_active_stable):
        logger.info("ℹ️ 未检测到完整活跃做市仓位，将运行全自动初始资金分配建仓...")
        full_autonomous_allocate()
    else:
        _topup_existing_positions(ctx, stable_id if has_active_stable else 0, eth_id)

    try:
        AutonomousHedgedLPBot().run_once()
    except Exception as e:
        logger.warning(f"⚠️ 同步最新看板状态提示: {e}")

    start_daemon_if_available()
    logger.info("🎉 一键执行（部署/追加 + 24h 守护）已全部完成！")


def action_emergency() -> None:
    strategy_mode = _get_strategy_mode()
    logger.info("==========================================================")
    logger.info(f"🚨 执行模式 2：【黑天鹅 / 极端行情一键避险平仓 ({strategy_mode})】")
    logger.info("==========================================================")
    stop_daemon_if_running()
    if strategy_mode == "hl_grid":
        ctx = _build_clients()
        _flatten_all_hl_positions(ctx, slippage=0.025)
    summary = unwind_all_to_usdc(emergency=True)
    msg = (
        f"🚨 <b>黑天鹅一键避险平仓完成</b>\n"
        f"模式: {'模拟 DRY_RUN' if summary['dry_run'] else '实盘已执行'}\n"
        f"Arbitrum 安全 USDC: ${summary['arb_usdc']:.2f}\n"
        f"Hyperliquid 现金净值: ${summary['hl_val']:.2f}\n"
        f"当前无任何敞口，24h 守护已自动暂停。"
    )
    send_tg(msg)
    logger.info(
        f"✅ 黑天鹅一键避险完成！当前无敞口总资产=${summary['total_portfolio']:.2f} "
        f"(Arbitrum USDC=${summary['arb_usdc']:.2f} + HL=${summary['hl_val']:.2f})，守护进程已暂停。"
    )


def action_restart() -> None:
    strategy_mode = _get_strategy_mode()
    logger.info("==========================================================")
    logger.info(f"🔄 执行模式 3：【一键重新开始（安全清仓 + 重建新仓: {strategy_mode}）】")
    logger.info("==========================================================")
    stop_daemon_if_running()

    if strategy_mode == "hl_grid":
        ctx = _build_clients()
        _flatten_all_hl_positions(ctx, slippage=0.015)
        if not ctx["dry_run"]:
            update_env_file({"INITIAL_CAPITAL_USD": ""})
            os.environ["INITIAL_CAPITAL_USD"] = ""
            if os.path.exists("bot_state.json"):
                try:
                    os.remove("bot_state.json")
                except OSError:
                    pass
        _deploy_hl_grid()
        start_daemon_if_available()
        logger.info("🎉 动态波动网格一键重新开始全部执行完成！")
        return

    unwind_all_to_usdc(emergency=False)

    load_dotenv(override=True)
    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    if not dry_run:
        update_env_file({"ETH_USDC_NFT_ID": "", "USDC_USDT_NFT_ID": "", "INITIAL_CAPITAL_USD": ""})
        for k in ("ETH_USDC_NFT_ID", "USDC_USDT_NFT_ID", "INITIAL_CAPITAL_USD"):
            os.environ[k] = ""
        logger.info("🧹 已清空旧仓位 NFT ID 与旧初始本金，准备按当前总资产与最新市价重新建仓...")
        full_autonomous_allocate()
    else:
        logger.info("[DRY_RUN] 模拟清空旧基线并执行全额重新分配...")
        full_autonomous_allocate()

    try:
        AutonomousHedgedLPBot().run_once()
    except Exception as e:
        logger.warning(f"⚠️ 同步最新看板状态提示: {e}")

    start_daemon_if_available()
    logger.info("🎉 一键重新开始全部执行完成！24 小时守护机器人已就位。")


def action_full_deploy_restart() -> None:
    """一键全面部署并重启 LP_POOL_PAIR 与高收益杠铃策略（强制切回 lp_hedge -> 安全清旧仓 -> 全额建仓 -> 同步面板 -> 重启 PM2 守护）"""
    load_dotenv(override=True)
    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    pool_spec = get_lp_pool_spec(os.getenv("LP_POOL_PAIR", "ETH_USDC"))
    eff_mode = (os.getenv("LP_CAPITAL_EFFICIENCY", "standard").strip() or "standard").lower()
    barbell_enabled = os.getenv("BARBELL_ENABLED", "false").lower() == "true"
    barbell_alloc = float(os.getenv("BARBELL_ALLOC_PCT", "20") or "20")
    barbell_coin = normalize_barbell_coin(os.getenv("BARBELL_COIN", "SOL"))
    barbell_lev = int(float(os.getenv("BARBELL_LEVERAGE", "5") or "5"))

    logger.info("==========================================================")
    logger.info(
        f"🚀 执行模式 4：【一键全面部署并重启 ({pool_spec['pair_id']} · {eff_mode} + "
        f"{'杠铃 ' + str(barbell_alloc) + '% ' + barbell_coin + ' ' + str(barbell_lev) + 'x' if barbell_enabled else '100%现金牛'})】"
    )
    logger.info("==========================================================")

    stop_daemon_if_running()

    if not dry_run and os.path.exists(".env"):
        update_env_file({"STRATEGY_MODE": "lp_hedge"})
    os.environ["STRATEGY_MODE"] = "lp_hedge"

    unwind_all_to_usdc(emergency=False)

    load_dotenv(override=True)
    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    if not dry_run:
        update_env_file({"ETH_USDC_NFT_ID": "", "USDC_USDT_NFT_ID": "", "INITIAL_CAPITAL_USD": ""})
        for k in ("ETH_USDC_NFT_ID", "USDC_USDT_NFT_ID", "INITIAL_CAPITAL_USD"):
            os.environ[k] = ""
        logger.info("🧹 已重置旧 LP NFT ID 与净值基线，准备按最新 LP_POOL_PAIR 与杠铃配比全面建仓...")
    else:
        logger.info("[DRY_RUN] 模拟重置旧基线并全面重建 LP_POOL_PAIR + 杠铃策略组合...")

    full_autonomous_allocate()

    try:
        AutonomousHedgedLPBot().run_once()
    except Exception as e:
        logger.warning(f"⚠️ 同步最新看板状态提示: {e}")

    start_daemon_if_available()
    logger.info("🎉 LP_POOL_PAIR 与高收益杠铃策略全面部署并重启完成！24 小时无人值守守护已就位。")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in ("deploy", "emergency", "restart", "full_deploy_restart"):
        print("用法: python3 ops.py [deploy|emergency|restart|full_deploy_restart]")
        sys.exit(1)

    cmd = sys.argv[1]
    if cmd == "deploy":
        action_deploy()
    elif cmd == "emergency":
        action_emergency()
    elif cmd == "restart":
        action_restart()
    elif cmd == "full_deploy_restart":
        action_full_deploy_restart()
