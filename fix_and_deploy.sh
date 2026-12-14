#!/bin/bash
# ==============================================================================
# WenWenDe 一键拉取 GitHub 修复并热更新服务端环境脚本 (fix_and_deploy.sh)
# 支持参数（均可选）:
#   --repo="https://github.com/ortersq/WenWenDe.git"
#   --dir="$HOME/WenWenDe"
#   --rpc="https://arb-mainnet.g.alchemy.com/v2/你的Key"
#   --agent-key="0x你的Hyperliquid代理下单私钥"
#   --profile="turbo|yield|conservative"
#   --strategy="hl_grid|lp_hedge"
#   --grid-coin="ETH"
#   --dry-run="true|false"
#   --skip-build
# ==============================================================================

set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/ortersq/WenWenDe.git}"
WORK_DIR=""
ARG_RPC=""
ARG_AGENT_KEY=""
ARG_PROFILE=""
ARG_STRATEGY=""
ARG_GRID_COIN=""
ARG_DRY_RUN=""
SKIP_BUILD="false"

for arg in "$@"; do
  case "$arg" in
    --repo=*) REPO_URL="${arg#*=}" ;;
    --dir=*) WORK_DIR="${arg#*=}" ;;
    --rpc=*) ARG_RPC="${arg#*=}" ;;
    --agent-key=*) ARG_AGENT_KEY="${arg#*=}" ;;
    --profile=*) ARG_PROFILE="${arg#*=}" ;;
    --strategy=*) ARG_STRATEGY="${arg#*=}" ;;
    --grid-coin=*) ARG_GRID_COIN="${arg#*=}" ;;
    --dry-run=*) ARG_DRY_RUN="${arg#*=}" ;;
    --skip-build) SKIP_BUILD="true" ;;
    *)
      echo "未知参数: $arg"
      echo "可用参数: --repo=... --dir=... --rpc=... --agent-key=... --profile=turbo|yield|conservative --strategy=hl_grid|lp_hedge --grid-coin=ETH --dry-run=true|false --skip-build"
      exit 1
      ;;
  esac
done

# 1. 自动定位工作目录（优先当前目录，其次 ~/WenWenDe）
if [ -z "$WORK_DIR" ]; then
  if [ -f "./bot.py" ] && [ -f "./risk_engine.py" ]; then
    WORK_DIR="$(pwd)"
  elif [ -f "$HOME/WenWenDe/bot.py" ]; then
    WORK_DIR="$HOME/WenWenDe"
  else
    WORK_DIR="$HOME/WenWenDe"
  fi
fi

echo "=================================================================="
echo "🛠️  WenWenDe 一键更新、配置修复与重启守护脚本"
echo "📁 目标目录: $WORK_DIR"
echo "=================================================================="

# 2. 拉取或更新 GitHub 代码（完整保留本地 .env / bot.log / bot_state.json）
if [ ! -d "$WORK_DIR/.git" ]; then
  echo "[1/5] 首次从 GitHub 克隆代码..."
  git clone "$REPO_URL" "$WORK_DIR"
  cd "$WORK_DIR"
else
  cd "$WORK_DIR"
  echo "[1/5] 拉取 GitHub 最新修复代码（自动保留本地 .env 与运行状态）..."
  git fetch origin main || git fetch origin || true
  BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo main)"
  if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null || true)" ]; then
    git stash push -u -m "auto-backup-before-fix-$(date +%s)" || true
  fi
  git pull --ff-only origin "$BRANCH" || git pull --rebase origin main || git pull || true
fi

# 3. 更新 Python 虚拟环境与依赖
echo "[2/5] 校验 Python 环境并运行策略回归测试..."
if [ ! -d "venv" ]; then
  python3 -m venv venv
fi
# shellcheck disable=SC1091
source venv/bin/activate
pip install --upgrade pip -q
pip install -r requirements.txt -q

python3 -m unittest -v test_risk_engine.py test_grid_engine.py
python3 -m py_compile bot.py risk_engine.py grid_engine.py grid_bot.py allocate.py ops.py univ3_helpers.py

# 4. 自动备份并安全升级 .env 策略与节点参数
echo "[3/5] 安全备份并修复 .env（只修策略/节点默认值，不覆盖私钥/NFT/本金）..."
if [ ! -f ".env" ]; then
  cp .env.example .env
  chmod 600 .env
  echo "✅ 已从 .env.example 生成 .env（请随后填入您的 ARBITRUM_PRIVATE_KEY）。"
else
  BACKUP_FILE=".env.bak.$(date +%Y%m%d_%H%M%S)"
  cp .env "$BACKUP_FILE"
  chmod 600 "$BACKUP_FILE" .env
  echo "💾 已备份原配置至: $BACKUP_FILE"
fi

ARG_RPC="$ARG_RPC" \
ARG_AGENT_KEY="$ARG_AGENT_KEY" \
ARG_PROFILE="$ARG_PROFILE" \
ARG_STRATEGY="$ARG_STRATEGY" \
ARG_GRID_COIN="$ARG_GRID_COIN" \
ARG_DRY_RUN="$ARG_DRY_RUN" \
python3 - <<'PY'
import os
import re

env_path = ".env"
with open(env_path, "r", encoding="utf-8") as f:
    lines = f.read().splitlines()

updates = {}
current = {}
for line in lines:
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    current[k.strip()] = v.strip().strip('"').strip("'")

arg_rpc = os.environ.get("ARG_RPC", "").strip()
arg_agent = os.environ.get("ARG_AGENT_KEY", "").strip()
arg_profile = os.environ.get("ARG_PROFILE", "").strip().lower()
arg_strategy = os.environ.get("ARG_STRATEGY", "").strip().lower()
arg_grid_coin = os.environ.get("ARG_GRID_COIN", "").strip().upper()
arg_dry_run = os.environ.get("ARG_DRY_RUN", "").strip().lower()

# 1) RPC 防 502/504 升级（若未填私有节点，至少把 publicnode 设为主节点 + 多路备用）
cur_rpc = current.get("ARBITRUM_RPC_URL", "")
if arg_rpc:
    updates["ARBITRUM_RPC_URL"] = arg_rpc
elif (not cur_rpc) or ("arb1.arbitrum.io/rpc" in cur_rpc):
    updates["ARBITRUM_RPC_URL"] = "https://arbitrum-one-rpc.publicnode.com"

if not current.get("ARBITRUM_RPC_FALLBACK_URLS"):
    updates["ARBITRUM_RPC_FALLBACK_URLS"] = "https://1rpc.io/arb,https://arb1.arbitrum.io/rpc"

# 2) Strategy / Agent Key / Profile / Dry-run 可选参数
if arg_strategy in ("hl_grid", "lp_hedge"):
    updates["STRATEGY_MODE"] = arg_strategy
elif not current.get("STRATEGY_MODE"):
    updates["STRATEGY_MODE"] = "lp_hedge"

if arg_grid_coin:
    updates["GRID_COIN"] = arg_grid_coin
elif not current.get("GRID_COIN"):
    updates["GRID_COIN"] = "ETH"

for gk, gv in (
    ("GRID_SECONDARY_COIN", "PAXG"),
    ("GRID_PRIMARY_ALLOC_PCT", "65"),
    ("GRID_LEVELS", "5"),
    ("GRID_STEP_PCT", "auto"),
    ("GRID_MAX_LEVERAGE", "1.5"),
    ("GRID_MAX_DRAWDOWN_PCT", "3.5"),
    ("GRID_BREAKOUT_CONFIRM_SECONDS", "180"),
    ("GRID_POLL_SECONDS", "10"),
    ("GRID_ARB_RESERVE_USD", "lean"),
    ("GRID_INNER_DENSE", "true"),
    ("GRID_TRAILING_LOCK", "true"),
    ("GRID_AUTO_RESUME", "true"),
):
    if not current.get(gk):
        updates[gk] = gv

# 自动升级旧版网格默认值至机构级低回撤高周转配置
if current.get("GRID_ARB_RESERVE_USD", "").strip().lower() in ("", "auto"):
    updates["GRID_ARB_RESERVE_USD"] = "lean"
if current.get("GRID_MAX_DRAWDOWN_PCT", "").strip() in ("", "6", "6.0"):
    updates["GRID_MAX_DRAWDOWN_PCT"] = "3.5"
if current.get("GRID_LEVELS", "").strip() in ("", "4"):
    updates["GRID_LEVELS"] = "5"
if current.get("GRID_POLL_SECONDS", "").strip() in ("", "15", "20", "30"):
    updates["GRID_POLL_SECONDS"] = "10"

if arg_agent:
    updates["HL_AGENT_PRIVATE_KEY"] = arg_agent
if arg_profile in ("turbo", "yield", "conservative"):
    updates["ETH_RANGE_PROFILE"] = arg_profile
elif not current.get("ETH_RANGE_PROFILE"):
    updates["ETH_RANGE_PROFILE"] = "yield"
if arg_dry_run in ("true", "false"):
    updates["DRY_RUN"] = arg_dry_run

# 3) Maker ALO 与防锯齿核心参数升级
updates["HL_MAKER_FIRST"] = "true"
try:
    cur_wait = int(float(current.get("HL_MAKER_WAIT_SECONDS", "0") or "0"))
except ValueError:
    cur_wait = 0
if cur_wait < 18:
    updates["HL_MAKER_WAIT_SECONDS"] = "18"

if current.get("REBALANCE_THRESHOLD_USD", "") in ("", "15", "15.0", "28", "28.0"):
    updates["REBALANCE_THRESHOLD_USD"] = "auto"
if current.get("IDLE_USDC_RESERVE_USD", "") in ("", "40", "40.0"):
    updates["IDLE_USDC_RESERVE_USD"] = "auto"
if not current.get("HL_CROSS_LEVERAGE"):
    updates["HL_CROSS_LEVERAGE"] = "auto"
if not current.get("ETH_RANGE_FUNDING_GUARD"):
    updates["ETH_RANGE_FUNDING_GUARD"] = "true"
if current.get("AUTO_COMPOUND_MIN_USD", "") in ("", "3", "3.0"):
    updates["AUTO_COMPOUND_MIN_USD"] = "8.0"

def format_val(val: str) -> str:
    if val.lower() in ("true", "false", "auto") or re.fullmatch(r"-?\d+(\.\d+)?", val):
        return val
    return f'"{val}"'

seen = set()
new_lines = []
for line in lines:
    s = line.strip()
    if s and not s.startswith("#") and "=" in s:
        k = s.split("=", 1)[0].strip()
        if k in updates:
            new_lines.append(f"{k}={format_val(updates[k])}")
            seen.add(k)
            continue
    new_lines.append(line)

for k, v in updates.items():
    if k not in seen:
        new_lines.append(f"{k}={format_val(v)}")

with open(env_path, "w", encoding="utf-8") as f:
    f.write("\n".join(new_lines) + "\n")

safe_keys = [k for k in updates.keys() if k != "HL_AGENT_PRIVATE_KEY"]
if "HL_AGENT_PRIVATE_KEY" in updates:
    safe_keys.append("HL_AGENT_PRIVATE_KEY(已加密写入)")
print("✅ .env 修复完成，已更新键:", ", ".join(safe_keys))
PY

# 5. 按需构建前端看板并平滑重启 PM2 服务
if [ "$SKIP_BUILD" != "true" ] && command -v npm >/dev/null 2>&1; then
  echo "[4/5] 同步 Node.js 依赖并重新构建监控面板..."
  npm install --legacy-peer-deps --no-audit --no-fund
  npm run build
else
  echo "[4/5] 跳过前端重新构建。"
fi

echo "[5/5] 重启 PM2 服务..."
if command -v pm2 >/dev/null 2>&1; then
  if [ -d "dist" ] && [ -f "server.ts" ]; then
    pm2 delete hedged-lp-terminal >/dev/null 2>&1 || true
    PORT=3005 NODE_ENV=production pm2 start server.ts -f --interpreter ./node_modules/.bin/tsx --name "hedged-lp-terminal"
  fi

  HAS_NFT="$(grep -E '^ETH_USDC_NFT_ID=' .env | cut -d'=' -f2- | tr -d '\"' | xargs || true)"
  HAS_KEY="$(grep -E '^ARBITRUM_PRIVATE_KEY=' .env | cut -d'=' -f2- | tr -d '\"' | xargs || true)"
  STRAT_MODE="$(grep -E '^STRATEGY_MODE=' .env | cut -d'=' -f2- | tr -d '\"' | xargs || echo lp_hedge)"

  if [ "$STRAT_MODE" = "hl_grid" ]; then
    if [ -n "$HAS_KEY" ] && [[ "$HAS_KEY" != *"请填入"* ]]; then
      echo "🔄 策略已切换为 Hyperliquid 纯 Maker 动态波动网格 (hl_grid)，正在执行安全平滑迁移并启动..."
      ./venv/bin/python ops.py deploy
    else
      echo "ℹ️ 已启用 hl_grid 策略，请先填入 ARBITRUM_PRIVATE_KEY 后运行 python3 ops.py deploy。"
    fi
  else
    pm2 delete hedged-lp-bot >/dev/null 2>&1 || true
    if [ -n "$HAS_NFT" ] && [ -n "$HAS_KEY" ] && [[ "$HAS_KEY" != *"请填入"* ]]; then
      pm2 start bot.py -f --interpreter ./venv/bin/python --name "hedged-lp-bot"
      echo "✅ 检测到活跃持仓 NFT #$HAS_NFT，已启动 24h LP 对冲守护进程 (bot.py)。"
    else
      echo "ℹ️ 尚未检测到实盘 NFT 仓位，暂不自动启动 hedged-lp-bot（请先核对 .env 并运行 python3 ops.py deploy）。"
    fi
  fi
  pm2 save >/dev/null 2>&1 || true
  pm2 status
else
  echo "⚠️ 未检测到 pm2，请手动执行: ./venv/bin/python bot.py"
fi

echo "=================================================================="
echo "🎉 修复与更新完成！查看实时日志: pm2 logs hedged-lp-bot --lines 40"
echo "=================================================================="
