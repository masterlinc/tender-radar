#!/usr/bin/env bash
# TenderRadar 业务机会看板 —— Cloudflare Tunnel 公网隧道
# 免费、无需账号。重启后会生成新的随机域名（需重新分享链接）。
# 用法：bash deploy/tencent/tunnel.sh
set -e
PUBLIC_URL_FILE="$(dirname "$0")/../../webapp/data/public_url.txt"

# 确保本地服务在运行
if ! curl -s -o /dev/null http://127.0.0.1:8000/login; then
  echo "本地看板未运行，先启动 webapp..."
  (cd "$(dirname "$0")/../../webapp" && nohup ../.venv/bin/python app.py > /tmp/yd_webapp.log 2>&1 &)
  sleep 3
fi

# 启动隧道
echo "正在创建 Cloudflare 隧道..."
nohup cloudflared tunnel --url http://127.0.0.1:8000 --no-autoupdate > /tmp/cloudflared.log 2>&1 &
sleep 6

URL=$(grep -oE "https://[a-z0-9-]+\.trycloudflare\.com" /tmp/cloudflared.log | head -1)
if [ -n "$URL" ]; then
  echo "$URL" > "$PUBLIC_URL_FILE"
  echo "============================================"
  echo " ✅ 公网地址: $URL"
  echo "    已保存到: $PUBLIC_URL_FILE"
  echo " ⚠️  免费隧道无 uptime 保证；重启后域名会变，请重新分享"
  echo "============================================"
else
  echo "❌ 隧道地址生成失败，查看日志: /tmp/cloudflared.log"
fi
