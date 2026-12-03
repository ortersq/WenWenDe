#!/bin/bash
# ==============================================================================
# OpenCloudOS 9 原生 Node.js + PM2 一键部署脚本 (deploy.sh)
# 针对新加坡服务器优化，不使用 Docker，运行在 3005 端口，与现有项目完全隔离
# ==============================================================================

set -e

echo "=================================================================="
echo "🚀 正在开始在 OpenCloudOS 9 上原生部署对冲量化终端..."
echo "=================================================================="

# 1. 检查并安装 Node.js v20 (LTS)
if ! command -v node &> /dev/null || [[ "$(node -v | cut -d'.' -f1 | tr -d 'v')" -lt 18 ]]; then
    echo "[1/5] 正在安装 Node.js v20 LTS..."
    sudo dnf install -y curl git
    curl -fsSL https://rpm.nodesource.com/setup_20.x | sudo bash -
    sudo dnf install -y nodejs
else
    echo "[1/5] Node.js 已安装: $(node -v)"
fi

# 2. 安装 PM2 进程守护工具
if ! command -v pm2 &> /dev/null; then
    echo "[2/5] 正在全局安装 PM2 进程守护工具..."
    sudo npm install -g pm2
else
    echo "[2/5] PM2 已安装。"
fi

# 3. 克隆或更新项目代码
WORK_DIR="$HOME/WenWenDe"
if [ ! -d "$WORK_DIR" ]; then
    echo "[3/5] 正在克隆 GitHub 仓库..."
    git clone https://github.com/ortersq/WenWenDe.git "$WORK_DIR"
else
    echo "[3/5] 仓库已存在，正在拉取最新代码..."
    cd "$WORK_DIR"
    git pull origin main || true
fi

cd "$WORK_DIR"

# 4. 安装依赖并打包
echo "[4/5] 正在安装项目依赖并构建前端..."
npm install
npm run build

# 5. 配置环境变量并使用 PM2 在 3005 端口启动
echo "[5/5] 正在配置环境变量并在 3005 端口启动服务..."
if [ ! -f .env ]; then
    cat << 'EOF' > .env
PORT=3005
NODE_ENV=production
EOF
    echo "✅ 已生成默认 .env 配置文件。"
fi

# 停止旧的 PM2 进程（如果存在）
pm2 delete hedged-lp-terminal || true

# 使用 PM2 启动 server.ts (通过 tsx)
PORT=3005 pm2 start server.ts --interpreter ./node_modules/.bin/tsx --name "hedged-lp-terminal"

pm2 save
pm2 startup || true

echo "=================================================================="
echo "🎉 原生部署成功！"
echo "=================================================================="
echo "🌍 您现在可以通过外网访问："
echo "   http://<您的服务器IP>:3005"
echo "=================================================================="
echo "💡 常用 PM2 管理命令："
echo "   - 查看运行状态: pm2 status"
echo "   - 查看实时日志: pm2 logs hedged-lp-terminal"
echo "   - 重启服务:     pm2 restart hedged-lp-terminal"
echo "   - 停止服务:     pm2 stop hedged-lp-terminal"
echo "=================================================================="
