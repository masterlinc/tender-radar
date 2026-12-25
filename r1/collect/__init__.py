"""F08 采集：适配器协议、抓取、入库 worker、提醒发送。

对接口径见 `标讯雷达-商用设计与研发验收包-R1/03-采集提醒与周报.md`：
- 适配器逐页返回 items、显式空结果标记、页数、失败页、错误码；
- 禁止吞错返回空数组；
- 以入库为准，每页短事务写 notice / project / 候选节点 / source_run 计数 / outbox。
"""
from __future__ import annotations

from .protocol import FetchResult, Page, TenderItem
from .worker import run_batch, run_pending, run_scheduled, sweep_stale
from .deliver import deliver_due, cancel_project_jobs

__all__ = [
    "FetchResult",
    "Page",
    "TenderItem",
    "run_batch",
    "run_pending",
    "run_scheduled",
    "sweep_stale",
    "deliver_due",
    "cancel_project_jobs",
]
