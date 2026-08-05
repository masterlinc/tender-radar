# 部署与上线联调清单

## 部署环境
- Linux 服务器或长期开机 Mac：`python -m yundian` + systemd/launchd 守护
- wcferry 模式需额外一台 Windows（PC 微信 3.9.x + wcf 服务端），监听服务指向其 host:port

## 上线联调清单（逐项勾选）
- [ ] 真实抓取中国政府采购网，确认选择器与 fixture 一致，否则更新 `LIST_SELECTOR` 并刷新 fixture
- [ ] 真实抓取中国招标投标公共服务平台，校准 `cebpub.py`
- [ ] 配置 `config.yaml` 关键词与 `keyword_mode`
- [ ] 配置 Obsidian `vault_path`，确认「云滇运营管理专区」目录可写（2026-08-04 已迁移并验证可写）
- [ ] `--now` 手动跑一次，群内收到日报
- [ ] wcferry 模式：小号登录，确认群消息能监听、反馈能写入 Obsidian
- [ ] 定时任务连续运行 3 天，检查去重与报告格式

## 常见问题
- 抓不到数据：目标站可能改版 → 更新选择器；或封了 IP → 降低 pages、加长 sleep
- 微信收不到：先 `--now` 用 console 确认报告生成正常，再检查 webhook/群名

## 上线校准记录（2026-08-04 冒烟验证）
- ✅ **ccgp 已真实可用**：需完整浏览器头（`Accept` + `Referer: http://www.ccgp.gov.cn/`）否则被"频繁访问"拦截；真实搜索页日期在 `<span>`（`2026.08.04 20:33:10`），解析已兼容。实测关键词"云南"单页 20 条，二次运行全去重。
- ⚠️ **cebpub 被阿里云 WAF 拦截**（当前网络环境对非浏览器流量直接 405 阻断），解析逻辑已就绪（fixture 测试通过），需在住宅 IP / 浏览器指纹环境联调校准搜索接口。
