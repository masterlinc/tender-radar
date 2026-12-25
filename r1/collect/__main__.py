"""采集命令行：

    python -m r1.collect run --dept dp_xxx --pages 1 --details 3 --deliver
    python -m r1.collect pending          # 消费重试接口产生的 queued 任务
    python -m r1.collect schedule         # 定时一次：到期批次 + 僵尸回收 + 发提醒
    python -m r1.collect sweep
    python -m r1.collect deliver
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from ..core import Db, Settings
from . import deliver as deliver_mod
from . import worker


def _settings() -> Settings:
    root = Path(__file__).resolve().parents[2]
    data_dir = Path(os.environ.get("RADAR_DATA") or root / "data" / "r1")
    settings = Settings(
        data_dir=data_dir,
        dev=os.environ.get("RADAR_DEV", "1") == "1",
        secret=os.environ.get("RADAR_SECRET"),
        admin_password=os.environ.get("RADAR_ADMIN_PASSWORD"),
        team=os.environ.get("RADAR_TEAM", "云南瀚树机器人科技"),
    )
    db = Db(settings)
    db.bootstrap()
    return settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="r1.collect", description="标讯雷达 R1 采集器")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="跑一个部门的一个批次")
    run.add_argument("--dept", required=True)
    run.add_argument("--batch", default=None)
    run.add_argument("--source", action="append", default=None)
    run.add_argument("--pages", type=int, default=1)
    run.add_argument("--details", type=int, default=6)
    run.add_argument("--deliver", action="store_true")

    pend = sub.add_parser("pending", help="消费 queued 任务")
    pend.add_argument("--pages", type=int, default=1)
    pend.add_argument("--details", type=int, default=6)

    sch = sub.add_parser("schedule", help="定时一轮")
    sch.add_argument("--pages", type=int, default=1)
    sch.add_argument("--details", type=int, default=6)

    sub.add_parser("sweep", help="回收僵尸 running")
    sub.add_parser("deliver", help="发送到点提醒")

    args = parser.parse_args(argv)
    settings = _settings()
    db = Db(settings)
    if args.cmd == "run":
        out = worker.run_batch(settings, db, dept=args.dept, batch=args.batch, sources=args.source,
                               pages=args.pages, max_details=args.details, deliver=args.deliver)
    elif args.cmd == "pending":
        out = worker.run_pending(settings, db, pages=args.pages, max_details=args.details)
    elif args.cmd == "schedule":
        out = worker.run_scheduled(settings, db, pages=args.pages, max_details=args.details)
    elif args.cmd == "sweep":
        out = worker.sweep_stale(settings, db)
    else:
        out = deliver_mod.deliver_due(settings, db)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
