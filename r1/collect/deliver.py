"""outbox 发送器：到点的站内提醒落 inbox，并支持撤回。

发送与业务解耦：解析成功后外部通知失败只重试发送，绝不重建项目。
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .. import core

LEASE_SECONDS = 60
MAX_ATTEMPTS = 5


def deliver_due(settings, db: core.Db | None = None, *, now: datetime | None = None,
                limit: int = 50) -> dict:
    now = now or settings.now()
    db = db or core.Db(settings)
    sent, dead, skipped = 0, 0, 0
    with db.read() as conn:
        rows = conn.execute(
            "SELECT * FROM outbox WHERE state IN ('pending','leased') AND due_at<=?"
            " AND (lease_until IS NULL OR lease_until<=?) ORDER BY due_at LIMIT ?",
            (core.utc(now), core.utc(now), limit)).fetchall()
    for row in rows:
        with db.write() as conn:
            cur = conn.execute(
                "UPDATE outbox SET state='leased', attempts=attempts+1, lease_until=?"
                " WHERE id=? AND state IN ('pending','leased')",
                (core.utc(now + timedelta(seconds=LEASE_SECONDS)), row["id"]))
            if cur.rowcount == 0:
                skipped += 1
                continue
            attempts = conn.execute("SELECT attempts FROM outbox WHERE id=?", (row["id"],)).fetchone()["attempts"]
            if not row["recipient"]:
                conn.execute("UPDATE outbox SET state='dead', last_error='NO_RECIPIENT' WHERE id=?", (row["id"],))
                dead += 1
                continue
            if attempts > MAX_ATTEMPTS:
                conn.execute("UPDATE outbox SET state='dead', last_error='TOO_MANY_ATTEMPTS' WHERE id=?",
                             (row["id"],))
                dead += 1
                continue
            conn.execute(
                "INSERT INTO inbox(id,job_id,recipient,created_at) VALUES (?,?,?,?)"
                " ON CONFLICT(job_id) DO NOTHING",
                (core.new_id("ib"), row["id"], row["recipient"], core.utc(now)))
            conn.execute("UPDATE outbox SET state='sent', lease_until=NULL WHERE id=?", (row["id"],))
            sent += 1
    return {"sent": sent, "dead": dead, "skipped": skipped}


def cancel_project_jobs(conn, project_id: str, *, milestone_ids: list[str] | None = None) -> int:
    """更正/撤销时撤回待发提醒：未发送的直接取消，已入 inbox 的未读消息标记撤回。"""
    refs = [project_id]
    if milestone_ids:
        refs.extend(milestone_ids)
    marks = ",".join("?" * len(refs))
    rows = conn.execute(
        f"SELECT id FROM outbox WHERE ref_id IN ({marks}) AND state IN ('pending','leased')",
        tuple(refs)).fetchall()
    ids = [r["id"] for r in rows]
    for jid in ids:
        conn.execute("UPDATE outbox SET state='cancelled', lease_until=NULL WHERE id=?", (jid,))
        conn.execute("UPDATE inbox SET withdrawn_at=? WHERE job_id=? AND withdrawn_at IS NULL",
                     (core.utc(), jid))
    return len(ids)
