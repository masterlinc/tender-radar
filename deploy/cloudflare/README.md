# 云部署（Cloudflare Worker 反向代理）

作用：把自有域名（如 `radar.example.com`）转到 CloudBase 云函数，解决三件事——默认测试域名的风险提醒中间页、JSON 被当附件下载、同域 Cookie 与 HTTPS。

```bash
cd deploy/cloudflare
npx --yes wrangler@3 login          # OAuth 授权（需要 workers:write / workers_routes:write / zone:read）
npx --yes wrangler@3 deploy
```

- `wrangler.toml` 里的 `account_id`、`routes.pattern` 换成自己的；`custom_domain = true` 时 Cloudflare 会自动建 DNS 记录与证书，不需要手工加 CNAME。
- `UPSTREAM` / `PREFIX` 在 `src/index.js` 顶部常量里改。
- 自检：`curl -s https://<你的域名>/__edge` 返回上游与转发信息。
