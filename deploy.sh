#!/bin/bash
# ==============================================================================
# OpenCloudOS 9 系统 Docker 一键部署脚本 (deploy.sh)
# 针对新加坡服务器优化，端口号: 3005，与现有原生程序完全隔离
# ==============================================================================

set -e

echo "=================================================================="
echo "🚀 正在开始在 OpenCloudOS 9 上通过 Docker 部署对冲量化终端..."
echo "=================================================================="

# 1. 检查并安装 Docker 与 Docker Compose (OpenCloudOS 9 使用 dnf)
if ! command -v docker &> /dev/null; then
    echo "[1/4] 正在安装 Docker..."
    sudo dnf remove -y docker docker-client docker-client-latest docker-common docker-latest docker-latest-logrotate docker-logrotate docker-engine || true
    sudo dnf install -y dnf-plugins-core
    sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
    sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    sudo systemctl start docker
    sudo systemctl enable docker
else
    echo "[1/4] Docker 已安装，跳过。"
fi

# 2. 克隆或进入项目目录
WORK_DIR="$HOME/WenWenDe"
if [ ! -d "$WORK_DIR" ]; then
    echo "[2/4] 正在克隆 GitHub 仓库..."
    git clone https://github.com/ortersq/WenWenDe.git "$WORK_DIR"
fi
cd "$WORK_DIR"

# 3. 检查或生成 .env 配置文件
echo "[3/4] 检查环境变量配置..."
if [ ! -f .env ]; then
    cat << 'EOF' > .env
PORT=3005
NODE_ENV=production
EOF
    echo "✅ 已生成默认 .env 配置文件。"
fi

# 4. 通过 Docker Compose 在 3005 端口启动容器
echo "[4/4] 正在构建并启动 Docker 容器 (端口 3005)..."
sudo docker compose down || true
sudo docker compose up -d --build

echo "=================================================================="
echo "🎉 部署成功！"
echo "=================================================================="
echo "🌍 您现在可以通过外网访问："
echo "   http://<您的服务器IP>:3005"
echo "=================================================================="
echo "💡 常用 Docker 管理命令："
echo "   - 查看运行状态: sudo docker ps"
echo "   - 查看实时日志: sudo docker logs -f hedged-lp-terminal"
echo "   - 停止并重启:   sudo docker compose restart"
echo "=================================================================="
