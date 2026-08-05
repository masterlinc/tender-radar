from __future__ import annotations

from pathlib import Path

from jinja2 import Template

from yundian.models import FollowUp

FOLLOWUP_TEMPLATE = """\
---
tags: [招标跟进, TenderRadar]
source: {{ followup.source }}
report_date: {{ followup.report_date }}
url: {{ followup.url }}
created: {{ followup.created_at.isoformat() }}
---

# {{ followup.project_title }}

## 基本信息
- 来源：{{ followup.source }}
- 报告日期：{{ followup.report_date }}
- 链接：{{ followup.url }}

## 跟进原因
{{ followup.reason or '（群内反馈）' }}

## 群内反馈
{% for m in followup.messages %}
- {{ m.ts.strftime('%Y-%m-%d %H:%M') }} {{ m.sender }}：{{ m.text }}
{% endfor %}
"""


class ObsidianWriter:
    """把 FollowUp 写成 Obsidian 笔记卡片。"""

    def __init__(self, vault_path: str | Path, section: str = "03-业务与项目/运营管理专区"):
        self.root = Path(vault_path) / section

    def write_followup(self, followup: FollowUp) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        day = followup.created_at.strftime("%Y-%m-%d")
        safe_title = sanitize_filename(followup.project_title)
        filename = f"{day}-{safe_title}.md"
        path = self.root / filename
        content = Template(FOLLOWUP_TEMPLATE).render(followup=followup).strip()
        path.write_text(content + "\n", encoding="utf-8")
        return path

    def write_summary(self, report) -> Path:
        """写当日业务机会日报汇总卡（同名覆盖，幂等）。"""
        from yundian.models import DailyReport  # 延迟导入避免循环

        self.root.mkdir(parents=True, exist_ok=True)
        today = report.date
        lines = [
            "---",
            "tags: [TenderRadar, 业务机会, 自动跟踪]",
            f"date: {today}",
            "---",
            "",
            f"# TenderRadar 业务机会日报（{today}）",
            f"- 关键词：{'、'.join(report.keywords)}",
            f"- 新机会：{report.total} 条",
            "",
            "## 机会清单",
        ]
        for i, item in enumerate(report.items, 1):
            pd = item.publish_date.strftime("%Y-%m-%d") if item.publish_date else "未知"
            lines.append(f"{i}. {item.title}")
            lines.append(f"   - 来源：{item.source} ｜ 发布：{pd} ｜ 链接：[ccgp]({item.url})")
        path = self.root / f"{today}-TenderRadar 业务机会日报.md"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path


def sanitize_filename(name: str) -> str:
    """去掉 Windows/macOS 文件名非法字符，避免标题中的 / : 等破坏路径。"""
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip()
