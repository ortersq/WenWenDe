#!/bin/bash
# ==============================================================================
# OpenCloudOS 9 原生 Node.js + Python + PM2 一键部署脚本 (deploy.sh)
# 适用系统: OpenCloudOS 9 / RHEL 9 / Rocky 9
# 运行端口: 3005 (前台看板)，后台机器人使用独立 Python 虚拟环境
# ==============================================================================

set -e

echo "=================================================================="
echo "🚀 开始在 OpenCloudOS 9 原生部署对冲 LP 量化终端与后台机器人..."
echo "=================================================================="

# 1. 安装基础系统工具、Python 编译依赖与 Node.js v20 LTS
echo "[1/6] 检查并安装系统依赖与 Node.js v20..."
sudo dnf install -y --allowerasing curl git gcc python3 python3-pip python3-devel
if ! command -v node &> /dev/null || [[ "$(node -v | cut -d'.' -f1 | tr -d 'v')" -lt 18 ]]; then
    curl -fsSL https://rpm.nodesource.com/setup_20.x | sudo bash -
    sudo dnf install -y nodejs
fi
echo "Node.js: $(node -v) | Python3: $(python3 --version)"

# 2. 全局安装 PM2
if ! command -v pm2 &> /dev/null; then
    echo "[2/6] 安装 PM2..."
    sudo npm install -g pm2
else
    echo "[2/6] PM2 已安装。"
fi

# 3. 克隆或更新代码
WORK_DIR="$HOME/WenWenDe"
if [ ! -d "$WORK_DIR" ]; then
    echo "[3/6] 克隆 GitHub 仓库..."
    git clone https://github.com/ortersq/WenWenDe.git "$WORK_DIR"
else
    echo "[3/6] 更新现有仓库代码..."
    cd "$WORK_DIR"
    git pull origin main || true
fi
cd "$WORK_DIR"

# 4. 安装 Python 虚拟环境与依赖
echo "[4/6] 创建 Python 虚拟环境并安装 Web3 / Hyperliquid 依赖..."
if [ ! -d "venv" ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

# 5. 安装前端依赖并打包
echo "[5/6] 安装 Node.js 依赖并构建前台界面..."
npm install --legacy-peer-deps
npm run build

# 6. 初始化 .env 并启动前台看板 (端口 3005)
echo "[6/6] 初始化配置并启动 3005 端口前台服务..."
if [ ! -f .env ]; then
    cp .env.example .env
    echo "✅ 已从 .env.example 复制生成 .env 配置文件。"
fi

pm2 delete hedged-lp-terminal || true
pm2 delete server || true
PORT=3005 NODE_ENV=production pm2 start server.ts -f --interpreter ./node_modules/.bin/tsx --name "hedged-lp-terminal"
pm2 save
pm2 startup || true

echo "=================================================================="
echo "🎉 原生部署完成！"
echo "=================================================================="
echo "🌍 前台监控看板地址: http://<您的服务器IP>:3005"
echo "📌 下一步实操指令："
echo "   1. 填写密钥与参数:  cd ~/WenWenDe && nano .env"
echo "   2. 模拟测试资金分配: source venv/bin/activate && python3 allocate.py"
echo "   3. 确认无误后将 .env 的 DRY_RUN=false 再运行 python3 allocate.py"
echo "   4. 启动24小时守护:   pm2 start bot.py --interpreter ./venv/bin/python --name hedged-lp-bot && pm2 save"
echo "=================================================================="
