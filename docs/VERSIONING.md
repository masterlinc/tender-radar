# 版本管理规范（Semantic Versioning）

本项目从 **v0.1.0** 起，GitHub 发布统一使用 **vX.Y.Z 语义化版本**（[SemVer 2.0.0](https://semver.org/lang/zh-CN/)）。

## 版本号规则

```
vMAJOR.MINOR.PATCH
```

| 段位 | 何时递增 | 本项目示例 |
|---|---|---|
| **MAJOR** | 不兼容变更：数据库 schema 不兼容、部署方式根本变化、API 破坏性调整、架构重构 | `v1.0.0` 首个稳定版；schema 大改后升 major |
| **MINOR** | 向后兼容的新功能：新增模块/页面/能力 | 新增「负责人字段」「周会摘要」等 → `v0.2.0` |
| **PATCH** | 向后兼容的 bug 修复、文档、样式、小调整 | 修复反爬、修正报表 bug → `v0.1.1` |

> 语义：只要同一 MAJOR 内，升级 MINOR/PATCH 不应破坏现有功能与数据。

## 基线

- 当前基线：**v0.1.0**（2026-08-05，MVP 全功能 + 公网 + GitHub 仓库上线）
- 与 `pyproject.toml` 的 `version = "0.1.0"` 保持一致（去掉 v 前缀）

## 发布流程（每次发布）

1. 更新 `pyproject.toml` 的 `version`（如 `0.1.0` → `0.1.1`）
2. 按变更类型决定 MAJOR / MINOR / PATCH
3. 提交变更并推送（commit message 注明版本，如 `chore: release v0.1.1`）
4. 打 tag 并推送：
   ```bash
   git tag v0.1.1
   git push origin v0.1.1
   ```
5. 在 GitHub 创建 **Release**（`gh release create v0.1.1 --generate-notes`），说明本次新增/修复
6. 同步更新 Obsidian 产品专区「03-改进进路-迭代路线图」里程碑

## 变更分类速查

| 变更 | 版本 |
|---|---|
| 修复爬虫解析、报表 bug、登录问题 | PATCH |
| 新增功能（负责人、提醒、新页面） | MINOR |
| 数据库表结构不兼容、部署方式重构 | MAJOR |
| 文档、样式、注释 | PATCH（通常不单独发版，随功能一起） |

## 历史版本

| 版本 | 日期 | 说明 |
|---|---|---|
| v0.1.0 | 2026-08-05 | MVP：爬虫/日报/Obsidian/看板/登录/报表/手动添加/品牌/公网隧道；GitHub 仓库上线 |
