# TenderRadar · 标讯雷达 — 回归测试规范（REGRESSION.md）

> 版本基线：v0.5.0（111 passed）｜ 更新日期：2026-08-05
> 适用范围：核心库逻辑 / 爬虫解析 / 流程集成 / webapp API / 角色与权限 / 部门隔离

## 1. 回归测试目的与适用范围

回归测试用于保证**已有功能不因新功能迭代而退化**。本系统为 Flask webapp + pytest，测试套件覆盖以下能力层次：

| 层次 | 覆盖内容 | 对应模块 |
|---|---|---|
| 核心库逻辑 | 数据模型指纹、关键词过滤、去重、配置加载、爬虫基类 | yundian.models / pipeline.filter / storage.db / config / crawlers.base |
| 爬虫解析 | 三大数据源列表页解析（ccgp / cebpub / yngp） | crawlers.ccgp / cebpub / yngp |
| 流程集成 | 日报构建、每日调度全流程、Obsidian 落盘、反馈意图识别、反馈聚合 | pipeline.report / scheduler / storage.obsidian / feedback |
| 交付/通知 | 企业微信 webhook、wcferry 微信机器人 | deliver.wecom_webhook / wcferry_bot |
| webapp API | 任务增删改查、多条件筛选、详情、报表、导出、鉴权 | webapp（Flask） |
| 角色与权限 | 6 级角色、项目指派、用户管理、按人报表 | webapp v0.3.0 |
| 部门隔离 | member 仅见本部门、dept_head 及以上全量 | webapp v0.4.0 |
| 截止提醒/认领转派 | days_left 截止天数、claim 认领、transfer 转派 | webapp v0.5.0 |

**适用范围**：
- 每次新功能/修复合入并准备发版前，必须执行全量回归；
- 修改 `src/`、`webapp/` 下任意核心代码后，按影响范围执行定向回归；
- 数据库 schema、配置结构、通知协议等基础能力变更时，重点回归对应模块。

## 2. 固定回归用例清单（111 例 + 2 项门禁）

> 编号规则：`R-xx` 按模块连续累加；P0 = 核心路径（破坏即发版受阻），P1 = 边界/辅助路径。
> 测试函数均为 `tests/` 中真实存在的函数；全量命令 `pytest tests/ -q` 收集数 = 111（R-01..R-111）。
> R-112/R-113 为配置/CI 门禁项（非 pytest 用例，不参与收集数统计）。

### 模块 A｜核心库逻辑（17 例）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-01 | test_models.py::test_tender_item_fingerprint_stable | 同源同链接条目的指纹必须稳定一致 | P0 |
| R-02 | test_models.py::test_tender_item_different_url_different_fingerprint | 不同 URL 必须生成不同指纹（防误去重） | P0 |
| R-03 | test_models.py::test_make_fingerprint | make_fingerprint 输出 sha1（长度 40）且稳定 | P0 |
| R-04 | test_models.py::test_followup_defaults | FollowUp 默认 reason=""、messages=[] | P1 |
| R-05 | test_filter.py::test_any_mode_matches_any_keyword | 关键词 any 模式：命中任一即通过 | P0 |
| R-06 | test_filter.py::test_all_mode_requires_all_keywords | all 模式：需命中全部关键词 | P0 |
| R-07 | test_filter.py::test_empty_keywords_keeps_everything | 空关键词放行全部条目 | P1 |
| R-08 | test_filter.py::test_compound_keyword_spaces_mean_and | 复合关键词空格=AND（"税务局 培训"） | P0 |
| R-09 | test_filter.py::test_compound_keyword_any_group_wins | 多组复合词任一组合命中即通过 | P0 |
| R-10 | test_filter.py::test_compound_keyword_all_mode | 多组复合词 all 模式需全部组合命中 | P1 |
| R-11 | test_dedupe.py::test_filter_new_then_mark_seen | filter_new→mark_seen 后再次过滤全部去重 | P0 |
| R-12 | test_dedupe.py::test_duplicates_within_batch_removed | 同批次内重复 URL 只保留一条 | P0 |
| R-13 | test_config.py::test_load_config_fills_defaults | 未配置字段回填 DEFAULTS 默认值 | P1 |
| R-14 | test_config.py::test_load_config_missing_file_raises | 配置文件缺失抛出 ConfigError | P1 |
| R-15 | test_crawler_base.py::test_base_crawler_creates_session | BaseCrawler 初始化创建 requests 会话 | P1 |
| R-16 | test_crawler_base.py::test_base_crawler_sets_user_agent | 会话携带 Mozilla User-Agent | P1 |
| R-17 | test_crawler_base.py::test_abstract_fetch_cannot_instantiate | 未实现 fetch 的抽象类不可实例化 | P1 |

### 模块 B｜爬虫解析（6 例）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-18 | test_ccgp.py::test_parse_ccgp_listing_parses_items | 中国政府采购网列表解析：条数/标题/来源/日期（无链接被忽略） | P0 |
| R-19 | test_ccgp.py::test_parse_ccgp_listing_fingerprints_unique | ccgp 解析出的条目指纹互不重复 | P0 |
| R-20 | test_ccgp.py::test_crawler_search_url_contains_keyword | ccgp 搜索 URL 含 kw 关键词与 page_index | P1 |
| R-21 | test_cebpub.py::test_parse_cebpub_listing | 中国招标投标公共服务平台列表解析 | P0 |
| R-22 | test_cebpub.py::test_parse_cebpub_skips_items_without_link | 无链接条目跳过（返回空列表） | P0 |
| R-23 | test_yngp.py::test_parse_yngp_listing | 目标地区政府采购网列表解析（返回 list） | P1 |

### 模块 C｜流程集成（14 例）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-24 | test_report.py::test_build_text_contains_core_fields | 日报文本含日期/关键词/条数/标题/URL 核心字段 | P0 |
| R-25 | test_report.py::test_build_text_empty_report | 空日报输出 "0 条" | P1 |
| R-26 | test_scheduler.py::test_run_daily_full_flow | 每日调度全流程：采集→关键词过滤→通知发送 | P0 |
| R-27 | test_scheduler.py::test_run_daily_second_run_dedupes | 二次运行去重：不重复条目，可含 "0 条" | P0 |
| R-28 | test_scheduler.py::test_run_daily_writes_obsidian_when_enabled | 启用 obsidian 时写明细卡 + 汇总日报卡 | P0 |
| R-29 | test_obsidian.py::test_write_followup_creates_card | 跟进卡片写入（日期前缀/标题/反馈人/tags） | P1 |
| R-30 | test_obsidian.py::test_write_followup_twice_same_path | 同一项目二次写入幂等（路径一致） | P1 |
| R-31 | test_obsidian.py::test_sanitize_filename_strips_illegal_chars | 文件名非法字符清洗 | P1 |
| R-32 | test_intent.py::test_is_followup_hits_default_patterns | 默认跟进意图模式命中/非命中 | P0 |
| R-33 | test_intent.py::test_match_item_by_url | 按 URL 匹配日报内项目 | P0 |
| R-34 | test_intent.py::test_match_item_by_title_keyword | 按标题关键词匹配项目 | P0 |
| R-35 | test_collector.py::test_collector_groups_messages_by_project | 反馈按项目聚合（多消息并入一条） | P0 |
| R-36 | test_collector.py::test_collector_ignores_irrelevant_messages | 无关消息（闲聊）被忽略 | P1 |
| R-37 | test_collector.py::test_collector_unmatched_followup_kept | 未匹配日报项目的跟进保留（url=""） | P1 |

### 模块 D｜交付/通知（8 例）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-38 | test_wecom_webhook.py::test_send_text_posts_webhook | 企业微信 text 消息 payload 正确 | P0 |
| R-39 | test_wecom_webhook.py::test_send_markdown_posts_markdown_type | markdown 消息 msgtype 正确 | P0 |
| R-40 | test_wecom_webhook.py::test_send_text_raises_on_errcode | errcode != 0 时抛出 WeComError | P1 |
| R-41 | test_wecom_webhook.py::test_build_notifier_console | console 类型构建 ConsoleNotifier | P1 |
| R-42 | test_wcferry_bot.py::test_resolve_group_id_by_name | 按群名解析群 ID | P1 |
| R-43 | test_wcferry_bot.py::test_resolve_group_id_missing_raises | 群不存在抛 GroupNotFoundError | P1 |
| R-44 | test_wcferry_bot.py::test_notifier_delays_wcf_import | 未安装 wcferry 时 import 不报错（延迟导入） | P1 |
| R-45 | test_wcferry_bot.py::test_listener_ignores_non_text_messages | 非文本消息（图片等）被监听器忽略 | P1 |

### 模块 E｜webapp API（28 例）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-46 | test_webapp_api.py::test_create_task_rejects_short_title | 创建任务：标题过短返回 400 | P0 |
| R-47 | test_webapp_api.py::test_create_task_rejects_blank_title | 创建任务：空白标题返回 400 | P0 |
| R-48 | test_webapp_api.py::test_create_task_returns_ok_id_and_task | 创建任务：返回 ok/id/manual_ 前缀/完整任务/空 progress | P0 |
| R-49 | test_webapp_api.py::test_create_task_nature_maps_biddable | nature→biddable 映射（投标机会=1，其余=0） | P0 |
| R-50 | test_webapp_api.py::test_create_task_invalid_nature_defaults_to_biddable | 非法 nature 回退为投标机会 | P1 |
| R-51 | test_webapp_api.py::test_create_task_saves_remark_and_parses_budget | remark 保存 + budget_raw 解析 budget_val + manual=1 | P0 |
| R-52 | test_webapp_api.py::test_create_task_default_dept | 未指定部门默认信息化事业部 | P0 |
| R-53 | test_webapp_api.py::test_tasks_requires_login | 未登录访问任务列表返回 401 | P0 |
| R-54 | test_webapp_api.py::test_tasks_list_returns_progress | 任务列表返回 progress 时间线 | P0 |
| R-55 | test_webapp_api.py::test_tasks_filter_dept | 按事业部筛选 | P0 |
| R-56 | test_webapp_api.py::test_tasks_filter_biddable | 按可投标筛选 | P0 |
| R-57 | test_webapp_api.py::test_tasks_filter_nature | 按性质筛选 | P0 |
| R-58 | test_webapp_api.py::test_tasks_filter_status_multi | status 逗号分隔多值筛选 | P0 |
| R-59 | test_webapp_api.py::test_tasks_filter_combined | 组合筛选：部门+可投标+多状态 | P0 |
| R-60 | test_webapp_api.py::test_get_task_detail_returns_task_and_progress | 任务详情返回任务字段+progress 时间线 | P0 |
| R-61 | test_webapp_api.py::test_get_task_detail_not_found | 任务不存在返回 404 | P0 |
| R-62 | test_webapp_api.py::test_update_task_edits_fields_and_budget | 编辑任务字段 + budget_val 随 budget_raw 更新 | P0 |
| R-63 | test_webapp_api.py::test_update_task_nature_syncs_biddable | 编辑 nature 时同步更新 biddable | P0 |
| R-64 | test_webapp_api.py::test_update_task_invalid_budget_clears_value | 无法解析的预算清空 budget_val | P1 |
| R-65 | test_webapp_api.py::test_update_task_rejects_short_title | 编辑时标题过短返回 400 | P0 |
| R-66 | test_webapp_api.py::test_update_task_rejects_invalid_status | 非法 status 返回 400 | P0 |
| R-67 | test_webapp_api.py::test_update_task_no_fields | 空请求体返回 400 | P1 |
| R-68 | test_webapp_api.py::test_update_task_not_found | 编辑不存在的任务返回 404 | P0 |
| R-69 | test_webapp_api.py::test_report_summary_shape | 报表摘要返回 kpi（total/bid_count） | P1 |
| R-70 | test_webapp_api.py::test_report_export_returns_text | 报表导出返回 text/plain 且含任务标题 | P1 |
| R-71 | test_webapp_api.py::test_delete_task_removes_task_and_progress | 删除任务及其全部 progress | P0 |
| R-72 | test_webapp_api.py::test_delete_task_requires_login | 未登录删除返回 401 | P0 |
| R-73 | test_webapp_api.py::test_delete_task_not_found | 删除不存在的任务返回 404 | P0 |

### 模块 F｜角色与权限 / 项目指派（14 例，v0.3.0）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-74 | test_v030.py::test_assign_member_forbidden | member 调用指派返回 403 | P0 |
| R-75 | test_v030.py::test_assign_admin_allowed | admin 调用指派返回 200 | P0 |
| R-76 | test_v030.py::test_assign_gm_and_vgm_allowed | 总经理/副总经理可指派 | P0 |
| R-77 | test_v030.py::test_assign_sets_owner_and_leader | 指派后详情含 owner/leader 的 id+name（display_name） | P0 |
| R-78 | test_v030.py::test_assign_cancel_clears_owner_and_leader | 传 null 取消指派并清空字段 | P0 |
| R-79 | test_v030.py::test_assign_rejects_unknown_user | 不存在的 user_id 返回 400 | P0 |
| R-80 | test_v030.py::test_assign_task_not_found | 任务不存在返回 404 | P0 |
| R-81 | test_v030.py::test_users_options_active_users_with_role_label | /api/users/options 返回活跃用户+role_label，停用用户排除 | P0 |
| R-82 | test_v030.py::test_users_options_requires_login | 未登录访问 users/options 返回 401 | P0 |
| R-83 | test_v030.py::test_put_user_admin_updates_role_and_name | admin 修改用户角色与姓名 | P0 |
| R-84 | test_v030.py::test_put_user_member_forbidden | member 修改用户返回 403 | P0 |
| R-85 | test_v030.py::test_put_user_admin_not_demotable | 默认 admin 账号不可降级（400） | P0 |
| R-86 | test_v030.py::test_report_by_person_aggregates_by_owner | 按 owner_name 聚合 count/budget/by_status/deadline_7d、count 降序 | P0 |
| R-87 | test_v030.py::test_report_by_person_empty | 空数据返回空数组 | P1 |

### 模块 G｜部门数据隔离（9 例，v0.4.0）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-88 | test_v040.py::test_member_sees_only_own_dept | member 只看本事业部任务 | P0 |
| R-89 | test_v040.py::test_member_cannot_see_other_dept_even_with_param | member 带 dept 参数也无法看其他部门 | P0 |
| R-90 | test_v040.py::test_dept_head_sees_all | dept_head 可见全部项目 | P0 |
| R-91 | test_v040.py::test_gm_sees_all | general_manager 可见全部项目 | P0 |
| R-92 | test_v040.py::test_admin_sees_all | admin 可见全部项目 | P0 |
| R-93 | test_v040.py::test_member_report_scoped | member 报表接口数据范围受限 | P0 |
| R-94 | test_v040.py::test_member_summary_scoped | member 报表摘要范围受限 | P0 |
| R-95 | test_v040.py::test_member_by_person_scoped | member 按人报表范围受限 | P0 |
| R-96 | test_v040.py::test_member_without_dept_sees_nothing | member 无部门时看不到任何数据 | P0 |

### 模块 H｜截止提醒 / 认领与转派（15 例，v0.5.0）

| 编号 | 测试函数（文件::函数） | 覆盖点 | 优先级 |
|---|---|---|---|
| R-97 | test_v050.py::test_days_left_future_deadline | 未来截止（today+5）：详情与列表均返回正确剩余天数（容差 [n-1, n]） | P0 |
| R-98 | test_v050.py::test_days_left_example_20260810 | PRD 示例 2026年08月10日 日历日差验证 | P1 |
| R-99 | test_v050.py::test_days_left_no_deadline_is_none | 无截止 → days_left 为 None | P1 |
| R-100 | test_v050.py::test_days_left_past_deadline_is_none | 已过期 → days_left 为 None | P1 |
| R-101 | test_v050.py::test_claim_leader_allowed_and_writes_progress | leader 可认领：owner 更新 + 时间线写入“已认领” | P0 |
| R-102 | test_v050.py::test_claim_owner_allowed | 已指派 owner 认领幂等（不重复写记录） | P0 |
| R-103 | test_v050.py::test_claim_no_owner_any_login_allowed | 未指派 owner 时任意登录用户可认领 | P0 |
| R-104 | test_v050.py::test_claim_unassigned_user_forbidden | 非指派 member 认领返回 403 | P0 |
| R-105 | test_v050.py::test_claim_requires_login | 未登录调用 claim 返回 401 | P0 |
| R-106 | test_v050.py::test_transfer_admin_allowed_and_updates_owner | admin 转派：owner 更新 + 时间线写入“转派” | P0 |
| R-107 | test_v050.py::test_transfer_gm_allowed | 总经理可转派主负责人 | P0 |
| R-108 | test_v050.py::test_transfer_current_owner_allowed | 当前 owner 本人可转派他人 | P0 |
| R-109 | test_v050.py::test_transfer_member_forbidden | member（非 owner）转派返回 403 | P0 |
| R-110 | test_v050.py::test_transfer_cancel_owner | owner_id=null 取消主责 + 时间线写入“取消” | P0 |
| R-111 | test_v050.py::test_transfer_requires_login | 未登录调用 transfer 返回 401 | P0 |

### 模块 I｜配置提示 / CI 门禁（2 项，非 pytest，v0.5.0）

| 编号 | 配置/CI 项 | 覆盖点 | 优先级 |
|---|---|---|---|
| R-112 | config.example.yaml（cebpub）+ admin_routes.py（_CRAWLER_HINTS/_mask_config） | F15：cebpub 默认关闭（{enabled: false}）+ 注释提示；管理配置接口将 crawlers 统一转为 {enabled,pages,hint} 并返回 crawler_hints。无专属 pytest 用例，配置回填由 R-13（test_config.py::test_load_config_fills_defaults）间接覆盖 | P1 |
| R-113 | .github/workflows/ci.yml | F16：GitHub CI 三阶段——setup-python 3.11/3.12 matrix → pip install -e ".[dev,webapp]" → pytest tests/ -q + Regression gate（grep 存在 failed/skipped 即阻断发版）。CI 全绿即本项通过 | P0 |

## 3. 执行方式

### 全量回归（每次发版前必跑）

```bash
.venv/bin/python -m pytest tests/ -q
```

- 期望结果：`111 passed`，**0 failed，0 skipped**。
- 基线：v0.5.0 全量 111 例通过，用时约 11.3s。

### 定向回归（按影响模块）

```bash
# 单文件定向
.venv/bin/python -m pytest tests/test_webapp_api.py -q
.venv/bin/python -m pytest tests/test_v040.py -q

# 多文件定向
.venv/bin/python -m pytest tests/test_filter.py tests/test_dedupe.py -q

# 按关键词选择用例
.venv/bin/python -m pytest tests/ -q -k "filter or dedupe"
```

## 4. 新功能上线回归流程（强制）

每次新功能/版本发布前，**按以下顺序执行，缺一不可**：

1. **跑全量回归确认无回归**：`python -m pytest tests/ -q`，必须在已有全部用例通过的前提下继续；
2. **新增覆盖新功能的测试用例**：新功能代码合入时必须配套测试，统一写入对应版本的 `tests/test_vXXX.py`（如 v0.4.0 → `test_v040.py`）；
3. **新增用例进入回归清单**：把新用例按模块追加到本文档「固定回归用例清单」，编号从 R-97 起继续累加，并同步更新用例总数（第 2 节标题与第 1 节范围）；v0.5.0 实例：R-97..R-111（pytest 15 例）+ R-112..R-113（配置/CI 门禁项）；
4. **全绿后方可发布**：全量回归 0 失败 0 跳过后，才允许执行 `docs/VERSIONING.md` 中的打 tag / Release 流程。

> 新用例加入清单后即成为固定回归资产，后续任何版本不得删减；如需调整优先级或覆盖点，先改文档再改代码。

## 5. 准入标准（Release Gate）

- 全量回归 `python -m pytest tests/ -q` **0 failed，0 skipped** 才允许打 tag / Release；
- 存在任何 failed：修复后重新全量回归，直至全绿；
- 存在 skipped：禁止直接发版，必须先定位 skip 原因（通常是 `_route_exists` 未注册的路由或未实现能力），补齐实现并转为通过。

## 6. 版本基线表

| 版本 | 回归用例数 | 说明 |
|---|---|---|
| v0.1.0 | 45 | MVP：核心库/爬虫/流程集成/通知/基础 webapp API |
| v0.1.1 | 73 | 看板 API 增强（创建/筛选/详情/编辑/报表/删除，问题 #4/#8 等） |
| v0.2.0 | 73 | 删除任务按钮（用例并入 webapp API，总数不变） |
| v0.3.0 | 87 | 6 级角色 / 项目指派 / 用户管理 / 按人报表（+14） |
| v0.4.0 | 96 | 部门数据隔离（+9） |
| v0.5.0 | 111 | 截止提醒 days_left / 认领 claim / 转派 transfer / cebpub 关闭+hints / GitHub CI（+15）——当前基线 |

> 版本间用例数累加验证：45 → 73（+28 webapp API）→ 73 → 87（+14 角色权限）→ 96（+9 部门隔离）→ 111（+15 v0.5.0）。
