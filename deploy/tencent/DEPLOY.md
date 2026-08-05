# 腾讯云上线部署指南（TenderRadar 业务机会跟进看板）

目标：把 webapp（Flask + SQLite）部署到腾讯云服务器，让团队成员**任何网络**都能访问（无需同一 WiFi）。

## 方式一：腾讯云轻量应用服务器（推荐，约 ¥50-100/月）

1. **购买**：腾讯云控制台 → [轻量应用服务器](https://console.cloud.tencent.com/lighthouse) → 新建
   - 地域：上海/广州（靠近目标地区访问更快）
   - 镜像：Ubuntu 22.04 LTS
   - 套餐：2核2G 起步（本系统很轻量）
2. **放行端口**：控制台 → 防火墙 → 添加规则，放行 **TCP 8000**（或 80）
3. **上传代码**：
   ```bash
   # 本机打包
   tar czf yundian-board.tar.gz --exclude='.venv' --exclude='webapp/data/tasks.db' --exclude='webapp/venv' webapp deploy
   # 上传（服务器 IP 替换）
   scp yundian-board.tar.gz ubuntu@<服务器IP>:~/
   ssh ubuntu@<服务器IP>
   tar xzf yundian-board.tar.gz
   cd yundian-board && sudo bash deploy/tencent/install.sh
   ```
4. **访问**：`http://<服务器IP>:8000`（默认账号 admin/admin123，登录后修改）
5. **绑定域名（可选）**：需域名 + ICP 备案才能用 80/443；不备案用 IP:端口 完全可用

## 方式二：已有腾讯云 CVM

同上，确认安全组放行 8000 即可。

## 常见问题

| 问题 | 处理 |
|---|---|
| 外网打不开 | 检查轻量服务器【防火墙】或 CVM【安全组】是否放行 8000 |
| 无法访问 | 确认服务运行：`sudo systemctl status yundian-board`；日志：`journalctl -u yundian-board -n 50` |
| 数据迁移 | 上传本地 `webapp/data/tasks.db` 到服务器同名位置后重启服务 |
| 修改端口 | 编辑 `/etc/systemd/system/yundian-board.service` 的 `--port`（当前写死 8000，可在 app.py 修改）后重启 |

## 安全建议

- 登录后立即修改 admin 默认密码
- 如长时间公开，建议在轻量服务器配置 腾讯云 WAF 或改用 HTTPS（配域名后）
- 数据库定期备份：`sudo cp /opt/yundian-board/webapp/data/tasks.db ~/tasks-$(date +%F).db`
