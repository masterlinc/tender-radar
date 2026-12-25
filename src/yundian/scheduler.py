from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from yundian.config import load_config
from yundian.crawlers.registry import build_crawlers
from yundian.deliver.notifier import build_notifier
from yundian.models import DailyReport
from yundian.pipeline.filter import matches_keywords
from yundian.pipeline.report import ReportBuilder
from yundian.storage.db import Store
from yundian.storage.paths import StorageError, resolve_storage, seen_db_for

logger = logging.getLogger("yundian")

DB_PATH_DEFAULT = Path("data/seen.db")


def run_daily(config: dict[str, Any]) -> DailyReport:
    """执行一次完整日报流程：抓取 → 过滤 → 去重 → 发送 → 登记。"""
    raw: list = []
    for crawler in build_crawlers(config):
        try:
            items = crawler.fetch()
            logger.info("%s 抓取 %d 条", crawler.source_name, len(items))
            raw.extend(items)
        except Exception:
            logger.exception("%s 抓取失败，跳过该源", crawler.source_name)

    filtered = [
        i for i in raw
        if matches_keywords(i.title, config["keywords"], config.get("keyword_mode", "any"))
    ]

    store = Store(seen_db_for(config))
    fresh = store.filter_new(filtered)
    report = DailyReport(
        date=datetime.now().strftime("%Y-%m-%d"),
        keywords=config["keywords"],
        items=fresh,
    )
    text = ReportBuilder().build_text(report)
    notifier = build_notifier(config)
    notifier.send_text(text)
    store.mark_seen(fresh)
    _persist_to_obsidian(config, report, fresh)
    logger.info("日报已发送：%d 条新机会", report.total)
    return report


def _persist_to_obsidian(config: dict[str, Any], report: DailyReport, fresh: list) -> None:
    """可选：把今日新机会自动写入 Obsidian（明细卡 + 当日汇总日报卡）。"""
    obs = config.get("obsidian", {})
    if not obs.get("auto_write", False):
        return
    try:
        from yundian.models import FollowUp
        from yundian.storage.obsidian import ObsidianWriter

        writer = ObsidianWriter(obs["vault_path"], section=obs.get("section", "03-业务与项目/运营管理专区"))
        for item in fresh:
            fu = FollowUp(
                project_title=item.title[:60],
                source=item.source,
                url=item.url,
                report_date=report.date,
                reason=f"自动跟踪搜集｜发布 {item.publish_date.strftime('%Y-%m-%d') if item.publish_date else '未知'}",
            )
            writer.write_followup(fu)
        summary = writer.write_summary(report)
        logger.info("已写入 Obsidian：%d 张明细卡 + 汇总卡 %s", len(fresh), summary)
    except Exception:
        logger.exception("Obsidian 写入失败（不影响日报发送）")


def _start_feedback_listener(config: dict[str, Any]) -> None:
    """wcferry 模式下，后台线程监听群反馈（真实环境）。"""
    if config["delivery"].get("type") != "wcferry":
        return
    from yundian.deliver.wcferry_bot import WcferryListener
    from yundian.feedback.collector import FeedbackCollector
    from yundian.storage.obsidian import ObsidianWriter
    from yundian.models import DailyReport

    import threading

    collector = FeedbackCollector(DailyReport(date=datetime.now().strftime("%Y-%m-%d"), keywords=config["keywords"]))
    writer = ObsidianWriter(config["obsidian"]["vault_path"], section=config["obsidian"]["section"])

    def handler(sender: str, text: str, ts: datetime) -> None:
        fu = collector.on_message(sender, text, ts)
        if fu and fu.url:  # 只自动写入能定位到具体项目的跟进
            path = writer.write_followup(fu)
            logger.info("已写入 Obsidian 跟进卡片: %s", path)

    listener = WcferryListener(config, handler=handler)
    thread = threading.Thread(target=listener.start, daemon=True)
    thread.start()
    logger.info("反馈监听已启动")


def _run_db_migrate(config: dict[str, Any]) -> int:
    """`--db-migrate`：建表、补列、合并遗留库、迁移前备份，结果打成一段 JSON。"""
    import json

    from yundian.storage.migrate import migrate

    try:
        report = migrate(config)
    except StorageError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["ok"]:
        logger.error("迁移后仍缺表：%s", ", ".join(report["missing_tables"]))
        return 1
    logger.info("迁移完成，存储根：%s", report["storage"]["root"])
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    config = load_config("config.yaml")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if "--db-migrate" in argv:
        return _run_db_migrate(config)

    if "--now" in argv:
        run_daily(config)
        return 0

    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    hh, mm = config["schedule"]["time"].split(":")
    scheduler = BlockingScheduler(timezone="Asia/Shanghai")
    scheduler.add_job(run_daily, CronTrigger(hour=int(hh), minute=int(mm)), args=[config], id="daily", misfire_grace_time=3600)
    logger.info("每日 %s:%s 执行日报任务", hh, mm)
    _start_feedback_listener(config)
    scheduler.start()
    return 0
