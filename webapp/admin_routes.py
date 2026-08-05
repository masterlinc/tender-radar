"""TenderRadar（标讯雷达）业务机会跟踪系统 —— 管理后台 API + 周会报表摘要/导出（v0.1.1 新增）。

由 webapp/app.py 在模块末尾以最小方式注册：

    from admin_routes import admin_bp, setup_admin
    setup_admin(sys.modules[__name__])
    app.register_blueprint(admin_bp)

说明：
- 为避免循环导入，以及“python app.py 直接运行 / 模块加载 / 测试 spec 加载”
  三种方式下 app.py 的模块名不同（__main__ / app / yundian_webapp_app），
  本文件不直接 `from app import ...`；而是通过 setup_admin() 由 app.py 注入
  自身模块引用，路由内通过 _app_mod() 访问 app 模块的 get_db / STATUS_LABELS
  / current_user 等（等价于“通过 current_app 访问”的方案）。
- GET  /api/admin/config      读取 config.yaml（脱敏）——仅 admin
- POST /api/admin/config      保存 schedule.time / crawlers.*.enabled / keywords
- GET  /api/report/summary    报表摘要（KPI + 事业部矩阵 + 临期项目，markdown）
- GET  /api/report/export     导出完整周会报表 .md 文件（text/plain 下载）
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from flask import Blueprint, Response, jsonify, request

admin_bp = Blueprint("admin", __name__)

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
_CRAWLER_KEYS = ("ccgp", "cebpub", "yngp")
_CRAWLER_HINTS = {
    "ccgp": "中国政府采购网，需可访问外网",
    "cebpub": "被阿里云 WAF 拦截（无效请求），需住宅 IP/浏览器环境联调校准后可开启",
    "yngp": "省级政府采购网，部分时段不稳定",
}
_DEFAULT_STATUSES = ["pending", "evaluating", "registered", "bid", "won", "abandoned"]
_DEPTS = ["信息化事业部", "培训事业部", "教育研究院", "国际交流", "品牌文化", "招生就业与产教融合"]

_APP_MOD = None


def setup_admin(app_module) -> None:
    """app.py 在模块末尾调用，注入当前 app 模块引用（兼容任意加载方式）。"""
    global _APP_MOD
    _APP_MOD = app_module


def _app_mod():
    """返回承载 Flask 应用与业务函数的 app 模块（setup_admin 未调用时兜底）。"""
    if _APP_MOD is not None:
        return _APP_MOD
    if "__main__" in sys.modules and getattr(sys.modules["__main__"], "__file__", "").replace("\\", "/").endswith("app.py"):
        return sys.modules["__main__"]
    try:
        import app  # noqa: PLC0415
        return app
    except Exception:
        return None


# ---------- 登录 / 管理员守卫（与 app.py 的 require_login / require_admin 等价） ----------

def _guard_login():
    mod = _app_mod()
    if mod is None or mod.current_user() is None:
        return jsonify({"error": "未登录或登录已过期"}), 401
    return None


def _member_dept(mod) -> str | None:
    """员工只看本部门；其它角色返回 None（看全部）。"""
    user = mod.current_user() if mod else None
    if user and user.get("role") == "member":
        return (user.get("dept") or "").strip() or None
    return None


def _guard_admin():
    mod = _app_mod()
    user = mod.current_user() if mod else None
    if user is None:
        return jsonify({"error": "未登录"}), 401
    if user["role"] != "admin":
        return jsonify({"error": "无权限"}), 403
    return None


# ---------- 配置读写（脱敏 + 注释友好的定点写回） ----------

def _read_config() -> dict:
    from yundian.config import load_config

    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_PATH}")
    return load_config(CONFIG_PATH)


def _mask_config(cfg: dict) -> dict:
    """返回脱敏配置：隐藏 webhook 与本地 vault 路径等敏感信息。

    v0.5.0：crawlers 各项统一转为 {enabled, pages, hint} 对象，hint 为
    数据源说明/开启提示（如 cebpub 被 WAF 拦截），供管理页展示。
    """
    wecom_url = (cfg.get("wecom") or {}).get("webhook_url") or ""
    obs = cfg.get("obsidian") or {}
    crawlers = {}
    for key, raw in (cfg.get("crawlers") or {}).items():
        if isinstance(raw, dict):
            item = dict(raw)
        elif isinstance(raw, bool):
            item = {"enabled": raw}
        else:
            item = {"enabled": bool(raw)}
        item["hint"] = _CRAWLER_HINTS.get(key, "")
        crawlers[key] = item
    for key in _CRAWLER_KEYS:
        crawlers.setdefault(key, {"enabled": False, "hint": _CRAWLER_HINTS.get(key, "")})
    return {
        "schedule": {"time": (cfg.get("schedule") or {}).get("time", "08:30")},
        "crawlers": crawlers,
        "keywords": cfg.get("keywords") or [],
        "keyword_mode": cfg.get("keyword_mode", "any"),
        "delivery": {
            "type": (cfg.get("delivery") or {}).get("type", ""),
            "group": (cfg.get("delivery") or {}).get("group", ""),
        },
        "wecom": {"webhook_url": "***已配置***" if wecom_url else ""},
        "obsidian": {
            "vault_path": "***已配置***" if obs.get("vault_path") else "",
            "section": obs.get("section", ""),
            "auto_write": bool(obs.get("auto_write", True)),
        },
        "feedback": {"llm_enhance": bool((cfg.get("feedback") or {}).get("llm_enhance"))},
    }


def _update_yaml_text(text: str, schedule_time=None, crawlers=None,
                      keywords=None, keyword_mode=None) -> str:
    """对 config.yaml 文本做定点改写，尽量保留其它字段与注释。

    兼容当前文件使用的两种格式：
    - 内联：ccgp: {enabled: true, pages: 2}
    - 多行：crawlers:\\n  ccgp:\\n    enabled: true
    """
    lines = text.split("\n")
    out = []
    section = None          # 当前顶层节
    crawler_sub = None      # crawlers 下的当前子节
    keywords_pending = keywords is not None
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        is_top = bool(m) and not line.startswith((" ", "\t", "#"))
        if is_top:
            section = m.group(1)
            rest = m.group(2).strip()
            crawler_sub = None

            # 顶层内联 schedule: {time: "08:30"}
            if section == "schedule" and schedule_time is not None and rest.startswith("{"):
                new_rest = re.sub(r'time\s*:\s*("[^"]*"|\S+)', f'time: "{schedule_time}"', rest, count=1)
                out.append(f"schedule: {new_rest}")
                i += 1
                continue

            # keywords 列表整体替换（保留上方注释）
            if section == "keywords" and keywords_pending:
                j = i + 1
                while j < n:
                    s = lines[j].strip()
                    if s.startswith("-"):
                        j += 1
                        continue
                    if s == "":
                        k = j
                        while k < n and lines[k].strip() == "":
                            k += 1
                        if k < n and lines[k].strip().startswith("-"):
                            j = k
                            continue
                    break
                out.append("keywords:")
                for kw in keywords:
                    out.append(f'  - "{kw}"')
                keywords_pending = False
                i = j
                continue

            # keyword_mode（保留行尾注释）
            if section == "keyword_mode" and keyword_mode is not None:
                out.append(re.sub(r"keyword_mode\s*:\s*\S+", f"keyword_mode: {keyword_mode}", line, count=1))
                i += 1
                continue

            # 顶层内联 crawler（防御：正常位于 crawlers: 之下）
            if section in _CRAWLER_KEYS and crawlers is not None and section in crawlers and rest.startswith("{"):
                new_rest = re.sub(r"enabled\s*:\s*(true|false)",
                                  f"enabled: {str(crawlers[section]).lower()}", rest, count=1)
                out.append(f"{section}: {new_rest}")
                i += 1
                continue

            out.append(line)
            i += 1
            continue

        indent = len(line) - len(line.lstrip())

        # crawlers 子节：内联形式  ccgp: {enabled: true, pages: 2}
        if section == "crawlers" and indent == 2:
            cm = re.match(r"^  ([A-Za-z_][\w-]*):\s*(.*)$", line)
            if cm:
                name, rest = cm.group(1), cm.group(2).strip()
                crawler_sub = name if name in _CRAWLER_KEYS else None
                if (crawler_sub is not None and crawlers is not None
                        and crawler_sub in crawlers and rest.startswith("{")):
                    new_rest = re.sub(r"enabled\s*:\s*(true|false)",
                                      f"enabled: {str(crawlers[crawler_sub]).lower()}", rest, count=1)
                    out.append(f"  {name}: {new_rest}")
                    i += 1
                    continue
                out.append(line)
                i += 1
                continue

        # crawlers 子节：多行形式  enabled: true（保留行尾注释）
        if section == "crawlers" and indent >= 4 and crawler_sub is not None \
                and crawlers is not None and crawler_sub in crawlers:
            em = re.match(r"^(\s*)enabled\s*:\s*(true|false)", line)
            if em:
                new_line = re.sub(r"(enabled\s*:\s*)(true|false)",
                                  lambda mm: mm.group(1) + str(crawlers[crawler_sub]).lower(),
                                  line, count=1)
                out.append(new_line)
                i += 1
                continue

        # schedule 子节：time: "08:30"（保留行尾注释）
        if section == "schedule" and schedule_time is not None:
            sm = re.match(r"^(\s*)time\s*:", line)
            if sm:
                out.append(re.sub(r'time\s*:\s*("[^"]*"|\S+)',
                                  f'time: "{schedule_time}"', line, count=1))
                i += 1
                continue

        # 其它行原样保留
        out.append(line)
        i += 1
    return "\n".join(out)


def _write_config(schedule_time=None, crawlers=None, keywords=None, keyword_mode=None) -> None:
    """写回 config.yaml：先临时文件 + 校验，再原子替换。"""
    if not CONFIG_PATH.exists():
        raise FileNotFoundError("配置文件不存在")
    text = CONFIG_PATH.read_text(encoding="utf-8")
    new_text = _update_yaml_text(text, schedule_time=schedule_time,
                                 crawlers=crawlers, keywords=keywords, keyword_mode=keyword_mode)
    parsed = yaml.safe_load(new_text) or {}
    if schedule_time is not None and (parsed.get("schedule") or {}).get("time") != schedule_time:
        raise RuntimeError("写回校验失败：schedule.time 未生效")
    if crawlers:
        for k, v in crawlers.items():
            if (parsed.get("crawlers") or {}).get(k, {}).get("enabled") != v:
                raise RuntimeError(f"写回校验失败：crawlers.{k}.enabled 未生效")
    if keywords is not None and parsed.get("keywords") != keywords:
        raise RuntimeError("写回校验失败：keywords 未生效")
    if keyword_mode is not None and parsed.get("keyword_mode") != keyword_mode:
        raise RuntimeError("写回校验失败：keyword_mode 未生效")
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(new_text, encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


# ---------- 报表数据（与 app.py /api/report 同一统计口径） ----------

def _build_report_data(nature="bid", period="all", start="", end="", dept=None):
    """统计逻辑与 app.py 的 /api/report 保持一致，另附 bid_list 供导出。"""
    mod = _app_mod()
    now = datetime.now()
    conds, args = [], []
    if nature == "bid":
        conds.append("biddable = 1")
    elif nature == "ref":
        conds.append("biddable = 0")
    if period == "week":
        conds.append("pub_date >= ?"); args.append((now - timedelta(days=7)).strftime("%Y-%m-%d"))
    elif period == "month":
        conds.append("pub_date >= ?"); args.append(now.strftime("%Y-%m-01"))
    elif period == "custom" and start:
        conds.append("pub_date >= ?"); args.append(start)
    if end:
        conds.append("pub_date <= ?"); args.append(end)
    if dept:  # 部门数据隔离：员工只看本部门
        conds.append("dept = ?"); args.append(dept)
    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    conn = mod.get_db()
    rows = conn.execute(f"SELECT * FROM tasks{where}", args).fetchall()
    conn.close()
    tasks = [dict(r) for r in rows]
    for t in tasks:
        t["biddable"] = bool(t["biddable"])
    bid_tasks = [t for t in tasks if t["biddable"]]
    ref_tasks = [t for t in tasks if not t["biddable"]]

    soon_limit = now + timedelta(days=7)
    week_ago = now - timedelta(days=7)

    def parse_deadline(s: str):
        if not s:
            return None
        m = re.search(r"(\d{4})[年\-./](\d{1,2})[月\-./](\d{1,2})日?", s)
        if not m:
            return None
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    kpi = {
        "total": len(tasks), "bid_count": len(bid_tasks), "ref_count": len(ref_tasks),
        "budget_total": round(sum(t["budget_val"] or 0 for t in bid_tasks), 2),
        "ref_amount": round(sum(t["budget_val"] or 0 for t in ref_tasks), 2),
        "pending": sum(1 for t in bid_tasks if t["status"] == "pending"),
        "evaluating": sum(1 for t in bid_tasks if t["status"] == "evaluating"),
        "registered": sum(1 for t in bid_tasks if t["status"] == "registered"),
        "bid": sum(1 for t in bid_tasks if t["status"] == "bid"),
        "won": sum(1 for t in bid_tasks if t["status"] == "won"),
        "abandoned": sum(1 for t in bid_tasks if t["status"] == "abandoned"),
        "new_week": sum(1 for t in tasks if (t["pub_date"] or "") >= week_ago.strftime("%Y-%m-%d")),
        "deadline_7d": 0, "manual_count": sum(1 for t in tasks if t["manual"]),
    }

    statuses = list(getattr(mod, "STATUSES", _DEFAULT_STATUSES))
    matrix = []
    for d in _DEPTS:
        dtasks = [t for t in bid_tasks if t["dept"] == d]
        row = {"dept": d, "count": len(dtasks),
               "budget": round(sum(t["budget_val"] or 0 for t in dtasks), 2)}
        for s in statuses:
            row[s] = sum(1 for t in dtasks if t["status"] == s)
        row["deadline_7d"] = sum(1 for t in dtasks
                                 if (pd := parse_deadline(t["deadline"])) and now <= pd <= soon_limit)
        matrix.append(row)
    kpi["deadline_7d"] = sum(r["deadline_7d"] for r in matrix)

    deadline_soon = []
    for t in bid_tasks:
        dt = parse_deadline(t["deadline"])
        if dt and now <= dt <= soon_limit and t["status"] not in ("won", "abandoned"):
            deadline_soon.append({"id": t["id"], "title": t["title"], "dept": t["dept"], "url": t["url"],
                                 "deadline": t["deadline"], "budget_val": t["budget_val"],
                                 "status": t["status"], "days_left": (dt - now).days})
    deadline_soon.sort(key=lambda x: x["days_left"])

    status_dist = {s: sum(1 for t in bid_tasks if t["status"] == s) for s in statuses}

    ref_list = [{"id": t["id"], "title": t["title"], "dept": t["dept"], "url": t["url"],
                 "budget_val": t["budget_val"], "supplier": t["supplier"], "nature": t["nature"],
                 "remark": t["remark"]} for t in ref_tasks]
    ref_list.sort(key=lambda x: (x["budget_val"] or 0), reverse=True)

    bid_list = [{"id": t["id"], "title": t["title"], "dept": t["dept"], "url": t["url"],
                 "status": t["status"], "deadline": t["deadline"], "budget_val": t["budget_val"],
                 "remark": t["remark"]} for t in bid_tasks]
    bid_list.sort(key=lambda x: (x["deadline"] or ""))

    status_labels = getattr(mod, "STATUS_LABELS", {})
    return {"kpi": kpi, "matrix": matrix, "deadline_soon": deadline_soon,
            "status_labels": status_labels, "status_dist": status_dist,
            "ref_list": ref_list, "bid_list": bid_list,
            "generated": now.strftime("%Y-%m-%d %H:%M"),
            "filter": {"nature": nature, "period": period, "start": start, "end": end}}


# ---------- v0.3.0：按人统计（主负责人 / 分管领导） ----------

def _most_common_dept(values) -> str:
    """返回列表中出现次数最多的非空 dept；全部为空返回空串。"""
    freq: dict[str, int] = {}
    for v in values:
        if v:
            freq[v] = freq.get(v, 0) + 1
    if not freq:
        return ""
    return max(freq, key=lambda k: freq[k])


def _build_person_stats(conn, id_field: str, name_field: str, users_dept: dict, dept: str | None = None) -> list:
    """按 tasks 的 id_field/name_field 分组统计可投标任务（biddable=1）。

    users_dept: {str(user_id): dept}（users 表），dept 优先取该值，其次取组内最常见 dept。
    返回 [{user_id, name, dept, count, budget, by_status, deadline_7d}]，按 count 降序。
    """
    mod = _app_mod()
    statuses = list(getattr(mod, "STATUSES", _DEFAULT_STATUSES))
    now = datetime.now()
    soon_limit = now + timedelta(days=7)

    def parse_deadline(s: str):
        """与 _build_report_data 内 parse_deadline 逻辑保持一致。"""
        if not s:
            return None
        m = re.search(r"(\d{4})[年\-./](\d{1,2})[月\-./](\d{1,2})日?", s)
        if not m:
            return None
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None

    grouped: dict[str, dict] = {}
    sql = "SELECT * FROM tasks WHERE biddable = 1"
    if dept:
        sql += " AND dept = ?"
    for r in conn.execute(sql, (dept,) if dept else ()).fetchall():
        t = dict(r)
        uid = t.get(id_field)
        uname = (t.get(name_field) or "").strip()
        if not uid or not uname:
            continue  # 未指派（id/name 为空）的项目不计入对应分组
        key = str(uid)
        g = grouped.setdefault(key, {
            "user_id": uid, "name": uname,
            "count": 0, "budget": 0.0,
            "by_status": {s: 0 for s in statuses}, "deadline_7d": 0,
            "_depts": [],
        })
        g["count"] += 1
        g["budget"] += t["budget_val"] or 0
        if t["status"] in g["by_status"]:
            g["by_status"][t["status"]] += 1
        g["_depts"].append(t["dept"] or "")
        dt = parse_deadline(t.get("deadline"))
        if dt and now <= dt <= soon_limit:
            g["deadline_7d"] += 1

    people = []
    for key, g in grouped.items():
        people.append({
            "user_id": g["user_id"],
            "name": g["name"],
            "dept": users_dept.get(key) or _most_common_dept(g["_depts"]) or "",
            "count": g["count"],
            "budget": round(g["budget"], 2),
            "by_status": g["by_status"],
            "deadline_7d": g["deadline_7d"],
        })
    people.sort(key=lambda x: (-x["count"], x["name"]))
    return people


# ---------- Markdown 摘要 / 完整报表 ----------

def _md(s) -> str:
    """Markdown 表格单元格转义。"""
    return str(s or "").replace("|", "\\|").replace("\n", " ")


def _fmt(v) -> str:
    return "—" if v is None else f"{round(float(v), 2):,.2f} 万"


def _status_label(s) -> str:
    mod = _app_mod()
    return (getattr(mod, "STATUS_LABELS", {}) or {}).get(s, s)


def _filter_label(f: dict) -> str:
    nature = {"bid": "投标进度", "ref": "市场情报 / 结果参考", "all": "全部"}.get(f.get("nature"), f.get("nature") or "全部")
    period = {"all": "全部时间", "week": "本周（近 7 天）", "month": "本月", "custom": "自定义"}.get(f.get("period"), f.get("period") or "全部时间")
    if f.get("period") == "custom" and (f.get("start") or f.get("end")):
        period += f"（{f.get('start') or '不限'} ~ {f.get('end') or '不限'}）"
    return f"{nature} ｜ {period}"


def _build_summary_md(data: dict) -> str:
    """摘要：KPI + 事业部矩阵 + 临期项目。"""
    k = data["kpi"]
    L = [
        "# TenderRadar 业务机会周会报表 · 摘要",
        "",
        f"- 生成时间：{data['generated']}",
        f"- 统计范围：{_filter_label(data['filter'])}",
        "",
        "## 一、总体概览（KPI）",
        f"- 机会总数：{k['total']}（可投标 {k['bid_count']} ｜ 结果参考 {k['ref_count']}）",
        f"- 预算合计：{_fmt(k['budget_total'])}（可投标）｜ 情报金额 {_fmt(k['ref_amount'])}",
        f"- 状态分布：待跟进 {k['pending']} ｜ 评估中 {k['evaluating']} ｜ 已报名 {k['registered']} ｜ 已投标 {k['bid']} ｜ 已中标 {k['won']} ｜ 已放弃 {k['abandoned']}",
        f"- 7 天内截止：{k['deadline_7d']} 个 ｜ 本周新增 {k['new_week']} ｜ 手动添加 {k['manual_count']}",
        "",
        "## 二、事业部 × 状态矩阵（可投标任务）",
        "| 事业部 | 待跟进 | 评估中 | 已报名 | 已投标 | 已中标 | 已放弃 | 合计 | 预算(万) | 7天内截止 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in data["matrix"]:
        L.append(f"| {r['dept']} | {r['pending']} | {r['evaluating']} | {r['registered']} | {r['bid']} | {r['won']} | {r['abandoned']} | {r['count']} | {_fmt(r['budget'])} | {r['deadline_7d']} |")
    L.append("")
    L.append("## 三、临期项目（7 天内截止）")
    if data["deadline_soon"]:
        for it in data["deadline_soon"]:
            L.append(f"- ⏰ {it['days_left']} 天｜[{_md(it['title'])}]({it['url'] or ''})｜{it['dept']}｜{_status_label(it['status'])}｜{_fmt(it['budget_val'])}｜截止 {it['deadline']}")
    else:
        L.append("- 暂无 7 天内截止的项目")
    return "\n".join(L)


def _build_full_md(data: dict) -> str:
    """完整报表：摘要 + 状态分布 + 全部可投标清单 + 市场情报清单。"""
    L = [_build_summary_md(data), ""]
    L.append("## 四、整体状态分布")
    if data["status_dist"]:
        for s, n in data["status_dist"].items():
            L.append(f"- {_status_label(s)}：{n}")
    else:
        L.append("- 当前筛选范围内无数据")
    L.append("")
    L.append("## 五、全部可投标任务清单")
    if data["bid_list"]:
        L.append("| 项目 | 事业部 | 状态 | 截止 | 预算(万) | 备注 |")
        L.append("| --- | --- | --- | --- | --- | --- |")
        for t in data["bid_list"]:
            L.append(f"| [{_md(t['title'])}]({t['url'] or ''}) | {t['dept']} | {_status_label(t['status'])} | {t['deadline'] or '—'} | {_fmt(t['budget_val'])} | {_md(t['remark'])} |")
    else:
        L.append("- 当前筛选范围内无可投标任务")
    L.append("")
    L.append("## 六、市场情报 / 结果参考清单")
    if data["ref_list"]:
        L.append("| 项目 | 事业部 | 性质 | 金额(万) | 中标方/供应商 |")
        L.append("| --- | --- | --- | --- | --- |")
        for r in data["ref_list"]:
            L.append(f"| [{_md(r['title'])}]({r['url'] or ''}) | {r['dept']} | {r['nature']} | {_fmt(r['budget_val'])} | {_md(r.get('supplier') or '—')} |")
    else:
        L.append("- 当前筛选范围内无市场情报记录")
    L.append("")
    L.append("---")
    L.append("由 TenderRadar（标讯雷达）业务机会跟踪系统生成（v0.1.1）")
    return "\n".join(L)


# ---------- 路由 ----------

def _query_filters() -> dict:
    return {
        "nature": request.args.get("nature", "bid"),
        "period": request.args.get("period", "all"),
        "start": request.args.get("start", ""),
        "end": request.args.get("end", ""),
    }


@admin_bp.route("/api/admin/config", methods=["GET"])
def api_admin_get_config():
    err = _guard_admin()
    if err:
        return err
    try:
        cfg = _read_config()
    except Exception as e:
        return jsonify({"error": f"读取配置失败：{e}"}), 500
    return jsonify({
        "ok": True,
        "config": _mask_config(cfg),
        "crawler_hints": dict(_CRAWLER_HINTS),
    })


@admin_bp.route("/api/admin/config", methods=["POST"])
def api_admin_post_config():
    err = _guard_admin()
    if err:
        return err
    data = request.get_json(force=True, silent=True) or {}

    schedule_time = data.get("schedule_time")
    if schedule_time is not None:
        sm = re.fullmatch(r"(\d{1,2}):(\d{2})", str(schedule_time).strip())
        if not sm or not (0 <= int(sm.group(1)) <= 23 and 0 <= int(sm.group(2)) <= 59):
            return jsonify({"error": "调度时间格式应为 HH:MM（如 08:30）"}), 400
        schedule_time = str(schedule_time).strip()

    crawlers = None
    crawlers_raw = data.get("crawlers")
    if crawlers_raw is not None:
        if not isinstance(crawlers_raw, dict):
            return jsonify({"error": "crawlers 应为对象（数据源开关）"}), 400
        crawlers = {}
        for k, v in crawlers_raw.items():
            if k not in _CRAWLER_KEYS:
                return jsonify({"error": f"未知数据源: {k}"}), 400
            if not isinstance(v, bool):
                return jsonify({"error": f"{k}.enabled 应为布尔值"}), 400
            crawlers[k] = v

    keywords = data.get("keywords")
    if keywords is not None:
        if not isinstance(keywords, list) or not keywords \
                or not all(isinstance(k, str) and k.strip() for k in keywords):
            return jsonify({"error": "keywords 应为非空字符串数组"}), 400
        keywords = [k.strip() for k in keywords]

    keyword_mode = data.get("keyword_mode")
    if keyword_mode is not None and keyword_mode not in ("any", "all"):
        return jsonify({"error": "keyword_mode 应为 any 或 all"}), 400

    if schedule_time is None and crawlers is None and keywords is None and keyword_mode is None:
        return jsonify({"error": "没有要保存的配置项（schedule_time / crawlers / keywords）"}), 400

    try:
        _write_config(schedule_time=schedule_time, crawlers=crawlers,
                      keywords=keywords, keyword_mode=keyword_mode)
        cfg = _read_config()
    except Exception as e:
        return jsonify({"error": f"保存配置失败：{e}"}), 500
    return jsonify({"ok": True, "config": _mask_config(cfg)})


@admin_bp.route("/api/report/summary")
def api_report_summary():
    err = _guard_login()
    if err:
        return err
    mod = _app_mod()
    data = _build_report_data(**_query_filters(), dept=_member_dept(mod))
    return jsonify({
        "kpi": data["kpi"], "matrix": data["matrix"], "deadline_soon": data["deadline_soon"],
        "status_labels": data["status_labels"], "status_dist": data["status_dist"],
        "ref_list": data["ref_list"], "summary": _build_summary_md(data),
        "generated": data["generated"], "filter": data["filter"],
    })


@admin_bp.route("/api/report/export")
def api_report_export():
    err = _guard_login()
    if err:
        return err
    mod = _app_mod()
    data = _build_report_data(**_query_filters(), dept=_member_dept(mod))
    md = _build_full_md(data)
    filename = f"yundian-report-{datetime.now().strftime('%Y-%m-%d')}.md"
    resp = Response(md, mimetype="text/plain")
    resp.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return resp


@admin_bp.route("/api/report/by-person")
def api_report_by_person():
    """v0.3.0：按人统计所负责项目（主负责人 owners / 分管领导 leaders）。"""
    err = _guard_login()
    if err:
        return err
    mod = _app_mod()
    conn = mod.get_db()
    try:
        users_dept = {str(r["id"]): (r["dept"] or "")
                      for r in conn.execute("SELECT id, dept FROM users").fetchall()}
        dept = _member_dept(mod)
        owners = _build_person_stats(conn, "owner_id", "owner_name", users_dept, dept)
        leaders = _build_person_stats(conn, "leader_id", "leader_name", users_dept, dept)
    finally:
        conn.close()
    return jsonify({"owners": owners, "leaders": leaders})
