# TenderRadar · 标讯雷达

> 🌐 **Language**: [中文](README.md) · [English](README.en.md)

> 抓取目标地区各部门（税务/教育/医疗/交通等）的招标与业务机会 → 按业务部门分配 → 在线看板协作跟进 → 周会报表 Review → 进展沉淀 Obsidian。
> 面向个人与团队的业务机会跟踪：以公开招标信息为核心数据源，支撑「搜集 → 分配 → 跟进 → 复盘」闭环。

**品牌视觉**：标讯雷达蓝 `#0060B0` + 强调橙 `#FF9900`（标讯雷达品牌视觉体系）。

## 🚩 当前主线：R1 商用版（`r1/`）

仓库里有两套实现：

| | `r1/`（主线，线上跑的就是它） | `src/` + `webapp/`（早期单机版） |
|---|---|---|
| 定位 | 多人协作、按部门隔离的商用版 | 个人/小团队的本地看板 |
| 数据模型 | 29 张表，48 条 REST 路由 | 单表任务 + 反馈 |
| 角色 | 管理员 / 主管 / 销售，部门级权限 | admin / member |
| 关键能力 | 今天页三件事、项目池认领、存线索（语音+AI 识别预览→确认落库）、客户档案与合并、回访计划、周报导出、审计与撤销 | 任务卡流转、日报、Obsidian 沉淀 |
| 测试 | `pytest tests/r1` → 216 passed | `pytest tests` |

线上形态（零服务器费用）：

```
浏览器 ──HTTPS──▶ Cloudflare Worker（自有域名，免费）
                        │ 反代并剥离 sec-fetch-* / content-disposition
                        ▼
              CloudBase 事件型云函数（Python3.9 + Flask）
                        │ 每个请求前按 ETag 同步
                        ▼
              对象存储 COS ── radar/radar.db（SQLite 单文件数据库）
                            └ radar/snapshots/（日/月/手工/覆盖现场快照）
```

- 数据库：**SQLite**（29 张表），真身在对象存储，热副本在函数实例 `/tmp`；每天自动留一份快照，保留 14 天，每月 1 号另留月度档，写入前检测并发覆盖并把现场另存到 `snapshots/conflict/`。
- 自检与回滚：`GET /_health` 看表数/条数/当日快照；`bash deploy/cloudbase/tools/restore.sh` 一键回滚到任一快照。
- 部署说明见 `deploy/cloudbase/README.md` 与 `deploy/cloudflare/README.md`。

## ✨ 功能特性

- **招标信息搜集**：关键词组合（`税务局 培训`、`教育厅 信息化` 等，空格=AND；可按任意地区/部门配置）每日爬取中国政府采购网，解析标题/日期/采购单位/链接
- **过滤去重**：组合关键词匹配 + SQLite 指纹去重（跨天不重复）
- **日报生成**：每日汇总新机会，可自动推送微信群（wcferry，需 Windows 真机联调）
- **Obsidian 沉淀**：日报/看板反馈自动写入「运营管理专区」（明细卡 + 汇总日报卡 + 跟进卡片）
- **在线看板**（webapp）：
  - 任务卡片：标题（ccgp 原文热链接）、预算、截止、资格要求、采购单位、中标方
  - 状态流转：待跟进 → 评估中 → 已报名 → 已投标 → 已中标/已放弃
  - 进展反馈：姓名 + 内容时间线，多人在线实时共享
  - 手动添加业务机会（投标/结果参考/市场情报）
- **登录权限**：未登录不可查看；admin 管理用户（增/停用/按事业部），member 不可见管理入口
- **周会报表**：事业部 × 状态矩阵、KPI、7 天内临期清单、打印友好；性质/周期/字段可配置
- **公网访问**：Cloudflare 免费隧道（HTTPS，无需账号/备案）

## 🏗️ 系统架构

```text
┌──────────────────────────────────────────────────────┐
│ 数据源（中国政府采购网 ccgp）                          │
│    └ 关键词组合：目标地区+税务/教育/医疗/交通/培训/信息化 │
└──────────────┬───────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────┐
│ 调度（APScheduler 每日 08:30）                         │
│   crawl → filter(组合AND) → dedupe(SQLite) → 日报      │
└──────────────┬───────────────────────────────────────┘
               ▼
┌──────────────────────────────────────────────────────┐
│ WebApp（Flask :8000，登录保护）                        │
│   看板(任务/状态/反馈) ｜ 报表(矩阵/临期/配置) ｜ 用户管理 │
└──────┬───────────────────────────────────────┬───────┘
       │                                        │
       ▼                                        ▼
  Obsidian 运营管理专区                  公网入口（Cloudflare Tunnel）
  （明细卡+汇总日报卡+跟进卡）             https://*.trycloudflare.com
```

**技术栈**：Python 3.11+ · Flask 3 · SQLite · APScheduler · requests · BeautifulSoup · Jinja2 · pytest
（前端零构建，移动端可用，适配微信内置浏览器）

## 🚀 快速开始

```bash
git clone <repo-url>
cd tenderradar-opportunity-tracker
cp config.example.yaml config.yaml     # 填写你的 Obsidian vault 路径等
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,webapp]"
python -m pytest -v                    # 41 个测试
python -m yundian --now                # 立即跑一次日报（控制台模式）
```

### 在线看板

```bash
cd webapp
../.venv/bin/python app.py             # 默认 admin/admin123（登录后修改）
```

- 本机：http://127.0.0.1:8000
- 局域网：http://<本机IP>:8000（同事同 WiFi 可访问）
- 公网：`bash deploy/tencent/tunnel.sh`（Cloudflare 免费隧道，域名随机会变）

### 每日自动运行

```bash
python -m yundian                      # 按 config.yaml schedule.time（默认 08:30）
```

## ⚙️ 配置（config.example.yaml → config.yaml）

| 项 | 说明 |
|---|---|
| `keywords` | 关键词组合（空格=AND），如 `税务局 培训`；可按任意地区/部门配置 |
| `delivery.type` | `console`（调试）/ `wecom_webhook`（企业微信，仅发）/ `wcferry`（个人微信，可收发） |
| `obsidian.vault_path` | Obsidian Vault 根路径（用于自动写入跟进卡片） |
| `obsidian.auto_write` | 每日日报自动写入 Obsidian |
| `schedule.time` | 每日执行时间（HH:MM） |
| `feedback.followup_patterns` | 群反馈「值得跟进」关键词（默认不含"不错"防闲聊误报） |

## 🧪 测试

```bash
python -m pytest -v          # 41 passed（爬虫/过滤/去重/报表/认证/反馈/Obsidian）
```

## 📁 目录结构

```text
├── src/yundian/          # 核心库：爬虫、过滤去重、日报、Obsidian 写入、调度
│   ├── crawlers/         #   ccgp / cebpub / yngp 采集器 + 注册表
│   ├── pipeline/         #   关键词过滤、SQLite 去重、日报生成
│   ├── deliver/          #   Notifier 接口（console/webhook/wcferry）
│   ├── feedback/         #   群反馈识别与跟进收集
│   ├── storage/          #   SQLite 存储 + Obsidian 卡片写入
│   └── scheduler.py      #   每日调度主流程
├── webapp/               # 在线看板（Flask + 静态页 + SQLite）
│   ├── app.py            #   认证/任务/反馈/报表 API + Obsidian 同步
│   ├── static/           #   看板/报表/登录/管理页
│   └── data/             #   tasks.db（运行时生成，不入库）+ 种子数据
├── deploy/tencent/       # 腾讯云部署脚本 + Cloudflare 隧道脚本
├── tests/                # 41 个测试（本地 fixture，不依赖网络）
├── docs/                 # 实施计划与部署文档
└── config.example.yaml   # 配置模板
```

## 🔒 安全说明

- 密码哈希存储（werkzeug），会话密钥可用 `YUNDIAN_SECRET_KEY` 环境变量覆盖
- **不入库**：`webapp/data/tasks.db`（含任务/账号/反馈）、`config.yaml`（本机路径）、`.env`
- 个人微信 hook（wcferry）非官方，有封号风险，联调请用小号

## 🛠️ 部署

- **本机/局域网**：`cd webapp && ../.venv/bin/python app.py`
- **公网（免费）**：`bash deploy/tencent/tunnel.sh` → 获得 trycloudflare 公网地址（重启会变）
- **腾讯云（长期稳定）**：见 `deploy/tencent/DEPLOY.md`（轻量服务器一键部署）

## 🗺️ 路线图

- 🔄 wcferry 微信真机联调（自动发群 + 群消息监听）
- 🔄 任务负责人字段、按事业部数据隔离
- ⬜ 周会摘要一键复制、截止前 3 天提醒、周期快照对比
- ⬜ cebpub/yngp 更多数据源、LLM 语义反馈识别

完整 PRD / 迭代路线图见 [docs/PRD.md](docs/PRD.md) 与 [docs/ROADMAP-NEXT.md](docs/ROADMAP-NEXT.md)。

## 🏷️ 版本

本项目采用**语义化版本 vX.Y.Z**（详见 [docs/VERSIONING.md](docs/VERSIONING.md)）：MAJOR=不兼容变更，MINOR=新功能，PATCH=修复。当前版本：**v0.1.0**。

## 📄 License

开源（Public repository）。许可证见仓库 LICENSE 文件。
