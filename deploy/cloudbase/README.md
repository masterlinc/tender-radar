# 云部署（腾讯 CloudBase 云函数 + 对象存储）

线上形态：**Cloudflare Worker 反代 → CloudBase 事件型云函数（Flask 应用）→ SQLite 数据库文件存 COS**。

## 目录

```
deploy/cloudbase/
  cloudbaserc.example.json      # 部署配置模板（复制成 cloudbaserc.json 后填自己的值，别提交）
  functions/radar/
    index.py                    # 云函数入口：事件 → WSGI 适配、请求前同步、写后推送
    store.py                    # SQLite ←→ COS 的持久化层（含每日快照备份、覆盖现场保护）
    requirements.txt            # 依赖清单
    r1/                         # 应用代码（与主仓 r1/ 同源）
```

## 数据库在哪

- **引擎**：SQLite（单文件关系库，29 张表），schema 见 `r1/schema.sql`。
- **真身**：对象存储 `RADAR_COS_KEY`（默认 `radar/radar.db`），每次写入后整文件原子上传。
- **热副本**：云函数实例内的 `/tmp/radar`，冷启动时从 COS 拉取；每个请求进来先按 ETag 判断云端是否被别的实例改过，改了就重新拉。
- **备份**：`radar/snapshots/daily/YYYYMMDD.db` 每天一份（保留 14 天）、`monthly/YYYYMM.db` 每月 1 号一份（保留 12 个月）、`manual/` 手动打点、`conflict/` 并发写覆盖前的现场。相关逻辑在 `store.py`。

自检：

```bash
curl -s https://<你的域名>/_health | python3 -m json.tool
```

返回里能看到 `tables`、各表条数、`todaySnapshot` 等。

## 首次部署

```bash
cp deploy/cloudbase/cloudbaserc.example.json deploy/cloudbase/cloudbaserc.json
# 填入 envId / RADAR_SECRET / RADAR_COS_BUCKET
cd deploy/cloudbase
tcb fn deploy radar -e <envId> --force
```

- 依赖预置在 `vendor/`（Flask / Werkzeug / pysqlite3），因此 `installDependency: false`；仓库不含 `vendor/`，需要时在本机 `pip install -t vendor` 后再部署。
- 种子库 `functions/radar/data/radar.db` 不入库（含业务数据）。空环境首次启动会自动建库并推一份到 COS。

## 常见坑（踩过并修掉）

1. **腾讯云默认测试域名会给浏览器导航插中间页** —— 用 Worker 反代并剥掉 `sec-fetch-*`、`upgrade-insecure-requests`。
2. **CloudBase 网关给 JSON 加 `content-disposition: attachment`** —— 反代统一删掉该头及不可信的 `content-length`/`content-encoding`。
3. **多实例导致"登录后立刻变未登录"** —— 所有请求（不只写请求）前都 `pull_if_changed()`。
4. **整库上传是"最后写入覆盖"** —— 超过十几人高频并发建议换 MySQL/PostgreSQL；当前实现会在覆盖前把现场另存到 `snapshots/conflict/`，可人工回捞。
