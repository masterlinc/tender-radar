from datetime import datetime
from pathlib import Path

from yundian.models import FeedbackMessage, FollowUp
from yundian.storage.obsidian import ObsidianWriter, sanitize_filename


def _followup() -> FollowUp:
    return FollowUp(
        project_title="云南省某县水利工程招标公告",
        source="ccgp",
        url="https://x/1",
        report_date="2026-08-04",
        reason="群内多人反馈值得跟进",
        messages=[
            FeedbackMessage(sender="张三", text="这个值得跟进 https://x/1", ts=datetime(2026, 8, 4, 9, 0)),
        ],
        created_at=datetime(2026, 8, 4, 21, 0),
    )


def test_write_followup_creates_card(tmp_path: Path):
    writer = ObsidianWriter(tmp_path, section="云滇业务项目跟进专区")
    path = writer.write_followup(_followup())
    assert path.exists()
    assert "云滇业务项目跟进专区" in str(path)
    assert path.name.startswith("2026-08-04-")
    content = path.read_text(encoding="utf-8")
    assert "云南省某县水利工程招标公告" in content
    assert "张三" in content and "值得跟进" in content
    assert "tags: [招标跟进, 云滇业务]" in content


def test_write_followup_twice_same_path(tmp_path: Path):
    # 同一项目卡片按 日期-标题 命名，二次写入幂等覆盖（FeedbackCollector 已聚合全部反馈）
    writer = ObsidianWriter(tmp_path)
    p1 = writer.write_followup(_followup())
    p2 = writer.write_followup(_followup())
    assert p1 == p2


def test_sanitize_filename_strips_illegal_chars():
    assert "\\/:*?\"<>|" not in sanitize_filename("a/b\\c:d*e?f\"g<h>i|j")
