# -*- coding: utf-8 -*-
"""
全自动多策略资金分配与链上建仓脚本 (allocate.py)
支持【单私钥统一模式】（只填 ARBITRUM_PRIVATE_KEY 即可全自动跑通）：
  1. 校验 Arbitrum RPC、Gas 余额、Hyperliquid 账户与资金状态
  2. 若 HL 主钱包地址与 Arbitrum 钱包一致（单私钥模式），自动从 HL 提现所需 USDC 至 Arbitrum；
     若为独立邮箱登录账户，则精确提示需在网页提现一次的金额
  3. 自动调用 Uniswap V3 SwapRouter02 与 PositionManager 组建：
     - 策略一：USDC/USDT (0.01% 池，[0.9990, 1.0010] 极窄区间)
     - 策略二：WETH/USDC (0.05% 池，±10% 区间)
  4. 自动提取链上真实 NFT Token ID 及初始总本金并原子写入 .env
  5. 自动在 Hyperliquid 开立与链上 LP ETH 数量 1:1 匹配的永续合约空单
  6. 写入完整 bot_state.json 供监控面板实时读取
"""

import os
import sys
import time
import logging
from decimal import Decimal, ROUND_DOWN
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
    get_uniswap_position_details,
    extract_lp_pool_metrics,
    extract_hl_market_ctx_map,
    update_env_file,
    write_state_atomic,
    get_hl_combined_account_state,
)
from risk_engine import (
    get_lp_pool_spec,
    fetch_adaptive_eth_range_bounds,
    compute_capital_reserves,
    resolve_alloc_pcts_config,
    validate_and_balance_alloc_pcts,
    compute_adaptive_hl_cross_leverage,
    resolve_idle_reserve_config,
    compute_adaptive_idle_reserve_usd,
)
from barbell_engine import compute_barbell_capital_split, normalize_barbell_coin

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("CapitalAllocator")

load_dotenv()


def _is_placeholder(val: str) -> bool:
    v = val.strip()
    return not v or "您的" in v or "请填入" in v or "example" in v.lower()


def round_sz(sz: float, sz_decimals: int) -> float:
    d = Decimal(str(abs(sz))).quantize(Decimal(10) ** (-sz_decimals), rounding=ROUND_DOWN)
    return float(d)


def format_hl_px(px: float, sz_decimals: int) -> float:
    if px >= 10000:
        return float(round(float(f"{px:.5g}")))
    sig_px = float(f"{px:.5g}")
    return round(sig_px, max(0, 6 - sz_decimals))


def full_autonomous_allocate() -> None:
    load_dotenv(override=True)
    logger.info("==========================================================")
    logger.info("🚀 启动【多策略资金智能分配与链上自动建仓引擎】")
    logger.info("==========================================================")

    dry_run = os.getenv("DRY_RUN", "true").lower() == "true"
    rpc_url = os.getenv("ARBITRUM_RPC_URL", "https://arb1.arbitrum.io/rpc").strip()
    arb_priv_key = os.getenv("ARBITRUM_PRIVATE_KEY", "").strip()
    hl_main_addr_raw = os.getenv("HL_MAIN_ADDRESS", "").strip()
    hl_agent_key = os.getenv("HL_AGENT_PRIVATE_KEY", "").strip()

    if "eth-mainnet" in rpc_url:
        logger.error("❌ ARBITRUM_RPC_URL 不能填写以太坊主网地址！请使用 Arbitrum One RPC（如 https://arb1.arbitrum.io/rpc）")
        sys.exit(1)

    if _is_placeholder(arb_priv_key):
        logger.error("❌ 请先在 .env 中配置有效的 ARBITRUM_PRIVATE_KEY")
        sys.exit(1)

    try:
        w3, _, _ = build_resilient_arbitrum_web3(primary_url=rpc_url, timeout=20)
    except Exception as rpc_err:
        logger.error(f"❌ Arbitrum RPC 连接失败: {rpc_err}")
        sys.exit(1)

    arb_account = eth_account.Account.from_key(arb_priv_key)

    # 单私钥模式：若 HL_MAIN_ADDRESS 留空，自动采用 Arbitrum 钱包地址
    if _is_placeholder(hl_main_addr_raw):
        hl_main_addr = arb_account.address
        logger.info(f"ℹ️ HL_MAIN_ADDRESS 未单独指定，自动使用统一钱包地址: {hl_main_addr}")
    else:
        hl_main_addr = Web3.to_checksum_address(hl_main_addr_raw)

    info = Info(constants.MAINNET_API_URL, skip_ws=True)
    # 若 HL_AGENT_PRIVATE_KEY 留空且采用同私钥钱包，直接使用主私钥签名下单；否则使用代理私钥
    if _is_placeholder(hl_agent_key):
        if hl_main_addr.lower() != arb_account.address.lower():
            logger.error("❌ HL_MAIN_ADDRESS 与 ARBITRUM_PRIVATE_KEY 不同，必须填写对应的 HL_AGENT_PRIVATE_KEY")
            sys.exit(1)
        exchange = Exchange(arb_account, constants.MAINNET_API_URL)
        logger.info("ℹ️ HL_AGENT_PRIVATE_KEY 未单独指定，直接使用主钱包私钥执行 Hyperliquid 下单与提现")
    else:
        hl_agent_account = eth_account.Account.from_key(hl_agent_key)
        exchange = Exchange(hl_agent_account, constants.MAINNET_API_URL, account_address=hl_main_addr)

    # 读取实时资金与 Gas
    arb_eth_wei = w3.eth.get_balance(arb_account.address)
    arb_eth_bal = arb_eth_wei / 1e18
    arb_usdc_raw, usdc_dec = get_erc20_balance(w3, ARB_USDC, arb_account.address)
    arb_usdc_bal = arb_usdc_raw / (10 ** usdc_dec)

    hl_combo = None
    meta_and_ctxs = None
    last_err = None
    for attempt in range(2):
        try:
            hl_combo = get_hl_combined_account_state(info, hl_main_addr)
            meta_and_ctxs = info.meta_and_asset_ctxs()
            break
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.8)
    if hl_combo is None or meta_and_ctxs is None:
        logger.error(f"❌ 无法读取 Hyperliquid 实时账户状态: {last_err}")
        sys.exit(1)

    user_state = hl_combo["user_state"]
    spot_state = hl_combo["spot_state"]
    hl_perp_val = hl_combo["perp_val"]
    hl_spot_usdc = hl_combo["spot_usdc"]
    hl_account_val = hl_combo["account_val"]
    hl_withdrawable = hl_combo["withdrawable"]

    mkt_map = extract_hl_market_ctx_map(meta_and_ctxs, ("ETH", "BTC"))
    eth_sz_decimals = mkt_map["ETH"]["sz_decimals"]
    hl_mark_px = mkt_map["ETH"]["mark_px"]
    btc_sz_decimals = mkt_map["BTC"]["sz_decimals"]
    btc_mark_px = mkt_map["BTC"]["mark_px"]

    pool_spec = get_lp_pool_spec(os.getenv("LP_POOL_PAIR", "ETH_USDC"))
    lp_efficiency_mode = (os.getenv("LP_CAPITAL_EFFICIENCY", "standard").strip() or "standard").lower()

    auto_gas_topup = os.getenv("AUTO_GAS_TOPUP", "true").lower() == "true"
    gas_min_usd = float(os.getenv("GAS_MIN_USD", "5.0"))
    gas_target_usd = float(os.getenv("GAS_TARGET_USD", "8.0"))
    idle_reserve_cfg, idle_reserve_migrated = resolve_idle_reserve_config(os.getenv("IDLE_USDC_RESERVE_USD", "auto"))
    if idle_reserve_migrated and not dry_run and os.path.exists(".env"):
        update_env_file({"IDLE_USDC_RESERVE_USD": "auto"})
        os.environ["IDLE_USDC_RESERVE_USD"] = "auto"
    arb_gas_usd = arb_eth_bal * hl_mark_px

    logger.info(f"运行模式: {'模拟 (DRY_RUN=true)' if dry_run else '实盘真实资金 (DRY_RUN=false)'}")
    logger.info(f"目标策略池: {pool_spec['label']} ({pool_spec['pair_id']}) | 资金效率模式: {lp_efficiency_mode}")
    logger.info(f"Arbitrum 钱包 ({arb_account.address}): {arb_eth_bal:.5f} ETH (${arb_gas_usd:.2f} Gas) | {arb_usdc_bal:.2f} USDC")
    logger.info(
        f"Hyperliquid 账户 ({hl_main_addr}): 净值=${hl_account_val:.2f} | 可提现=${hl_withdrawable:.2f} | "
        f"ETH=${hl_mark_px:.2f} | BTC=${btc_mark_px:.2f}"
    )

    if not dry_run:
        if auto_gas_topup and arb_eth_bal < 0.00008:
            logger.error(
                f"❌ Arbitrum 钱包原生 ETH 仅 {arb_eth_bal:.6f} ETH (< ~$0.20)，不足以发起首笔链上换 Gas 交易。\n"
                f"   👉 请先往 Arbitrum 转入极少量原生 ETH（至少 $0.50），之后全自动部署将从 USDC 自动补足至 ${gas_target_usd:.0f} ETH Gas！"
            )
            sys.exit(1)
        elif not auto_gas_topup and arb_eth_bal < 0.0005:
            logger.error("❌ Arbitrum 钱包 ETH Gas 不足 0.0005 ETH（约 $1.2）。请先转入至少 $3~$5 ETH 作为链上交易手续费！")
            sys.exit(1)

    # 读取并自动校准比例与全仓杠杆（standard: 0/68/32；high: 0/78/22 单币 或 0/72/28 双币）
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

    # 检查现有 NFT 是否已存在，并将已部署资产计入总资金（防止半途中断续跑时低估总资产）
    existing_stable_id = int(os.getenv("USDC_USDT_NFT_ID", "0") or "0")
    existing_eth_id = int(os.getenv("ETH_USDC_NFT_ID", "0") or "0")

    need_stable_mint = stable_pct > 0.0
    deployed_stable_usd = 0.0
    if existing_stable_id > 0:
        try:
            d = get_uniswap_position_details(w3, existing_stable_id)
            if d["liquidity"] > 0:
                deployed_stable_usd = d["amount0"] + d["amount1"]
                logger.info(f"ℹ️ 检测到已存在活跃稳定币池 NFT #{existing_stable_id} (~${deployed_stable_usd:.2f})，将跳过重复建仓。")
                need_stable_mint = False
        except Exception:
            pass

    need_eth_mint = True
    deployed_eth_usd = 0.0
    if existing_eth_id > 0:
        try:
            d = get_uniswap_position_details(w3, existing_eth_id)
            if d["liquidity"] > 0:
                lp_m = extract_lp_pool_metrics(d, eth_mark_px=hl_mark_px, btc_mark_px=btc_mark_px)
                deployed_eth_usd = lp_m["lp_value_usd"]
                logger.info(f"ℹ️ 检测到已存在活跃主池 {lp_m['label']} NFT #{existing_eth_id} (~${deployed_eth_usd:.2f})，将跳过重复建仓。")
                need_eth_mint = False
        except Exception:
            pass

    total_capital = hl_account_val + arb_usdc_bal + deployed_stable_usd + deployed_eth_usd
    if total_capital < 40.0:
        logger.error(f"❌ 总资金 (${total_capital:.2f}) 过低。受 Hyperliquid 最小 $10 下单限制，建议至少使用 50~100 USDC。")
        sys.exit(1)

    idle_usdc_reserve_target, idle_reserve_reason = compute_adaptive_idle_reserve_usd(total_capital, idle_reserve_cfg)
    reserves = compute_capital_reserves(
        total_capital_est_usd=total_capital,
        available_usdc_usd=total_capital,
        arb_gas_usd=arb_gas_usd,
        is_topup=False,
        auto_gas_topup=auto_gas_topup,
        gas_min_usd=gas_min_usd,
        gas_target_usd=gas_target_usd,
        idle_usdc_reserve_target=idle_usdc_reserve_target,
    )
    gas_topup_plan_usd = reserves["gas_topup_usd"]
    reserve_usdc_usd = reserves["reserve_usdc_usd"]
    deployable_capital = reserves["deployable_usd"]

    hl_cross_lev_cfg = os.getenv("HL_CROSS_LEVERAGE", "auto").strip() or "auto"
    hl_cross_lev, hl_lev_reason = compute_adaptive_hl_cross_leverage(
        hl_cross_lev_cfg,
        hedged_pct=hedged_pct,
        margin_pct=margin_pct,
        is_dual_volatile=bool(pool_spec["is_dual_volatile"]),
    )

    barbell_enabled = os.getenv("BARBELL_ENABLED", "false").lower() == "true"
    barbell_alloc_pct = float(os.getenv("BARBELL_ALLOC_PCT", "20") or "20")
    barbell_coin = normalize_barbell_coin(os.getenv("BARBELL_COIN", "SOL"))
    barbell_leverage = max(2, min(8, int(float(os.getenv("BARBELL_LEVERAGE", "5") or "5"))))

    split = compute_barbell_capital_split(
        total_capital_usd=deployable_capital,
        barbell_enabled=barbell_enabled,
        barbell_alloc_pct=barbell_alloc_pct,
        cash_cow_stable_pct=stable_pct,
        cash_cow_hedged_pct=hedged_pct,
        cash_cow_hl_pct=margin_pct,
    )

    target_stable_usd = deployable_capital * (split["effective_stable_pct"] / 100.0)
    target_hedged_lp_usd = deployable_capital * (split["effective_hedged_lp_pct"] / 100.0)
    target_cash_cow_hl_usd = deployable_capital * (split["effective_cash_cow_hl_pct"] / 100.0)
    barbell_budget_usd = float(split["barbell_budget_usd"])
    target_hl_margin_usd = target_cash_cow_hl_usd + barbell_budget_usd

    stable_plan_line = (
        f"   1. USDC/USDT 极窄区间 LP ({split['effective_stable_pct']:g}%): ${target_stable_usd:.2f}"
        if stable_pct > 0
        else f"   1. USDC/USDT 稳健池 (0%): 已关闭，资金集中投入 {pool_spec['label']} 主池与 HL 保证金"
    )
    barbell_plan_line = (
        f"\n   4. 杠铃高倍趋势突破进攻腿 ({split['barbell_alloc_pct']:g}% · {barbell_coin} {barbell_leverage}x 逐仓预算): ${barbell_budget_usd:.2f} (留在 HL 保证金等待 4h 唐奇安突破)"
        if split["barbell_enabled"] > 0
        else ""
    )
    logger.info(
        f"📊 全自动资金分配计划 (账户总 USDC ≈ ${total_capital:.2f} | {hl_lev_reason} | {lp_efficiency_mode}效率):\n"
        f"   0. 自动护盘预留 ({idle_reserve_reason}): Gas 补齐 ${gas_topup_plan_usd:.2f} + 钱包追保备用金 ${reserve_usdc_usd:.2f} USDC\n"
        f"{stable_plan_line}\n"
        f"   2. {pool_spec['label']} 自适应集中对冲 LP ({split['effective_hedged_lp_pct']:g}%): ${target_hedged_lp_usd:.2f}\n"
        f"   3. Hyperliquid 空单+杠铃保证金总额 ({split['effective_total_hl_pct']:g}%): ${target_hl_margin_usd:.2f} (对冲 ${target_cash_cow_hl_usd:.2f} + 杠铃 ${barbell_budget_usd:.2f})"
        f"{barbell_plan_line}"
    )

    if target_hedged_lp_usd / 2.0 < 11.0:
        logger.error(
            f"❌ 当前 {pool_spec['label']} LP 的单边敞口价值仅 ${target_hedged_lp_usd/2:.2f}，"
            f"低于 Hyperliquid $10 最小下单门槛！请增加总本金或调高 ALLOC_HEDGED_LP_PCT。"
        )
        sys.exit(1)

    # 检查 Hyperliquid 保证金是否已就位；若开启了 Unified Account / Portfolio Margin，Spot 现货自动共享为合约保证金
    min_required_hl_margin = max(12.0, target_hl_margin_usd - 1.5)
    is_unified = bool(hl_combo.get("is_unified"))

    if is_unified:
        logger.info(f"ℹ️ Hyperliquid 账户已开启 Unified Account (统一账户)，Spot 现货与 Perp 合约共享保证金 (~${hl_account_val:.2f})")
    elif hl_perp_val < min_required_hl_margin and hl_spot_usdc > 0:
        transfer_amt = min(hl_spot_usdc, target_hl_margin_usd - hl_perp_val)
        if transfer_amt >= 2.0:
            logger.info(f"🔄 检测到 Hyperliquid Spot 账户中有 {hl_spot_usdc:.2f} USDC，正在自动转入 Perp 保证金账户 (${transfer_amt:.2f})...")
            if not dry_run:
                try:
                    res = exchange.usd_class_transfer(transfer_amt, to_perp=True)
                    logger.info(f"Spot 转 Perp 回执: {res}")
                    time.sleep(3)
                    combo = get_hl_combined_account_state(info, hl_main_addr)
                    hl_perp_val = combo["perp_val"]
                    hl_spot_usdc = combo["spot_usdc"]
                    hl_account_val = combo["account_val"]
                except Exception as class_err:
                    logger.warning(f"⚠️ 自动 Spot 转 Perp 提示: {class_err}")

    if hl_account_val < min_required_hl_margin:
        deposit_needed = round(max(6.0, target_hl_margin_usd - hl_account_val), 2)
        if arb_account.address.lower() == hl_main_addr.lower() and arb_usdc_bal >= deposit_needed:
            if dry_run:
                deposit_usdc_to_hyperliquid(w3, arb_account, deposit_needed, dry_run=True)
                hl_account_val += deposit_needed
                arb_usdc_bal -= deposit_needed
            else:
                deposit_usdc_to_hyperliquid(w3, arb_account, deposit_needed, dry_run=False)
                logger.info("等待 Hyperliquid 跨链充值入账（约 1~4 分钟）...")
                for _ in range(60):
                    time.sleep(5)
                    now_combo = get_hl_combined_account_state(info, hl_main_addr)
                    hl_account_val = now_combo["account_val"]
                    if hl_account_val >= min_required_hl_margin:
                        break
                if hl_account_val < min_required_hl_margin:
                    logger.error("❌ 等待 Hyperliquid 充值入账超时，请稍后到账后重新运行 python3 allocate.py")
                    sys.exit(1)
                new_arb_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                arb_usdc_bal = new_arb_raw / (10 ** usdc_dec)
                hl_withdrawable = now_combo["withdrawable"]
                logger.info(f"✅ Hyperliquid 充值到账！当前 HL 净值=${hl_account_val:.2f} | Arbitrum 剩余 {arb_usdc_bal:.2f} USDC")
        else:
            msg = (
                f"Hyperliquid 账户保证金不足：当前净值 ${hl_account_val:.2f}，开立 {hl_cross_lev}x 对冲空单需要约 ${target_hl_margin_usd:.2f} 保证金！\n"
                f"   👉 请先打开 Hyperliquid 网页点击【Deposit】，存入约 {deposit_needed:.2f} USDC 到 Hyperliquid ({hl_main_addr})。"
            )
            if dry_run:
                logger.warning(f"⚠️ [DRY_RUN 阻断预警] {msg}")
            else:
                logger.error(f"❌ {msg}")
                sys.exit(1)

    needed_usdc_now = (
        (target_stable_usd if need_stable_mint else 0.0)
        + (target_hedged_lp_usd if need_eth_mint else 0.0)
        + gas_topup_plan_usd
        + reserve_usdc_usd
    )

    # 检查 Arbitrum 钱包 USDC 是否到位（包含 2 池建仓 + Gas 补齐 + $40 追保备用金）；若不足，自动从 Hyperliquid 提现
    if needed_usdc_now > 0 and arb_usdc_bal < needed_usdc_now - 1.5:
        shortfall = needed_usdc_now - arb_usdc_bal
        withdraw_amt = round(shortfall + 1.0, 2)  # 预留 $1 HL 跨链桥费

        if arb_account.address.lower() == hl_main_addr.lower():
            if dry_run:
                logger.info(f"[DRY_RUN] 同私钥统一钱包：将从 Hyperliquid 自动提现 {withdraw_amt} USDC -> {arb_account.address}")
            else:
                if hl_withdrawable < withdraw_amt:
                    logger.error(f"❌ Hyperliquid 可提现余额不足: 需要 ${withdraw_amt:.2f}, 当前可提现 ${hl_withdrawable:.2f}")
                    sys.exit(1)
                logger.info(f"💸 正在从 Hyperliquid 自动提现 ${withdraw_amt:.2f} USDC 到 Arbitrum...")
                main_exchange = Exchange(arb_account, constants.MAINNET_API_URL)
                res = main_exchange.withdraw_from_bridge(withdraw_amt, arb_account.address)
                logger.info(f"提现回执: {res}")
                if not isinstance(res, dict) or res.get("status") != "ok":
                    logger.error(f"❌ Hyperliquid 自动提现请求失败: {res}")
                    sys.exit(1)
                logger.info("等待到账（通常 2~5 分钟）...")
                for _ in range(72):
                    time.sleep(5)
                    new_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
                    arb_usdc_bal = new_raw / (10 ** usdc_dec)
                    if arb_usdc_bal >= needed_usdc_now - 1.5:
                        break
                if arb_usdc_bal < needed_usdc_now - 1.5:
                    logger.error("❌ 等待提现超时，请稍后到账后重新运行 python3 allocate.py")
                    sys.exit(1)
        else:
            logger.warning(
                f"\n⚠️ 检测到您的 Hyperliquid 主钱包 ({hl_main_addr}) 与 Arbitrum 钱包 ({arb_account.address}) 不同。\n"
                f"   👉 请在 Hyperliquid 网页点击【Withdraw -> Arbitrum】向以下地址提现一次：\n"
                f"      接收地址: {arb_account.address}\n"
                f"      建议提现金额: {withdraw_amt:.2f} USDC (扣 $1 桥费后到账约 {shortfall:.2f} USDC)\n"
                f"   到账后再次运行 python3 allocate.py 即可全自动完成后续换币、建池与开空单！"
            )
            if not dry_run:
                sys.exit(0)

    # 自动补齐 Arbitrum 原生 ETH Gas 至 $5~$10 安全区（默认补至 $8），全程无需手动转 ETH
    actual_gas_spent_usd = 0.0
    if auto_gas_topup and gas_topup_plan_usd >= 1.5:
        try:
            actual_gas_spent_usd = ensure_arbitrum_gas_eth(
                w3,
                arb_account,
                hl_mark_px,
                gas_min_usd=gas_min_usd,
                gas_target_usd=gas_target_usd,
                min_keep_usdc=reserve_usdc_usd,
                dry_run=dry_run,
            )
        except Exception as gas_err:
            logger.warning(f"⚠️ 自动补齐 Arbitrum ETH Gas 提示（跳过并将继续部署）: {gas_err}")

    # ================= 策略一：USDC/USDT 极窄区间 LP（若 ALLOC_STABLE_PCT=0 则跳过） =================
    stable_nft_id = existing_stable_id
    if need_stable_mint and target_stable_usd >= 5.0:
        stable_range_pct = max(0.0002, min(0.005, float(os.getenv("STABLE_RANGE_PCT", "0.0004"))))
        logger.info("----------------------------------------------------------")
        logger.info(f"🛡️ [策略一] 开始部署 USDC/USDT 高密极窄区间 LP (${target_stable_usd:.2f}, ±{stable_range_pct*100:.2f}%)")
        pool_st = get_pool_state(w3, ARB_USDC, ARB_USDT, 100)
        tick_l, tick_u = compute_ticks_for_range(pool_st["current_tick"], pool_st["tick_spacing"], stable_range_pct)
        frac_token0 = compute_optimal_token0_value_fraction(pool_st["sqrt_p"], tick_l, tick_u)

        cur_usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
        target_st_raw = int(target_stable_usd * (10 ** usdc_dec))
        total_st_raw = target_st_raw if dry_run else min(target_st_raw, cur_usdc_raw)

        usdc_to_swap_raw = int(total_st_raw * (1.0 - frac_token0))
        usdc_keep_raw = total_st_raw - usdc_to_swap_raw

        usdt_received_raw = swap_exact_input_single(
            w3, arb_account, ARB_USDC, ARB_USDT, 100, usdc_to_swap_raw, max_slippage=0.003, dry_run=dry_run
        )
        stable_nft_id = mint_v3_position(
            w3,
            arb_account,
            pool_st["token0"],
            pool_st["token1"],
            100,
            tick_l,
            tick_u,
            usdc_keep_raw,
            usdt_received_raw,
            dry_run=dry_run,
        )
        if not dry_run:
            update_env_file({"USDC_USDT_NFT_ID": str(stable_nft_id)})
            logger.info(f"💾 已自动保存 USDC_USDT_NFT_ID={stable_nft_id} 到 .env")
    elif stable_pct <= 0 and not dry_run and existing_stable_id <= 0:
        update_env_file({"USDC_USDT_NFT_ID": ""})
        stable_nft_id = 0

    # ================= 策略二：主流动性池（ETH/USDC | WBTC/USDC | WBTC/WETH）自适应区间建仓 =================
    eth_nft_id = existing_eth_id
    target_shorts: dict = {"BTC": 0.0, "ETH": 0.0}
    if need_eth_mint:
        logger.info("----------------------------------------------------------")
        logger.info(f"⚡ [策略二] 开始部署 {pool_spec['label']} 自适应区间做市 LP (${target_hedged_lp_usd:.2f})")
        token_a = ARB_WBTC if pool_spec["base_coin"] == "BTC" else ARB_WETH
        token_b = ARB_WETH if pool_spec["is_dual_volatile"] else ARB_USDC
        pool_main = get_pool_state(w3, token_a, token_b, 500)
        uni_disp_px = pool_main["price_1_per_0"]
        ext_ref_px = (
            (btc_mark_px / hl_mark_px)
            if pool_spec["is_dual_volatile"]
            else (btc_mark_px if pool_spec["base_coin"] == "BTC" else hl_mark_px)
        )
        div = abs(uni_disp_px - ext_ref_px) / ext_ref_px if ext_ref_px > 0 else 0.0
        max_div = float(os.getenv("MAX_PRICE_DIVERGENCE", "0.02"))
        if div > max_div:
            logger.error(f"❌ 价差熔断！Uniswap={uni_disp_px:.5g} vs Hyperliquid={ext_ref_px:.5g} (偏差 {div*100:.2f}% > {max_div*100:.1f}%)")
            sys.exit(1)

        eth_range_cfg = os.getenv("ETH_RANGE_PCT", "auto").strip()
        eth_range_profile = (os.getenv("ETH_RANGE_PROFILE", "turbo").strip() or "turbo").lower()
        funding_guard_enabled = os.getenv("ETH_RANGE_FUNDING_GUARD", "true").lower() == "true"
        if pool_spec["is_dual_volatile"]:
            cur_funding_ann = (mkt_map["BTC"]["annual_funding"] + mkt_map["ETH"]["annual_funding"]) * 50.0
        else:
            cur_funding_ann = mkt_map[pool_spec["base_coin"]]["annual_funding"] * 100.0
        range_bounds = fetch_adaptive_eth_range_bounds(
            eth_range_cfg,
            profile=eth_range_profile,
            annual_funding_pct=cur_funding_ann,
            funding_guard_enabled=funding_guard_enabled,
            pool_pair=pool_spec["pair_id"],
        )
        eth_range_reason = str(range_bounds["reason"])
        logger.info(f"📐 策略二 {pool_spec['label']} LP 区间决策: {eth_range_reason}")

        tick_l, tick_u = compute_ticks_for_asymmetric_range(
            pool_main["current_tick"],
            pool_main["tick_spacing"],
            float(range_bounds["lower_pct"]),
            float(range_bounds["upper_pct"]),
        )
        frac_token0 = compute_optimal_token0_value_fraction(pool_main["sqrt_p"], tick_l, tick_u)

        cur_usdc_raw, _ = get_erc20_balance(w3, ARB_USDC, arb_account.address)
        target_lp_raw = int(target_hedged_lp_usd * (10 ** usdc_dec))
        total_lp_usdc_raw = target_lp_raw if dry_run else min(target_lp_raw, cur_usdc_raw)

        if pool_spec["is_dual_volatile"]:
            usdc_for_0_raw = int(total_lp_usdc_raw * frac_token0)
            usdc_for_1_raw = total_lp_usdc_raw - usdc_for_0_raw
            amt0_raw = swap_exact_input_single(
                w3,
                arb_account,
                ARB_USDC,
                pool_main["token0"],
                500,
                usdc_for_0_raw,
                max_slippage=0.005,
                dry_run=dry_run,
                external_ref_eth_usd=hl_mark_px,
                external_ref_btc_usd=btc_mark_px,
            )
            amt1_raw = swap_exact_input_single(
                w3,
                arb_account,
                ARB_USDC,
                pool_main["token1"],
                500,
                usdc_for_1_raw,
                max_slippage=0.005,
                dry_run=dry_run,
                external_ref_eth_usd=hl_mark_px,
                external_ref_btc_usd=btc_mark_px,
            )
        else:
            usdc_to_0_raw = int(total_lp_usdc_raw * frac_token0)
            amt1_raw = total_lp_usdc_raw - usdc_to_0_raw
            amt0_raw = swap_exact_input_single(
                w3,
                arb_account,
                ARB_USDC,
                pool_main["token0"],
                500,
                usdc_to_0_raw,
                max_slippage=0.005,
                dry_run=dry_run,
                external_ref_eth_usd=hl_mark_px,
                external_ref_btc_usd=btc_mark_px,
            )

        eth_nft_id = mint_v3_position(
            w3,
            arb_account,
            pool_main["token0"],
            pool_main["token1"],
            500,
            tick_l,
            tick_u,
            amt0_raw,
            amt1_raw,
            dry_run=dry_run,
        )
        if not dry_run:
            update_env_file({"ETH_USDC_NFT_ID": str(eth_nft_id)})
            logger.info(f"💾 已自动保存主池 NFT_ID={eth_nft_id} 到 .env (ETH_USDC_NFT_ID)")
            lp_details = get_uniswap_position_details(w3, eth_nft_id)
            lp_m = extract_lp_pool_metrics(lp_details, eth_mark_px=hl_mark_px, btc_mark_px=btc_mark_px)
            target_shorts = lp_m["target_shorts"]
        else:
            if pool_spec["is_dual_volatile"]:
                target_shorts = {"BTC": amt0_raw / (10 ** pool_main["dec0"]), "ETH": amt1_raw / (10 ** pool_main["dec1"])}
            elif pool_spec["base_coin"] == "BTC":
                target_shorts = {"BTC": amt0_raw / (10 ** pool_main["dec0"]), "ETH": 0.0}
            else:
                target_shorts = {"BTC": 0.0, "ETH": amt0_raw / (10 ** pool_main["dec0"])}
    else:
        lp_details = get_uniswap_position_details(w3, eth_nft_id)
        lp_m = extract_lp_pool_metrics(lp_details, eth_mark_px=hl_mark_px, btc_mark_px=btc_mark_px)
        target_shorts = lp_m["target_shorts"]

    # 记录初始投入总本金到 .env（扣除转入原生 Gas ETH 的费用，确保未计算 Gas 余额时的盈亏基准准确）
    if not dry_run and not os.getenv("INITIAL_CAPITAL_USD", "").strip():
        net_init_cap = round(max(10.0, total_capital - actual_gas_spent_usd), 2)
        update_env_file({"INITIAL_CAPITAL_USD": f"{net_init_cap:.2f}"})
        logger.info(f"💾 已记录初始总本金 INITIAL_CAPITAL_USD={net_init_cap:.2f} 到 .env (钱包已额外预留 ~${reserve_usdc_usd:.0f} USDC + Gas)")

    # ================= 策略二后半段：Hyperliquid 1:1 空单对冲 (单币或双币双腿) =================
    logger.info("----------------------------------------------------------")
    for coin in ("BTC", "ETH"):
        target_amt = float(target_shorts.get(coin, 0.0) or 0.0)
        coin_mark = mkt_map[coin]["mark_px"]
        coin_sz_dec = mkt_map[coin]["sz_decimals"]
        current_szi = 0.0
        for p in user_state.get("assetPositions", []):
            pos = p.get("position", {})
            if pos.get("coin") == coin:
                current_szi = float(pos.get("szi", 0.0))
                break

        if target_amt <= 0.0 and abs(current_szi) * coin_mark < 10.5:
            continue

        logger.info(f"🛡️ [策略二对冲 · {coin}] 检查并对齐 HL 空单 (目标: -{target_amt:.5f} {coin}, 当前: {current_szi:+.5f})...")
        delta_coin = (-target_amt) - current_szi
        delta_usd = abs(delta_coin) * coin_mark
        if delta_usd >= 10.5:
            is_buy = delta_coin > 0
            sz = round_sz(abs(delta_coin), coin_sz_dec)
            raw_px = coin_mark * 1.005 if is_buy else coin_mark * 0.995
            limit_px = format_hl_px(raw_px, coin_sz_dec)
            if dry_run:
                logger.info(
                    f"[DRY_RUN] 将在 Hyperliquid 设置 {coin} {hl_cross_lev}x 全仓杠杆并下单: "
                    f"{'买入平空' if is_buy else '卖出做空'} {sz} {coin} (~${sz * coin_mark:.2f})"
                )
            else:
                exchange.update_leverage(hl_cross_lev, coin, is_cross=True)
                res = exchange.order(coin, is_buy, sz, limit_px, {"limit": {"tif": "Ioc"}}, reduce_only=is_buy)
                logger.info(f"✅ Hyperliquid {coin} 初始空单对冲结果: {res}")
        else:
            logger.info(f"✅ Hyperliquid {coin} 空单已基本对齐 (偏差仅 ${delta_usd:.2f} < $10.5 最小单阈值)")

    if barbell_enabled and barbell_coin not in pool_spec["hedge_coins"]:
        if dry_run:
            logger.info(f"[DRY_RUN] 将在 Hyperliquid 预配置杠铃进攻币种 {barbell_coin} 为 {barbell_leverage}x 逐仓模式 (预算 ${barbell_budget_usd:.2f})")
        else:
            try:
                exchange.update_leverage(barbell_leverage, barbell_coin, is_cross=False)
                logger.info(f"⚔️ 已预先同步杠铃进攻腿 {barbell_coin} 为 {barbell_leverage}x 逐仓模式 (预算 ${barbell_budget_usd:.2f})")
            except Exception as lev_err:
                logger.warning(f"⚠️ 同步杠铃 {barbell_coin} 逐仓杠杆提示: {lev_err}")

    write_state_atomic(
        {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "strategy_mode": "lp_hedge",
            "mode": "DRY_RUN" if dry_run else "LIVE",
            "status": "allocated",
            "wallet_address": hl_main_addr,
            "lp_pool_pair": pool_spec["pair_id"],
            "eth_usdc_nft_id": eth_nft_id,
            "usdc_usdt_nft_id": stable_nft_id,
            "target_short_eth": float(target_shorts.get("ETH", 0.0) or 0.0),
            "target_short_btc": float(target_shorts.get("BTC", 0.0) or 0.0),
            "barbell": {
                "enabled": barbell_enabled,
                "coin": barbell_coin,
                "alloc_pct": float(split["barbell_alloc_pct"]),
                "budget_usd": barbell_budget_usd,
                "leverage": barbell_leverage,
                "status": "WAIT_BREAKOUT" if barbell_enabled else "DISABLED",
                "action": "INITIALIZED" if barbell_enabled else "DISABLED",
                "reason": "资金配比已就位，等待 bot.py 巡检突破信号" if barbell_enabled else "未开启杠铃进攻腿",
            },
        }
    )

    logger.info("==========================================================")
    logger.info("🎉 资金分配与建仓流程执行完毕！请启动 bot.py 进入 24 小时守护对冲。")
    logger.info("==========================================================")


if __name__ == "__main__":
    full_autonomous_allocate()
