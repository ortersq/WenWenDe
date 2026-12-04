# WenWenDe Delta 中性对冲 LP 系统：完整策略、`.env` 配置与实盘操作指南

> 本文档**完全依据当前仓库真实源码**（`univ3_helpers.py`、`allocate.py`、`bot.py`、`server.ts`、`deploy.sh`、`.env.example`）编写。  
> 前台网页（`3005` 端口）只保留**实时监控、组合盈亏拆解与 `bot.log` 日志查看**；所有策略原理、`.env` 配置说明、100 USDC 推演与 SSH 操作命令统一汇总于本文档。

---

## 一、`.env` 完整配置项说明（单私钥极简模式）

推荐您**专门新建一个全新的热钱包**（切勿使用存放大额资产的个人主钱包），**同时用于 Arbitrum 链上建仓和 Hyperliquid 永续账户**。

使用同私钥统一模式时，整个 `.env` 只需要您手填 **前 3~4 项**，其余全部支持自动推导或自动回填：

| 变量名 | 是否必填 | 填写内容与说明 |
| :--- | :---: | :--- |
| `PORT` | 默认即可 | 前台监控服务端口，默认 `3005` |
| `NODE_ENV` | 默认即可 | 生产环境 `production`（静态打包服务） |
| `DRY_RUN` | **必填** | 初次运行务必设为 `true`（仅模拟计算不花真钱）；确认无误后改成 `false` 开启实盘 |
| `POLL_INTERVAL_SECONDS` | 默认即可 | 后台守护机器人巡检周期（秒），默认 `30` |
| `ARBITRUM_RPC_URL` | **必填** | **必须是 Arbitrum One (`chainId=42161`) 节点**。<br>若用 Alchemy，务必把 URL 中的 `eth-mainnet` 改为 **`arb-mainnet`**（例如 `https://arb-mainnet.g.alchemy.com/v2/您的Key`）；也可直接用公共节点 `https://arb1.arbitrum.io/rpc` |
| `ARBITRUM_PRIVATE_KEY` | **必填** | 您的策略专用钱包私钥（`0x...`）。脚本会自动推导出钱包地址，用于 Arbitrum 换币/铸造 LP 及 Hyperliquid 同钱包自动提现/下单 |
| `HL_MAIN_ADDRESS` | 可留空 | 同私钥模式下**留空即可**（`allocate.py` 和 `bot.py` 会自动采用 `ARBITRUM_PRIVATE_KEY` 对应的钱包地址）；若您未来改用分离钱包（如邮箱登录），再填入 Hyperliquid 主地址 |
| `HL_AGENT_PRIVATE_KEY` | 可留空 | 同私钥模式下**留空即可**（直接由主私钥签名下单）；若希望进一步隔离权限，可在 Hyperliquid 网页 **More → API** 生成仅有下单权限的代理私钥填入此处 |
| `ETH_USDC_NFT_ID` | **自动回填** | 首次留空。运行实盘 `allocate.py` 或 `bot.py --recenter` 后自动抓取链上真实 Token ID 写入 |
| `USDC_USDT_NFT_ID` | **自动回填** | 首次留空。运行实盘 `allocate.py` 建仓后自动抓取写入 |
| `INITIAL_CAPITAL_USD` | **自动回填** | 首次实盘建仓后自动记录初始总本金（美元），用于前台计算组合真实净盈亏与收益率 |
| `ALLOC_STABLE_PCT` | 默认 `40` | 策略一（`USDC/USDT` 稳健池）占比（%） |
| `ALLOC_HEDGED_LP_PCT` | 默认 `40` | 策略二（`WETH/USDC ±10%` 对冲池）占比（%）。前两项加下一项之和必须等于 `100` |
| `ALLOC_HL_MARGIN_PCT` | 默认 `20` | 留存 Hyperliquid 作为 2x ETH 空单的保证金占比（%） |
| `REBALANCE_THRESHOLD_USD` | 默认 `15.0` | 大资金默认 Delta 纠偏阈值；小资金（如 100 USDC）时 `bot.py` 自动适配为 `max(11.0, min(15.0, lp_val * 0.25))` |
| `MAX_SLIPPAGE` | 默认 `0.005` | 换币与合约限价滑点保护（0.5%） |
| `MAX_PRICE_DIVERGENCE` | 默认 `0.015` | 双预言机价差熔断阈值（Uniswap vs Hyperliquid 偏差 > 1.5% 暂停调仓） |
| `COOLDOWN_SECONDS` | 默认 `300` | 两次对冲下单之间最小冷却时间（秒） |
| `MAX_DAILY_TRADES` | 默认 `10` | 24 小时最大自动下单次数上限 |
| `MARGIN_USAGE_ALERT` | 默认 `0.65` | Hyperliquid 保证金占用率超过 65% 发送预警 |
| `TG_BOT_TOKEN` / `TG_CHAT_ID` | 可选 | Telegram 机器人通知凭证（留空则仅记录日志不推消息） |

---

## 二、核心策略架构与 100 USDC 实盘推演

### 1. 同私钥全自动资金流向 (`allocate.py`)
当您使用**同一个专用钱包**连接 Hyperliquid 并填入 `.env` 的 `ARBITRUM_PRIVATE_KEY` 后，您只需往 Hyperliquid 存入 **100 USDC**，同时往该钱包的 **Arbitrum One 网络** 转入 **$3~$5 等值 ETH** 作为链上 Gas 费：

1. **自动校验**：验证 RPC 为 `chainId=42161`、Arbitrum ETH ≥ `0.0005 ETH`、Hyperliquid 与 Arbitrum 实时余额读取正常。
2. **双向全自动资金调度（同私钥模式下无需手动跨链）**：
   - 若您把 100 USDC 充在 **Arbitrum 钱包** 里：脚本自动调用 `USDC.transfer` 向 Hyperliquid 官方跨链桥 (`0x2Df1c51E09aECF9cacB7bc98cB1742757f163dF7`) 转入 **20% (~20 USDC)** 作为空单保证金（0 桥费），剩余 **80%** 留在 Arbitrum 建双池。
   - 若您把 100 USDC 充在 **Hyperliquid** 里：脚本自动调用 `withdraw_from_bridge` 提现 **81 USDC**（扣 $1 桥费后到账 **80 USDC**）到 Arbitrum 建双池，Hyperliquid 留约 **19 USDC** 作保证金。
3. **策略一（40% ≈ $40）· `USDC/USDT` 极窄区间 LP**：
   - 在 Arbitrum Uniswap V3 `0.01%` 费率池中，用精确数学比例 `compute_optimal_token0_value_fraction` 兑换部分 USDC 为 USDT，并以当前市场 `tick` 为中心在 `±0.2%` 极窄区间铸造 LP，随后自动保存 `USDC_USDT_NFT_ID`。
4. **策略二（40% ≈ $40）· `WETH/USDC` ±10% 集中流动性 LP**：
   - 先核对 Uniswap 池价与 Hyperliquid 标记价偏差 ≤ `1.5%`。
   - 按 `±10%` 区间精确兑换约 `$20` WETH + 保留约 `$20` USDC，在 `0.05%` 费率池铸造 LP，随后自动保存 `ETH_USDC_NFT_ID`。
5. **策略二对冲（20% ≈ $19 保证金）· Hyperliquid 1:1 ETH 空单**：
   - 读取刚铸造出的 LP 内精确 ETH 数量（例如 `0.0076~0.0080 ETH`，价值约 `$19~$20 ≥ $10.5` 交易所最小下单门槛）。
   - 自动将 Hyperliquid ETH 设置为 **2x 全仓杠杆**，卖出做空等量 ETH（占用约 `$10` 保证金，剩余约 `$9` 缓冲防爆仓）。
6. **记录初始基准**：将总投入本金自动写入 `.env` 的 `INITIAL_CAPITAL_USD`，并生成首份 `bot_state.json`。

### 2. 100 USDC 在不同行情下的盈亏推演（数学原理）
假设建仓时 ETH = `$2,500`，投入 `100 USDC`（`$40` 稳健池 + `$40` ETH/USDC ±10% LP + `$19` HL 保证金 + `$1` 桥费）：
- **场景 A：ETH 在 `[$2,250, $2,750]` 区间内横盘震荡**
  - ETH/USDC 池（约 10 倍集中效率）与 USDC/USDT 池持续赚取交易手续费，同时做空 ETH 通常还能收取正向资金费率，波动几乎被空单抵消，净值稳步上行。
- **场景 B：ETH 大涨 +15%（突破 `$2,750` 上限）**
  - LP 内 ETH 已被 Uniswap 自动全部卖成 USDC（ETH 变为 `0`）。
  - `bot.py` 检测到目标空单 `target_szi = 0`，立即自动发送 `reduce_only` 买单平掉全部 ETH 空单锁定 USDC 价值（仅承担少量集中流动性无常损失，远低于纯踏空损失），并发通知提醒您可按需运行 `--recenter` 重开新区间。
- **场景 C：ETH 暴跌 -25%（跌破 `$2,250` 下限）**
  - LP 内 USDC 已被全部换成 ETH 现货。
  - `bot.py` 检测到 LP 持有全额 ETH，**严格保持 1:1 空单持仓不平空**！现货 ETH 下跌的亏损被合约空单的盈利 1:1 对冲抵消，净回撤被锁定在约 `-1.5% ~ -2.5%` 的有限无常损失范围内（而不是裸多的 `-25%` 暴跌）。

---

## 三、24 小时自动守护、风控与异常保护机制 (`bot.py`)

`bot.py` 通过文件锁 `/tmp/hedged_lp_bot.lock` 禁止重复启动多实例，每 `30` 秒循环一次：

1. **自适应纠偏阈值**：`effective_threshold = max(11.0, min(REBALANCE_THRESHOLD_USD, lp_val * 0.25))`，确保每次调仓均满足 Hyperliquid `$10` 最小下单限制。
2. **四重安全熔断 (`check_circuit_breakers`)**：
   - 双预言机价差（Uniswap vs Hyperliquid）`> 1.5%`：立即冻结自动下单。
   - 24 小时调仓次数达到 `10` 次上限：当日冻结。
   - 两次真实成交间隔 `< 300` 秒：冷却期暂缓下单。
   - HL 保证金占用 `> 65%`、负资金费率年化 `< -15%` 或 Arbitrum ETH Gas `< 0.0003 ETH`：自动发出预警。
3. **真实手续费与组合盈亏核算**：每 30 秒计算 `组合总净值 = 稳健池价值 + ETH/USDC LP 价值 + 两池未领手续费 + HL 账户净值 + Arbitrum 钱包闲置 USDC`，与 `INITIAL_CAPITAL_USD` 对比写入 `bot_state.json`，实时展示在 `3005` 端口网页看板。
4. **一键新台阶重置 (`python3 bot.py --recenter`)**：
   - 严格只回收“本次撤出旧 LP 并领取全部手续费的代币增量”，绝不动用稳健池资金；按最新市价重开 `±10%` 新 LP、自动更新 `.env` 中的 `ETH_USDC_NFT_ID`，并立即把 Hyperliquid 空单对齐到新仓位。

---

## 四、OpenCloudOS 9 服务器实操命令清单（无 Docker）

### 1. 首次拉取与原生部署（开放 `3005` 端口）
```bash
rm -rf ~/WenWenDe && git clone https://github.com/ortersq/WenWenDe.git ~/WenWenDe && cd ~/WenWenDe && bash deploy.sh
```

### 2. 日常同步 GitHub 最新代码一键更新
```bash
cd ~/WenWenDe && git pull origin main && source venv/bin/activate && pip install -r requirements.txt && npm install --legacy-peer-deps && npm run build && pm2 restart all
```

### 3. 100 USDC 实盘上线 4 步曲
```bash
# 第一步：填写 .env（填入 ARBITRUM_RPC_URL 和 ARBITRUM_PRIVATE_KEY，先保持 DRY_RUN=true）
nano ~/WenWenDe/.env

# 第二步：模拟预演建仓，核对日志中 RPC、Gas、Hyperliquid 余额和分配比例无误
cd ~/WenWenDe && source venv/bin/activate && python3 allocate.py

# 第三步：将 .env 中的 DRY_RUN=true 改为 DRY_RUN=false 后，正式实盘全自动建仓
python3 allocate.py

# 第四步：启动 24 小时守护机器人，并查看实时日志
cd ~/WenWenDe && pm2 delete hedged-lp-bot || true && pm2 start bot.py --interpreter ./venv/bin/python --name hedged-lp-bot && pm2 save
pm2 logs hedged-lp-bot --lines 50
```

### 4. 价格出圈后手动重置到新区间
```bash
cd ~/WenWenDe && source venv/bin/activate && python3 bot.py --recenter
```
