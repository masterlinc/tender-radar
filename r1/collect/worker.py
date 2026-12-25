"""F08 worker：领任务、冻结配置、逐页短事务入库、去重与更正、状态收口。

不绕过任何来源的访问控制：适配器报 BLOCKED/TIMEOUT/PARSE_CHANGED 时原样落库并如实计失败，
绝不把防护页当成“本次没有新项目”。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .. import core, rules
from .protocol import (LEASE_BUSY, NOTICE_CORRECTION, NOTICE_RESULT,
                       NOTICE_TERMINATE, TenderItem, strip_noise)
from . import sources as source_registry
from .deliver import cancel_project_jobs
from .http import Fetcher

TZ = core.TZ
KINDS = ("document", "signup", "visit", "deposit", "submit", "other")
LEASE_TTL = 600          # 秒：单源租约
ORPHAN_MINUTES = 30      # running 超过 30 分钟且无有效租约判失败
CATCHUP_HOURS = 48


# ---------------- 基础 ----------------


def _hash(item: TenderItem) -> str:
    payload = {
        "title": item.title.strip(),
        "buyer": item.buyer.strip(),
        "code": item.project_code.strip(),
        "lot": item.lot.strip(),
        "type": item.notice_type,
        "amount": item.amount_raw.strip(),
        "published": item.published_at.strftime("%Y-%m-%d %H:%M") if item.published_at else "",
        "body": strip_noise(item.body or item.summary)[:20000],
    }
    return hashlib.sha256(core.jsonb(payload).encode("utf-8")).hexdigest()


def _dedupe_key(item: TenderItem) -> str:
    """跨源只在采购人 + 项目编号 + 标包三项都稳定非空时才可能同项目。"""
    if not (item.buyer and item.project_code and item.lot):
        return ""
    return f"{core.norm_name(item.buyer)}|{core.norm_name(item.project_code)}|{core.norm_name(item.lot)}"


def _matches(text: str, keywords: list[str], excluded: list[str], mode: str) -> bool:
    if any(x and x in text for x in excluded):
        return False
    if not keywords:
        return False
    hits = [k for k in keywords if k and k in text]
    return len(hits) == len(keywords) if mode == "all" else bool(hits)


def _now_local(now: datetime) -> datetime:
    return now.astimezone(TZ)


def _window_hours(now: datetime) -> int:
    return 168 if _now_local(now).weekday() == 0 else CATCHUP_HOURS


def default_window(conn, dept: str, now: datetime) -> tuple[datetime, datetime]:
    """正常按最近 48 小时；周一扩到近 7 日；与上次整批成功留 6 小时重叠，靠去重吸收。"""
    hours = _window_hours(now)
    start = now - timedelta(hours=hours)
    row = conn.execute(
        "SELECT MAX(finished_at) AS t FROM source_run WHERE dept_id=? AND status IN ('ok','partial')",
        (dept,)).fetchone()
    last = core.parse_utc(row["t"]) if row and row["t"] else None
    if last is not None:
        overlap = last - timedelta(hours=6)
        if overlap > start:
            start = overlap
    return start, now


def planned_at(now: datetime, run_time: str) -> datetime:
    try:
        hh, mm = [int(x) for x in str(run_time).split(":")[:2]]
    except Exception:
        hh, mm = 8, 0
    local = _now_local(now)
    return local.replace(hour=hh, minute=mm, second=0, microsecond=0)


def _lease(conn, name: str, owner: str, now: datetime, ttl: int = LEASE_TTL) -> bool:
    stamp = core.utc(now)
    row = conn.execute("SELECT * FROM lease WHERE name=?", (name,)).fetchone()
    if row is not None and row["expires_at"] > stamp and row["owner"] != owner:
        return False
    conn.execute(
        "INSERT INTO lease(name,owner,expires_at) VALUES (?,?,?)"
        " ON CONFLICT(name) DO UPDATE SET owner=excluded.owner, expires_at=excluded.expires_at",
        (name, owner, core.utc(now + timedelta(seconds=ttl))))
    return True


def _release(conn, name: str, owner: str) -> None:
    conn.execute("DELETE FROM lease WHERE name=? AND owner=?", (name, owner))


def _dept_members(conn, dept: str) -> list[str]:
    return [r["id"] for r in conn.execute(
        "SELECT id FROM member WHERE dept_id=? AND active=1 AND role IN ('admin','manager')", (dept,))]


def _recipient_for(conn, project) -> str | None:
    if project["owner_id"]:
        return project["owner_id"]
    if project["lead_id"]:
        return project["lead_id"]
    row = conn.execute(
        "SELECT id FROM member WHERE dept_id=? AND role='manager' AND active=1 LIMIT 1",
        (project["dept_id"],)).fetchone()
    if row:
        return row["id"]
    row = conn.execute("SELECT id FROM member WHERE role='admin' AND active=1 LIMIT 1").fetchone()
    return row["id"] if row else None


# ---------------- 候选节点 ----------------


def _dedupe_amount_raw(text: str | None) -> str | None:
    """同一句预算被正则重复命中时会得到「a；a；a」，去重保序，只留一份原文。"""
    if not text:
        return None
    import re

    seen, out = set(), []
    for part in str(text).replace("，", "；").split("；"):
        part = part.strip()
        if not part:
            continue
        digits = re.sub(r"[^0-9.]", "", part)  # 「1,805,000元」与「1805000元」是同一个数
        if digits and digits in seen:
            continue
        if digits:
            seen.add(digits)
        out.append(part)
    return "；".join(out) or None


def _insert_candidates(conn, *, project_id: str, notice_id: str, fields: dict, now: datetime) -> list[str]:
    made: list[str] = []
    nodes = [n for n in (fields.get("milestones") or []) if n.get("kind") in KINDS and (n.get("rawPhrase") or "").strip()]
    # 「获取文件时间：X 至 Y」会同时命中起止两天，签收口径只认截止日
    def _when(node) -> str:
        if node.get("dueAt"):
            return node["dueAt"]
        digits = "".join(ch if ch.isdigit() else "-" for ch in (node.get("rawPhrase") or ""))
        return digits

    documents = [n for n in nodes if n.get("kind") == "document"]
    if len(documents) > 1:
        keep = max(documents, key=_when)
        nodes = [n for n in nodes if n.get("kind") != "document" or n is keep]
    seen_pairs = set()
    for node in nodes:
        kind = node.get("kind")
        phrase = (node.get("rawPhrase") or "").strip()
        pair = (kind, node.get("dueAt"))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        dup = conn.execute(
            "SELECT 1 FROM milestone WHERE project_id=? AND kind=? AND raw_phrase=? AND state IN ('candidate','confirmed')",
            (project_id, kind, phrase[:500])).fetchone()
        if dup:
            continue
        mid = core.new_id("ms")
        conn.execute(
            "INSERT INTO milestone(id,project_id,notice_id,kind,due_at,raw_phrase,state,version)"
            " VALUES (?,?,?,?,?,?,'candidate',1)",
            (mid, project_id, notice_id, kind, node.get("dueAt"), phrase[:500]))
        made.append(mid)
    return made


def _days_to_submit(fields: dict, now: datetime) -> int | None:
    for node in fields.get("milestones") or []:
        if node.get("kind") == "submit" and node.get("dueAt"):
            due = core.parse_utc(node["dueAt"])
            if due:
                return max(0, (due - now).days)
    return None


def _score(conn, settings, dept: str, item: TenderItem, fields: dict, keywords: list[str],
           excluded: list[str], now: datetime) -> tuple[int, dict]:
    amount = fields.get("amountFen")
    if amount == 0:
        amount = None
    buyer = fields.get("accountName") or item.buyer
    won = lost = projects = 0
    if buyer:
        norm = core.norm_name(buyer)
        acc = conn.execute("SELECT id FROM account WHERE dept_id=? AND norm=?", (dept, norm)).fetchone()
        if acc:
            stats = conn.execute(
                "SELECT SUM(state='won') AS won, SUM(state='lost') AS lost, COUNT(*) AS n"
                " FROM project WHERE account_id=? AND archived_at IS NULL", (acc["id"],)).fetchone()
            won, lost, projects = stats["won"] or 0, stats["lost"] or 0, stats["n"] or 0
    return rules.score_project(
        amount_fen=amount, title=item.title, requirements=fields.get("requirements"),
        keywords=keywords, excluded=excluded, days=_days_to_submit(fields, now),
        won=int(won), lost=int(lost), account_projects=int(projects))


# ---------------- 入库 ----------------


def _create_project(conn, settings, dept: str, item: TenderItem, fields: dict, now: datetime,
                    keywords: list[str], excluded: list[str]) -> tuple[str, str]:
    pid = core.new_id("pj")
    if item.notice_type == NOTICE_RESULT:
        kind = "result"
    elif item.notice_type in (NOTICE_CORRECTION, NOTICE_TERMINATE):
        kind = "intel"  # 找不到原项目的更正/终止，只作情报，不冒充投标机会
    else:
        kind = "tender"
    title = (item.title or fields.get("title") or "待核实公告")[:200].strip() or "待核实公告"
    amount = None if kind == "result" else fields.get("amountFen")
    if amount == 0:
        amount = None
    score, detail = _score(conn, settings, dept, item, fields, keywords, excluded, now)
    stamp = core.utc(now)
    conn.execute(
        "INSERT INTO project(id,dept_id,owner_id,lead_id,account_id,title,buyer_raw,lot,code,region,"
        "amount_fen,amount_raw,requirements,origin,kind,state,verification,raw_text,source_url,dedupe_key,"
        "score,score_detail,created_at,updated_at,version)"
        " VALUES (?,?,NULL,NULL,NULL,?,?,?,?,?,?,?,?,'feed',?,?,'pending',?,?,?,?,?,?,?,1)",
        (pid, dept, title, (item.buyer or fields.get("accountName") or "")[:160] or None,
         (item.lot or fields.get("lot") or None), (item.project_code or fields.get("code") or "")[:64] or None,
         item.region[:32] or None, amount, _dedupe_amount_raw(fields.get("amountRaw")),
         fields.get("requirements"),
         kind, "open", (item.body or item.summary or "")[:20000], item.url, _dedupe_key(item) or None,
         score, core.jsonb(detail), stamp, stamp))
    return pid, kind


def _add_notice(conn, *, dept: str, item: TenderItem, project_id: str, run_id: str,
                rev: int, now: datetime) -> str:
    nid = core.new_id("nt")
    conn.execute(
        "INSERT INTO notice(id,dept_id,source,external_key,rev,project_id,run_id,content_hash,url,body,"
        "published_at,received_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (nid, dept, item.source, item.external_key, rev, project_id, run_id, _hash(item),
         item.url, (item.body or item.summary or item.title)[:20000],
         item.published_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
         if item.published_at else None, core.utc(now)))
    return nid


def _bump(conn, project_id: str, now: datetime, *, verification: str | None = None) -> None:
    if verification:
        conn.execute("UPDATE project SET version=version+1, updated_at=?, verification=? WHERE id=?",
                     (core.utc(now), verification, project_id))
    else:
        conn.execute("UPDATE project SET version=version+1, updated_at=? WHERE id=?", (core.utc(now), project_id))


def _find_by_notice(conn, dept: str, item: TenderItem):
    return conn.execute(
        "SELECT * FROM notice WHERE dept_id=? AND source=? AND external_key=? ORDER BY rev DESC LIMIT 1",
        (dept, item.source, item.external_key)).fetchone()


def _find_merge_target(conn, dept: str, item: TenderItem):
    key = _dedupe_key(item)
    if not key:
        return None
    kind = "result" if item.notice_type == NOTICE_RESULT else "tender"
    return conn.execute(
        "SELECT * FROM project WHERE dept_id=? AND dedupe_key=? AND kind=? AND archived_at IS NULL"
        " ORDER BY created_at LIMIT 1", (dept, key, kind)).fetchone()


_TITLE_NOISE = ("更正公告", "变更公告", "澄清公告", "终止公告", "废标公告", "流标公告", "补充公告",
                "更正", "变更", "澄清", "终止", "废标", "流标", "补充")


def _clean_title(text: str) -> str:
    out = text or ""
    for word in _TITLE_NOISE:
        out = out.replace(word, "")
    return core.norm_name(out)


def _find_revision_target(conn, dept: str, item: TenderItem, fields: dict):
    """更正/终止公告优先按明确引用绑定原项目；不能确定就不绑定，进待核实。"""
    lot = core.norm_name(item.lot or fields.get("lot") or "")
    code = item.project_code or fields.get("code") or ""
    if code:
        row = conn.execute(
            "SELECT * FROM project WHERE dept_id=? AND code=? AND kind='tender' AND archived_at IS NULL"
            " ORDER BY created_at DESC LIMIT 1", (dept, code)).fetchone()
        if row:
            other = core.norm_name(row["lot"] or "")
            if lot and other and lot != other:
                return None  # 同一采购项目的不同标包各算各的项目
            return row
    if item.revision_of:
        row = conn.execute("SELECT * FROM project WHERE id=?", (item.revision_of,)).fetchone()
        if row and row["dept_id"] == dept:
            return row
    base = _clean_title(item.title)
    if len(base) < 6:
        return None
    hits = [r for r in conn.execute(
        "SELECT * FROM project WHERE dept_id=? AND kind='tender' AND archived_at IS NULL", (dept,))
        if _clean_title(r["title"]) == base]
    return hits[0] if len(hits) == 1 else None


def _supersede(conn, project_id: str, kinds: list[str], now: datetime) -> list[str]:
    if kinds:
        marks = ",".join("?" * len(kinds))
        rows = conn.execute(
            f"SELECT id FROM milestone WHERE project_id=? AND state IN ('candidate','confirmed')"
            f" AND kind IN ({marks})", (project_id, *kinds)).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM milestone WHERE project_id=? AND state IN ('candidate','confirmed')",
            (project_id,)).fetchall()
    ids = [r["id"] for r in rows]
    for mid in ids:
        conn.execute("UPDATE milestone SET state='superseded', version=version+1 WHERE id=?", (mid,))
    return ids


def _notify_changed(conn, settings, project, notice_id: str, rev: int, now: datetime) -> None:
    recipient = _recipient_for(conn, project)
    if not recipient:
        return
    core.enqueue(conn, settings, dept=project["dept_id"], recipient=recipient, kind="notice",
                 ref_id=project["id"], ref_version=project["version"], slot=f"changed-{notice_id}",
                 due_at=core.utc(now),
                 payload={"title": project["title"], "projectId": project["id"], "revision": rev,
                          "text": "文件已更正，需重新核对来源"})


# ---------------- 单条公告落库 ----------------


def _ingest_item(conn, settings, dept: str, run_id: str, item: TenderItem, *, keywords: list[str],
                 excluded: list[str], mode: str, now: datetime) -> dict:
    """返回 {'fetched':1,'matched':0/1,'added':0/1,'changed':0/1}；调用方负责计数。"""
    stat = {"fetched": 1, "matched": 0, "added": 0, "changed": 0}
    text = item.text
    is_revision_notice = item.notice_type in (NOTICE_CORRECTION, NOTICE_TERMINATE)
    hit = _matches(text, keywords, excluded, mode)

    norm_text, _ = rules.normalize(text)
    fields, _ev, _issues = rules.extract(norm_text, now, mode="lead")
    if item.notice_type == NOTICE_RESULT:
        # 中标结果只作只读结果，不生成待办节点
        fields.pop("milestones", None)
        fields.pop("followup", None)

    existing_notice = _find_by_notice(conn, dept, item)
    if existing_notice is not None:
        project = conn.execute("SELECT * FROM project WHERE id=?",
                               (existing_notice["project_id"],)).fetchone()
        same = existing_notice["content_hash"] == _hash(item)
        if same:
            return stat  # 相同 key 同摘要：只加去重计数（不落库、不新增修订）
        stat["matched"] = 1
        stat["changed"] = 1
        notice_id = _add_notice(conn, dept=dept, item=item, project_id=project["id"], run_id=run_id,
                                rev=existing_notice["rev"] + 1, now=now)
        _bump(conn, project["id"], now, verification="changed")
        kinds = [n["kind"] for n in (fields.get("milestones") or []) if n.get("kind") in KINDS]
        superseded = _supersede(conn, project["id"], kinds, now)
        if superseded:
            cancel_project_jobs(conn, project["id"], milestone_ids=superseded)
        _insert_candidates(conn, project_id=project["id"], notice_id=notice_id, fields=fields, now=now)
        fresh = conn.execute("SELECT * FROM project WHERE id=?", (project["id"],)).fetchone()
        _notify_changed(conn, settings, fresh, notice_id, existing_notice["rev"] + 1, now)
        return stat

    if is_revision_notice:
        target = _find_revision_target(conn, dept, item, fields)
        if target is not None:
            stat["matched"] = 1
            stat["changed"] = 1
            notice_id = _add_notice(conn, dept=dept, item=item, project_id=target["id"], run_id=run_id,
                                    rev=1, now=now)
            _bump(conn, target["id"], now, verification="changed")
            kinds = [n["kind"] for n in (fields.get("milestones") or []) if n.get("kind") in KINDS]
            superseded = _supersede(conn, target["id"], kinds, now)
            if superseded:
                cancel_project_jobs(conn, target["id"], milestone_ids=superseded)
            _insert_candidates(conn, project_id=target["id"], notice_id=notice_id, fields=fields, now=now)
            if (item.notice_type == NOTICE_TERMINATE and target["kind"] == "tender"
                    and target["state"] == "open" and target["owner_id"] is None):
                conn.execute("UPDATE project SET state='cancelled', verification='withdrawn', updated_at=?"
                             " WHERE id=?", (core.utc(now), target["id"]))
            fresh = conn.execute("SELECT * FROM project WHERE id=?", (target["id"],)).fetchone()
            _notify_changed(conn, settings, fresh, notice_id, 1, now)
            return stat
        if not hit:
            return stat  # 无法绑定又不命中订阅：不造项目

    if not hit:
        return stat
    stat["matched"] = 1

    target = _find_merge_target(conn, dept, item)
    if target is not None:
        notice_id = _add_notice(conn, dept=dept, item=item, project_id=target["id"], run_id=run_id,
                                rev=1, now=now)
        _bump(conn, target["id"], now)
        _insert_candidates(conn, project_id=target["id"], notice_id=notice_id, fields=fields, now=now)
        return stat

    pid, _kind = _create_project(conn, settings, dept, item, fields, now, keywords, excluded)
    notice_id = _add_notice(conn, dept=dept, item=item, project_id=pid, run_id=run_id, rev=1, now=now)
    _insert_candidates(conn, project_id=pid, notice_id=notice_id, fields=fields, now=now)
    stat["added"] = 1
    return stat


# ---------------- 批次 ----------------


def _freeze_config(conn, dept: str, batch: str, pref, now: datetime, window, pages: int) -> dict:
    row = conn.execute("SELECT * FROM batch_config WHERE batch=?", (batch,)).fetchone()
    if row is not None:
        return core.load(row["config_json"], {})
    cfg = {
        "keywords": core.load(pref["keywords"], []),
        "extended": core.load(pref["extended"], []),
        "excluded": core.load(pref["excluded"], []),
        "matchMode": pref["match_mode"],
        "sources": core.load(pref["sources"], []),
        "parserVersions": dict(source_registry.PARSER_VERSIONS),
        "window": {"start": core.utc(window[0]), "end": core.utc(window[1])},
        "pages": pages,
    }
    conn.execute(
        "INSERT INTO batch_config(batch,dept_id,scheduled_at,config_version,config_json) VALUES (?,?,?,?,?)",
        (batch, dept, core.utc(planned_at(now, pref["run_time"])), pref["version"], core.jsonb(cfg)))
    return cfg


def _sink_factory(settings, db, run_id: str, dept: str, cfg: dict, now: datetime, acc: dict):
    def sink(page) -> dict:
        stats = {"fetched": 0, "matched": 0, "added": 0, "changed": 0, "deduped": 0}
        with db.write() as conn:
            for item in page.items:
                got = _ingest_item(conn, settings, dept, run_id, item,
                                   keywords=cfg["keywords"], excluded=cfg["excluded"],
                                   mode=cfg["matchMode"], now=now)
                for key in ("fetched", "matched", "added", "changed"):
                    stats[key] += got[key]
            conn.execute(
                "UPDATE source_run SET fetched=fetched+?, matched=matched+?, added=added+?, changed=changed+?"
                " WHERE id=?", (stats["fetched"], stats["matched"], stats["added"], stats["changed"], run_id))
        for key in ("fetched", "matched", "added", "changed"):
            acc[key] += stats[key]
        return stats
    return sink


def run_batch(settings, db: core.Db | None = None, *, dept: str, batch: str | None = None,
              sources: list[str] | None = None, now: datetime | None = None,
              adapters: dict[str, Callable[[], Any]] | None = None, pages: int = 2,
              max_details: int = 40, deliver: bool = False, worker_id: str = "worker") -> dict:
    """跑一个部门的一个批次。可重复调用：已 ok 的源跳过，queued/failed/partial 重跑。"""
    now = now or settings.now()
    db = db or core.Db(settings)
    out: dict[str, Any] = {"dept": dept, "batch": "", "configVersion": None, "runs": [], "status": "skipped"}
    with db.read() as conn:
        pref = conn.execute("SELECT * FROM preference WHERE dept_id=?", (dept,)).fetchone()
    if pref is None:
        out["note"] = "部门没有订阅配置"
        return out
    enabled = core.load(pref["sources"], [])
    if not enabled:
        out["note"] = "未启用任何来源"
        out["status"] = "disabled"
        return out
    use = [s for s in (sources or enabled) if s in source_registry.REGISTRY]
    if not use:
        out["note"] = "没有可用适配器"
        out["status"] = "disabled"
        return out
    batch = batch or f"{dept}:{core.local_day(now)}:v{pref['version']}"
    out["batch"] = batch
    with db.read() as conn:
        window = default_window(conn, dept, now)
    with db.write() as conn:
        cfg = _freeze_config(conn, dept, batch, pref, now, window, pages)
    out["configVersion"] = pref["version"]
    out["window"] = cfg.get("window")

    for source in use:
        run = _run_source(settings, db, dept=dept, batch=batch, source=source, cfg=cfg, now=now,
                          adapters=adapters, pages=pages, max_details=max_details, worker_id=worker_id)
        out["runs"].append(run)
    statuses = [r["status"] for r in out["runs"]]
    if any(s == "running" for s in statuses):
        out["status"] = "running"
    elif all(s == "ok" for s in statuses):
        out["status"] = "ok"
    elif any(s in ("ok", "partial") for s in statuses):
        out["status"] = "partial"
    elif statuses:
        out["status"] = "failed"
    if deliver:
        out["delivered"] = deliver_due_from(settings, db, now=now)
    return out


def _run_source(settings, db, *, dept: str, batch: str, source: str, cfg: dict, now: datetime,
                adapters: dict | None, pages: int, max_details: int, worker_id: str) -> dict:
    lease_name = f"source:{dept}:{source}"
    run_id = None
    with db.write() as conn:
        if not _lease(conn, lease_name, worker_id, now):
            return {"source": source, "status": "skipped", "errorCode": LEASE_BUSY,
                    "note": "同源已有任务在跑"}
        row = conn.execute("SELECT * FROM source_run WHERE dept_id=? AND batch=? AND source=?",
                           (dept, batch, source)).fetchone()
        if row is not None and row["status"] == "ok":
            _release(conn, lease_name, worker_id)
            return {"source": source, "status": "ok", "skipped": True, "errorCode": "",
                    "fetched": row["fetched"], "matched": row["matched"], "added": row["added"],
                    "changed": row["changed"]}
        if row is None:
            run_id = core.new_id("sr")
            conn.execute(
                "INSERT INTO source_run(id,dept_id,batch,source,status,started_at) VALUES (?,?,?,?,'running',?)",
                (run_id, dept, batch, source, core.utc(now)))
        else:
            run_id = row["id"]
            conn.execute("UPDATE source_run SET status='running', started_at=?, finished_at=NULL, err_code=NULL"
                         " WHERE id=?", (core.utc(now), run_id))
    try:
        factory = (adapters or {}).get(source)
        adapter = factory() if callable(factory) else source_registry.build(source)
        cfg_dict = {
            "keywords": cfg["keywords"], "excluded": cfg["excluded"], "matchMode": cfg["matchMode"],
        }
        acc = {"fetched": 0, "matched": 0, "added": 0, "changed": 0}
        window = (core.parse_utc(cfg["window"]["start"]), core.parse_utc(cfg["window"]["end"]))
        result = adapter.run(keywords=cfg_dict["keywords"], mode=cfg["matchMode"],
                             window_start=window[0], window_end=window[1], pages=pages,
                             sink=_sink_factory(settings, db, run_id, dept, cfg, now, acc),
                             max_details=max_details)
        status = result.status
        err = result.error_code
        detail = result.note or next((p.error_detail for p in result.failed_pages if p.error_detail), "")
        with db.write() as conn:
            conn.execute(
                "UPDATE source_run SET status=?, finished_at=?, err_code=?, fetched=?, matched=?, added=?, changed=?"
                " WHERE id=?",
                (status, core.utc(now), err or None, acc["fetched"], acc["matched"], acc["added"],
                 acc["changed"], run_id))
            _notify_source_health(conn, settings, dept, source, batch, run_id, status, err, now)
            _release(conn, lease_name, worker_id)
        return {"source": source, "status": status, "errorCode": err, "errorDetail": detail,
                "pages": len(result.pages), "failedPages": [p.page_no for p in result.failed_pages],
                "fetched": acc["fetched"], "matched": acc["matched"], "added": acc["added"],
                "changed": acc["changed"], "parserVersion": result.parser_version}
    except Exception as exc:  # 适配器自身异常也要收口，不能留 running
        detail = f"{type(exc).__name__}: {str(exc)[:160]}"
        with db.write() as conn:
            conn.execute("UPDATE source_run SET status='failed', finished_at=?, err_code=? WHERE id=?",
                         (core.utc(now), "ADAPTER_ERROR", run_id))
            _notify_source_health(conn, settings, dept, source, batch, run_id, "failed", "ADAPTER_ERROR", now)
            _release(conn, lease_name, worker_id)
        return {"source": source, "status": "failed", "errorCode": "ADAPTER_ERROR", "errorDetail": detail}


def _notify_source_health(conn, settings, dept: str, source: str, batch: str, run_id: str,
                          status: str, err: str, now: datetime) -> None:
    """连续两次失败通知管理员；恢复只报一次。"""
    rows = conn.execute(
        "SELECT status FROM source_run WHERE dept_id=? AND source=? AND id<>? AND finished_at IS NOT NULL"
        " ORDER BY started_at DESC LIMIT 2", (dept, source, run_id)).fetchall()
    prev = [r["status"] for r in rows]
    admins = [r["id"] for r in conn.execute(
        "SELECT id FROM member WHERE role='admin' AND active=1")]
    if status == "failed" and len(prev) >= 1 and all(s == "failed" for s in prev[:1]):
        for mid in admins:
            core.enqueue(conn, settings, dept=dept, recipient=mid, kind="source", ref_id=batch,
                         ref_version=1, slot=f"fail-{source}-{run_id}", due_at=core.utc(now),
                         payload={"source": source, "errorCode": err, "text": "连续两次采集失败"})
    elif status in ("ok", "partial") and len(prev) >= 2 and all(s == "failed" for s in prev):
        for mid in admins:
            core.enqueue(conn, settings, dept=dept, recipient=mid, kind="source", ref_id=batch,
                         ref_version=1, slot=f"recover-{source}-{run_id}", due_at=core.utc(now),
                         payload={"source": source, "text": "采集已恢复"})
    _ = batch


# ---------------- 入口：补采、定时、僵尸回收 ----------------


def run_pending(settings, db: core.Db | None = None, *, now: datetime | None = None,
                adapters: dict | None = None, limit: int = 10, pages: int = 2,
                max_details: int = 40) -> list[dict]:
    """消费 queued 任务（含重试接口产生的行）。"""
    now = now or settings.now()
    db = db or core.Db(settings)
    with db.read() as conn:
        rows = conn.execute(
            "SELECT dept_id, batch FROM source_run WHERE status='queued' ORDER BY started_at LIMIT ?",
            (limit,)).fetchall()
    done: list[dict] = []
    for row in rows:
        with db.read() as conn:
            srcs = [r["source"] for r in conn.execute(
                "SELECT source FROM source_run WHERE dept_id=? AND batch=? AND status='queued'",
                (row["dept_id"], row["batch"]))]
        done.append(run_batch(settings, db, dept=row["dept_id"], batch=row["batch"], sources=srcs,
                              now=now, adapters=adapters, pages=pages, max_details=max_details))
    return done


def run_scheduled(settings, db: core.Db | None = None, *, now: datetime | None = None,
                  adapters: dict | None = None, pages: int = 2, max_details: int = 40,
                  deliver: bool = True) -> dict:
    """每日按 run_time 跑一次：到期部门建批次；随后清僵尸、发提醒。"""
    now = now or settings.now()
    db = db or core.Db(settings)
    local = _now_local(now)
    result: dict[str, Any] = {"ran": [], "skipped": [], "swept": [], "delivered": {}}
    with db.read() as conn:
        depts = [r["id"] for r in conn.execute("SELECT id FROM dept ORDER BY id")]
    for dept in depts:
        with db.read() as conn:
            pref = conn.execute("SELECT * FROM preference WHERE dept_id=?", (dept,)).fetchone()
        if pref is None or not core.load(pref["sources"], []):
            result["skipped"].append({"dept": dept, "why": "disabled"})
            continue
        due = planned_at(now, pref["run_time"])
        if local < due + timedelta(minutes=0) and local < due:
            result["skipped"].append({"dept": dept, "why": "before_run_time"})
            continue
        batch = f"{dept}:{local.strftime('%Y-%m-%d')}:v{pref['version']}"
        with db.read() as conn:
            exists = conn.execute("SELECT 1 FROM source_run WHERE dept_id=? AND batch=? LIMIT 1",
                                  (dept, batch)).fetchone()
        if exists:
            result["skipped"].append({"dept": dept, "why": "already_ran"})
            continue
        result["ran"].append(run_batch(settings, db, dept=dept, batch=batch, now=now,
                                       adapters=adapters, pages=pages, max_details=max_details))
    result["swept"] = sweep_stale(settings, db, now=now)
    if deliver:
        result["delivered"] = deliver_due_from(settings, db, now=now)
    return result


def sweep_stale(settings, db: core.Db | None = None, *, now: datetime | None = None) -> list[dict]:
    """running 超过 30 分钟且无有效租约 → failed，并置一个 48 小时补采任务。"""
    now = now or settings.now()
    db = db or core.Db(settings)
    swept: list[dict] = []
    with db.read() as conn:
        rows = conn.execute("SELECT * FROM source_run WHERE status='running'").fetchall()
    for row in rows:
        started = core.parse_utc(row["started_at"])
        if started is None or (now - started) < timedelta(minutes=ORPHAN_MINUTES):
            continue
        lease = f"source:{row['dept_id']}:{row['source']}"
        with db.write() as conn:
            hold = conn.execute("SELECT * FROM lease WHERE name=?", (lease,)).fetchone()
            if hold is not None and hold["expires_at"] > core.utc(now):
                continue
            conn.execute("UPDATE source_run SET status='failed', finished_at=?, err_code='ORPHAN_RUNNING'"
                         " WHERE id=? AND status='running'", (core.utc(now), row["id"]))
            catchup = f"catchup-{core.local_day(now)}-{core.new_id()[:6]}"
            conn.execute(
                "INSERT OR IGNORE INTO source_run(id,dept_id,batch,source,status,started_at)"
                " VALUES (?,?,?,?,'queued',?)",
                (core.new_id("sr"), row["dept_id"], catchup, row["source"], core.utc(now)))
        swept.append({"id": row["id"], "source": row["source"], "catchup": True})
    return swept


def deliver_due_from(settings, db: core.Db, *, now: datetime) -> dict:
    from .deliver import deliver_due

    return deliver_due(settings, db, now=now)
