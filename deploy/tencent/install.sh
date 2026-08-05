#!/usr/bin/env bash
# TenderRadar 业务机会跟进看板 —— 腾讯云 Ubuntu 服务器一键部署脚本
# 适用：腾讯云轻量应用服务器 / CVM（Ubuntu 20.04/22.04）
# 用法：将整个项目上传到服务器后，在项目根目录执行：
#   sudo bash deploy/tencent/install.sh
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/yundian-board}"
PORT="${PORT:-8000}"
SERVICE_NAME="yundian-board"

echo "==> 1/5 准备目录 ${APP_DIR}"
sudo mkdir -p "${APP_DIR}/webapp"
# 复制 webapp 代码（如果当前目录是项目根）
if [ -d "$(pwd)/webapp" ]; then
  sudo rsync -a --delete "$(pwd)/webapp/" "${APP_DIR}/webapp/"
  echo "    已从当前项目复制 webapp → ${APP_DIR}/webapp"
else
  echo "    未找到 ./webapp，请确认在项目根目录执行"
  exit 1
fi

echo "==> 2/5 安装 Python 环境"
sudo apt-get update -qq
sudo apt-get install -y -qq python3-venv python3-pip rsync > /dev/null

echo "==> 3/5 创建虚拟环境并安装依赖"
cd "${APP_DIR}/webapp"
if [ ! -d venv ]; then
  python3 -m venv venv
fi
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet flask

echo "==> 4/5 安装 systemd 服务"
sudo tee /etc/systemd/system/${SERVICE_NAME}.service > /dev/null <<SVC
[Unit]
Description=Yundian Business Opportunity Board
After=network.target

[Service]
WorkingDirectory=${APP_DIR}/webapp
ExecStart=${APP_DIR}/webapp/venv/bin/python app.py
Restart=always
RestartSec=3
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
SVC
sudo systemctl daemon-reload
sudo systemctl enable ${SERVICE_NAME}
sudo systemctl restart ${SERVICE_NAME}

echo "==> 5/5 完成"
sleep 2
sudo systemctl status ${SERVICE_NAME} --no-pager | head -8 || true
IP=$(curl -s --max-time 3 ifconfig.me || echo "本机IP")
echo ""
echo "=================================================="
echo " 部署完成！"
echo " 访问地址: http://${IP}:${PORT}"
echo " 默认账号: admin / admin123 （登录后请修改密码）"
echo " 服务管理: sudo systemctl restart ${SERVICE_NAME} / status / stop"
echo "=================================================="
echo ""
echo ">>> 下一步：请在腾讯云控制台【防火墙/安全组】放行 TCP ${PORT} 端口"
