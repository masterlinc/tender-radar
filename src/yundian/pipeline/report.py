from __future__ import annotations

from jinja2 import Environment, FileSystemLoader, select_autoescape

from yundian.models import DailyReport
from yundian.templates import TEMPLATE_DIR


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(enabled_extensions=(), default=False),
        trim_blocks=True,
        lstrip_blocks=True,
    )


class ReportBuilder:
    """把 DailyReport 渲染成适合微信群发送的纯文本/极简 Markdown。"""

    def __init__(self):
        self.template = _env().get_template("report_text.md.j2")

    def build_text(self, report: DailyReport) -> str:
        return self.template.render(report=report).strip()
