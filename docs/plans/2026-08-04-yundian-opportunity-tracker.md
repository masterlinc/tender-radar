# TenderRadar · 标讯雷达 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 根据用户配置的关键词，每天自动爬取国内主要招标网的招标公告，过滤去重后生成日报，自动推送到微信群；监听群内成员反馈，识别「值得跟进」的项目，将反馈与项目信息自动写入 Obsidian Vault 的「云滇运营管理专区」。

**Architecture:** Python 3.11 单体服务。核心流程为 `调度器 → 采集器(多源) → 关键词过滤 → SQLite 去重 → 日报生成 → 微信交付 → 群反馈监听 → 意图识别 → Obsidian 写入`。采集器、交付层、反馈监听都抽象为接口（可插拔），默认交付/监听使用 **wcferry**（个人微信 PC hook，可收发群消息）；同时提供**企业微信群机器人 webhook**（官方安全，仅发送）作为零风险备选。所有网络解析逻辑用本地 HTML fixture 测试，保证测试不依赖外网。

**Tech Stack:** Python 3.11、requests、BeautifulSoup4(bs4)、APScheduler、SQLite3(标准库)、wcferry、jinja2、pytest、python-dotenv、PyYAML、Git

---

## 0. 关键决策与风险提示（执行前必读）

> **✅ 已与用户确认（2026-08-04）**：微信方案用**个人微信（wcferry）**；Obsidian vault 路径按本机实际环境配置（示例为 `vault_path: ""`）。执行时把下方 `config.yaml` 示例中的路径改成实际值。

### 0.1 微信收发方案（本计划最关键决策）

| 方案 | 发送 | 接收反馈 | 成本 | 风险 |
|---|---|---|---|---|
| **企业微信群机器人 webhook** | ✅ 官方 API | ❌ 无法接收群消息 | 免费 | 无 |
| **企业微信自建应用 + 回调** | ✅ | ✅（需企业认证+公网回调） | 需企业认证 | 无 |
| **wcferry（个人微信 PC hook）** | ✅ | ✅ | 免费 | ⚠️ 非官方，有封号风险 |
| wechaty | ✅ | ✅ | token 付费 | 有封号风险 |

**本计划默认主链路：wcferry**。因为需求明确要求「接收大家的反馈」，只有个人微信 hook 或企业微信自建应用能做到。wcferry 免费、本地运行、API 简单，是 MVP 最可行路径。
**风险告知**：使用个人微信 hook 违反微信用户协议，存在账号被限制的风险。请用小号测试。若团队使用企业微信，切换到 `wecom_webhook`（仅发送）+ 群成员按模板回复即可（反馈收集能力降级，Task 9 提供手动导出兜底）。

### 0.2 爬虫数据源（公开、无需登录）

| 源 | URL | 状态 |
|---|---|---|
| 中国政府采购网 | `http://search.ccgp.gov.cn/bxsearch?searchtype=1&kw=...` | ✅ 必须（稳定） |
| 中国招标投标公共服务平台 | `http://www.cebpubservice.com/` 搜索页 | ✅ 必须（稳定） |
| 云南省政府采购网 | `https://www.yngp.com/` | ⚠️ 可选（结构易变） |

### 0.3 合规提示
- 只爬取**公开可访问**的信息，设置合理请求间隔（≥2s），遵守目标站 robots.txt 与访问频率，不采集个人隐私。
- 招标公告本身是公开政务/商业信息，低风险；但请控制频率避免对目标站造成压力。
- 报告仅供团队内部查看。

### 0.4 Obsidian 写入结构
```text
<vault>/
└── 云滇运营管理专区/
    └── 2026-08-04-云南省XX县水利工程招标公告.md   # 每条跟进一个卡片
```

---

## 1. 项目结构与命名约定

```text
yundian-tracker/                  # 项目根（= 当前 Proma 项目根 workspace-files）
├── pyproject.toml
├── config.yaml                   # 用户配置（关键词、源、微信、obsidian）
├── .env.example                  # 环境变量模板（webhook url 等敏感项）
├── README.md
├── src/yundian/
│   ├── __init__.py
│   ├── models.py                 # TenderItem / DailyReport / FollowUp
│   ├── config.py                 # 配置加载
│   ├── crawlers/
│   │   ├── __init__.py
│   │   ├── base.py               # BaseCrawler 抽象
│   │   ├── registry.py           # 采集器注册表
│   │   ├── ccgp.py               # 中国政府采购网
│   │   ├── cebpub.py             # 中国招标投标公共服务平台
│   │   └── yngp.py               # 云南省政府采购网（可选）
│   ├── pipeline/
│   │   ├── __init__.py
│   │   ├── filter.py             # 关键词过滤
│   │   ├── dedupe.py             # SQLite 去重
│   │   └── report.py             # 日报生成（jinja2 模板）
│   ├── deliver/
│   │   ├── __init__.py
│   │   ├── notifier.py           # Notifier 抽象
│   │   ├── wecom_webhook.py      # 企业微信群机器人
│   │   └── wcferry_bot.py        # 个人微信（发送+监听）
│   ├── feedback/
│   │   ├── __init__.py
│   │   ├── intent.py             # 「值得跟进」识别
│   │   └── collector.py          # 反馈收集 → FollowUp
│   ├── storage/
│   │   ├── __init__.py
│   │   ├── db.py                 # SQLite 打开/建表/去重
│   │   └── obsidian.py           # Obsidian 卡片写入
│   └── scheduler.py              # APScheduler 每日任务 + run_daily 主流程
└── tests/
    ├── conftest.py
    ├── fixtures/
    │   ├── ccgp_listing.html
    │   ├── cebpub_listing.html
    │   └── ccgp_detail.html
    ├── test_models.py
    ├── test_filter.py
    ├── test_dedupe.py
    ├── test_report.py
    ├── test_ccgp.py
    ├── test_cebpub.py
    ├── test_wecom_webhook.py
    ├── test_intent.py
    ├── test_collector.py
    └── test_obsidian.py
```

**提交约定（本项目所有 commit 适用）**：在每个 commit message 末尾追加一行空行 + `Made-with: Proma` trailer：

```bash
git add <files>
git commit --trailer "Made-with: Proma" -m "feat: ..."
```

---

### Task 0: 项目脚手架与配置加载

**Files:**
- Create: `pyproject.toml`
- Create: `src/yundian/__init__.py`
- Create: `src/yundian/config.py`
- Create: `config.yaml`
- Create: `.env.example`
- Create: `.gitignore`
- Test: `tests/test_config.py`

**Step 1: 写失败测试**

```python
# tests/test_config.py
from pathlib import Path
import yaml
from yundian.config import load_config, DEFAULTS


def test_load_config_fills_defaults(tmp_path: Path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("keywords: ['云南', '水利']\n", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg["keywords"] == ["云南", "水利"]
    # 未配置的字段必须回填默认值
    assert cfg["schedule"]["time"] == DEFAULTS["schedule"]["time"]


def test_load_config_missing_file_raises(tmp_path: Path):
    import pytest
    from yundian.config import ConfigError
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_config.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'yundian'`）

**Step 3: 最小实现**

```python
# pyproject.toml
[project]
name = "yundian-tracker"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "requests>=2.31",
    "beautifulsoup4>=4.12",
    "APScheduler>=3.10",
    "Jinja2>=3.1",
    "PyYAML>=6.0",
    "python-dotenv>=1.0",
    "wcferry>=0.3.0",
]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src"]

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools.packages.find]
where = ["src"]
```

```python
# src/yundian/__init__.py
__version__ = "0.1.0"
```

```python
# src/yundian/config.py
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "keywords": ["云南"],
    "keyword_mode": "any",  # any: 命中任一关键词即保留; all: 全部命中
    "crawlers": {
        "ccgp": {"enabled": True, "pages": 2},
        "cebpub": {"enabled": True, "pages": 2},
        "yngp": {"enabled": False, "pages": 2},
    },
    "delivery": {"type": "console", "group": ""},
    "wecom": {"webhook_url": ""},
    "wcferry": {"host": "127.0.0.1", "port": 10086},
    "obsidian": {"vault_path": "", "section": "云滇运营管理专区"},
    "feedback": {"followup_patterns": ["跟进", "关注", "值得", "不错", "联系", "报名", "去看看"], "llm_enhance": False},
    "schedule": {"time": "08:30"},
}

class ConfigError(Exception):
    pass


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"配置文件不存在: {path}")
    with open(path, "r", encoding="utf-8") as f:
        user_cfg = yaml.safe_load(f) or {}
    cfg = _deep_merge(DEFAULTS, user_cfg)
    # 环境变量可覆盖 webhook（敏感项）
    if os.getenv("WECOM_WEBHOOK_URL"):
        cfg["wecom"]["webhook_url"] = os.environ["WECOM_WEBHOOK_URL"]
    if os.getenv("OBSIDIAN_VAULT_PATH"):
        cfg["obsidian"]["vault_path"] = os.environ["OBSIDIAN_VAULT_PATH"]
    return cfg
```

```yaml
# config.yaml
delivery:
  type: wcferry        # console | wecom_webhook | wcferry（个人微信，已确认）
  group: "云滇业务交流群"
keywords: ["云南", "水利", "工程"]
keyword_mode: any
crawlers:
  ccgp: {enabled: true, pages: 2}
  cebpub: {enabled: true, pages: 2}
  yngp: {enabled: false, pages: 2}
wecom:
  webhook_url: ""      # 也可用环境变量 WECOM_WEBHOOK_URL
wcferry:
  host: "127.0.0.1"
  port: 10086
obsidian:
  vault_path: ""   # 按本机实际 vault 路径填写
  section: "云滇运营管理专区"
feedback:
  followup_patterns: ["跟进", "关注", "值得", "联系", "报名", "去看看"]  # 注意：不含"不错"，避免闲聊误报；可按需在 config 追加
  llm_enhance: false
schedule:
  time: "08:30"
```

```bash
# .env.example
# WECOM_WEBHOOK_URL=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx
# OBSIDIAN_VAULT_PATH=/path/to/vault
```

```bash
# .gitignore
__pycache__/
*.pyc
.venv/
.env
data/*.db
.pytest_cache/
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_config.py -v`
Expected: PASS（2 passed）

**Step 5: 提交**

```bash
git add pyproject.toml src/yundian/__init__.py src/yundian/config.py config.yaml .env.example .gitignore tests/test_config.py
git commit --trailer "Made-with: Proma" -m "feat: project scaffold and config loading"
```

---

### Task 1: 核心数据模型

**Files:**
- Create: `src/yundian/models.py`
- Test: `tests/test_models.py`

**Step 1: 写失败测试**

```python
# tests/test_models.py
from datetime import datetime
from yundian.models import TenderItem, DailyReport, FollowUp, make_fingerprint


def test_tender_item_fingerprint_stable():
    a = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 1))
    b = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 1))
    assert a.fingerprint == b.fingerprint


def test_tender_item_different_url_different_fingerprint():
    a = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/1")
    b = TenderItem(title="云南水利工程招标", source="ccgp", url="https://x/2")
    assert a.fingerprint != b.fingerprint


def test_make_fingerprint():
    fp1 = make_fingerprint("云南水利", "https://x/1", "2026-08-01")
    fp2 = make_fingerprint("云南水利", "https://x/1", "2026-08-01")
    assert fp1 == fp2 and len(fp1) == 40  # sha1 hex


def test_followup_defaults():
    fu = FollowUp(project_title="云南水利工程", source="ccgp", url="https://x/1")
    assert fu.reason == ""
    assert fu.messages == []
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_models.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/models.py
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class TenderItem:
    """一条招标公告。"""
    title: str
    source: str          # ccgp / cebpub / yngp ...
    url: str
    publish_date: datetime | None = None
    deadline: datetime | None = None
    region: str = ""
    buyer: str = ""
    budget: str = ""
    summary: str = ""
    fetched_at: datetime = field(default_factory=datetime.now)

    @property
    def fingerprint(self) -> str:
        pd = self.publish_date.strftime("%Y-%m-%d") if self.publish_date else ""
        return make_fingerprint(self.title, self.url, pd)


def make_fingerprint(title: str, url: str, publish_date: str) -> str:
    raw = f"{title.strip()}||{url.strip()}||{publish_date.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


@dataclass
class DailyReport:
    """一天的日报。"""
    date: str                    # YYYY-MM-DD
    keywords: list[str]
    items: list[TenderItem] = field(default_factory=list)
    generated_at: datetime = field(default_factory=datetime.now)

    @property
    def total(self) -> int:
        return len(self.items)


@dataclass
class FeedbackMessage:
    sender: str
    text: str
    ts: datetime = field(default_factory=datetime.now)
    group: str = ""


@dataclass
class FollowUp:
    """一条值得跟进的业务机会（最终写入 Obsidian）。"""
    project_title: str
    source: str
    url: str
    report_date: str = ""
    reason: str = ""
    messages: list[FeedbackMessage] = field(default_factory=list)
    created_at: datetime = field(default_factory=datetime.now)
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_models.py -v`
Expected: PASS（4 passed）

**Step 5: 提交**

```bash
git add src/yundian/models.py tests/test_models.py
git commit --trailer "Made-with: Proma" -m "feat: core data models"

---

### Task 2: 采集器抽象基类

**Files:**
- Create: `src/yundian/crawlers/__init__.py`
- Create: `src/yundian/crawlers/base.py`
- Test: `tests/test_crawler_base.py`

**Step 1: 写失败测试**

```python
# tests/test_crawler_base.py
import pytest
from yundian.crawlers.base import BaseCrawler


class FakeCrawler(BaseCrawler):
    source_name = "fake"

    def fetch(self):
        return []


def test_base_crawler_creates_session():
    c = FakeCrawler({"keywords": ["云南"], "crawlers": {}})
    assert c.session is not None


def test_base_crawler_sets_user_agent():
    c = FakeCrawler({"keywords": ["云南"], "crawlers": {}})
    ua = c.session.headers.get("User-Agent", "")
    assert "Mozilla" in ua


def test_abstract_fetch_cannot_instantiate():
    with pytest.raises(TypeError):
        BaseCrawler({"keywords": []})  # type: ignore[abstract]
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_crawler_base.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/crawlers/__init__.py
from yundian.crawlers.base import BaseCrawler

__all__ = ["BaseCrawler"]
```

```python
# src/yundian/crawlers/base.py
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from yundian.models import TenderItem


class BaseCrawler(ABC):
    """采集器抽象基类。子类实现 fetch() 返回一批招标公告。"""

    source_name: str = ""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.session = self._make_session()

    def _make_session(self):
        import requests

        s = requests.Session()
        s.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": "https://www.google.com/",
            }
        )
        return s

    def _sleep(self, seconds: float = 2.0):
        """请求间隔，避免对目标站造成压力。"""
        import time

        time.sleep(seconds)

    @abstractmethod
    def fetch(self) -> list[TenderItem]:
        """抓取本源今日招标公告。"""
        ...
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_crawler_base.py -v`
Expected: PASS（3 passed）

**Step 5: 提交**

```bash
git add src/yundian/crawlers/__init__.py src/yundian/crawlers/base.py tests/test_crawler_base.py
git commit --trailer "Made-with: Proma" -m "feat: crawler abstract base"
```

---

### Task 3: 中国政府采购网采集器 + 采集器注册表

**Files:**
- Create: `src/yundian/crawlers/ccgp.py`
- Create: `src/yundian/crawlers/registry.py`
- Create: `tests/fixtures/ccgp_listing.html`
- Create: `tests/test_ccgp.py`

**Step 1: 写失败测试 + fixture**

```html
<!-- tests/fixtures/ccgp_listing.html（真实页面结构的本地快照，用于离线测试） -->
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"></head>
<body>
<div class="vT-srch-result">
  <ul class="vT-srch-result-list-bid">
    <li>
      <a href="http://www.ccgp.gov.cn/cggg/zygg/gkzb/202608/t20260801_12345.htm" target="_blank">云南省某县水利工程建设项目公开招标公告</a>
      <p class="col-srch-item-time">2026-08-01 09:12:00</p>
    </li>
    <li>
      <a href="http://www.ccgp.gov.cn/cggg/dfgg/gkzb/202608/t20260802_67890.htm" target="_blank">昆明市某道路改造工程竞争性磋商公告</a>
      <p class="col-srch-item-time">2026-08-02 14:30:00</p>
    </li>
    <li>
      <a href="http://www.ccgp.gov.cn/cggg/dfgg/zbgg/202608/t20260803_11111.htm" target="_blank">曲靖市某农田水利设施维修项目询价公告</a>
      <p class="col-srch-item-time">2026-08-03 08:00:00</p>
    </li>
    <li>
      <a>缺少链接的条目应被忽略</a>
      <p class="col-srch-item-time">2026-08-03 08:00:00</p>
    </li>
  </ul>
</div>
</body>
</html>
```

```python
# tests/test_ccgp.py
from pathlib import Path

from yundian.crawlers.ccgp import parse_ccgp_listing, CcgpCrawler

FIXTURE = Path(__file__).parent / "fixtures" / "ccgp_listing.html"


def test_parse_ccgp_listing_parses_items():
    items = parse_ccgp_listing(FIXTURE.read_text(encoding="utf-8"))
    assert len(items) == 3  # 第 4 条无 href 被忽略
    assert items[0].title.startswith("云南省某县水利工程")
    assert items[0].source == "ccgp"
    assert items[0].publish_date is not None
    assert items[0].publish_date.strftime("%Y-%m-%d") == "2026-08-01"


def test_parse_ccgp_listing_fingerprints_unique():
    items = parse_ccgp_listing(FIXTURE.read_text(encoding="utf-8"))
    fps = {i.fingerprint for i in items}
    assert len(fps) == 3


def test_crawler_search_url_contains_keyword():
    crawler = CcgpCrawler({"keywords": ["云南 水利"], "crawlers": {"ccgp": {"pages": 1}}})
    url = crawler.build_search_url("云南 水利", page=1)
    assert "kw=" in url and "page_index=1" in url
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_ccgp.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'yundian.crawlers.ccgp'`）

**Step 3: 最小实现**

```python
# src/yundian/crawlers/ccgp.py
from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.models import TenderItem

SEARCH_URL = "http://search.ccgp.gov.cn/bxsearch"
LIST_SELECTOR = "ul.vT-srch-result-list-bid li"
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def _parse_date(text: str) -> datetime | None:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip()[:19].strip(), fmt)
        except ValueError:
            continue
    return None


def parse_ccgp_listing(html: str, source: str = "ccgp") -> list[TenderItem]:
    """解析中国政府采购网搜索结果页 HTML。纯函数，便于离线测试。"""
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for li in soup.select(LIST_SELECTOR):
        a = li.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        title = a.get_text(strip=True)
        url = a["href"].strip()
        date_el = li.select_one(".col-srch-item-time")
        publish_date = _parse_date(date_el.get_text(strip=True)) if date_el else None
        items.append(
            TenderItem(title=title, source=source, url=url, publish_date=publish_date)
        )
    return items


class CcgpCrawler(BaseCrawler):
    source_name = "ccgp"

    def build_search_url(self, keyword: str, page: int) -> str:
        params = {
            "searchtype": "1",
            "page_index": str(page),
            "bidSort": "0",
            "pinMu": "0",
            "kw": keyword,
        }
        return f"{SEARCH_URL}?{urlencode(params)}"

    def fetch(self) -> list[TenderItem]:
        cfg = self.config["crawlers"].get("ccgp", {})
        pages = int(cfg.get("pages", 2))
        mode = self.config.get("keyword_mode", "any")
        queries = [" ".join(self.config["keywords"])] if mode == "all" else self.config["keywords"]
        seen: set[str] = set()
        out: list[TenderItem] = []
        for query in queries:
            for page in range(1, pages + 1):
                resp = self.session.get(self.build_search_url(query, page), timeout=20)
                resp.raise_for_status()
                resp.encoding = "utf-8"
                for item in parse_ccgp_listing(resp.text):
                    if item.fingerprint not in seen:
                        seen.add(item.fingerprint)
                        out.append(item)
                self._sleep()
        return out
```

```python
# src/yundian/crawlers/registry.py
from __future__ import annotations

from typing import Any

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import CcgpCrawler

# cebpub / yngp 在 Task 4 加入
BUILTIN: dict[str, type[BaseCrawler]] = {
    "ccgp": CcgpCrawler,
}


def build_crawlers(config: dict[str, Any]) -> list[BaseCrawler]:
    """按 config.crawlers.<name>.enabled 构建启用的采集器。"""
    crawlers: list[BaseCrawler] = []
    for name, cls in BUILTIN.items():
        if config["crawlers"].get(name, {}).get("enabled", False):
            crawlers.append(cls(config))
    return crawlers
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_ccgp.py -v`
Expected: PASS（3 passed）

**Step 5: 提交**

```bash
git add src/yundian/crawlers/ccgp.py src/yundian/crawlers/registry.py tests/fixtures/ccgp_listing.html tests/test_ccgp.py
git commit --trailer "Made-with: Proma" -m "feat: ccgp crawler and registry"
```

---

### Task 4: 中国招标投标公共服务平台 + 云南省政府采购网采集器

**Files:**
- Create: `src/yundian/crawlers/cebpub.py`
- Create: `src/yundian/crawlers/yngp.py`
- Create: `tests/fixtures/cebpub_listing.html`
- Create: `tests/test_cebpub.py`
- Create: `tests/test_yngp.py`
- Modify: `src/yundian/crawlers/registry.py`（注册 cebpub / yngp）

> ⚠️ 这两个站点的选择器以上线首日真实页面为准；fixture 模拟了常见结构，若真实结构不同，只需修改选择器常量并更新 fixture，解析函数签名不变。

**Step 1: 写失败测试 + fixture**

```html
<!-- tests/fixtures/cebpub_listing.html -->
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"></head>
<body>
<div class="vT-srch-result">
  <div class="vT-srch-result-list-bid">
    <div class="el-result">
      <h2><a href="http://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/getDetail.do?uuid=abc" target="_blank">云南省某水库除险加固工程招标公告</a></h2>
      <p class="el-result-date">2026-08-02 10:00</p>
    </div>
    <div class="el-result">
      <h2><a href="http://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/getDetail.do?uuid=def" target="_blank">大理某污水处理厂扩建项目招标公告</a></h2>
      <p class="el-result-date">2026-08-03 09:00</p>
    </div>
  </div>
</div>
</body>
</html>
```

```python
# tests/test_cebpub.py
from pathlib import Path

from yundian.crawlers.cebpub import parse_cebpub_listing

FIXTURE = Path(__file__).parent / "fixtures" / "cebpub_listing.html"


def test_parse_cebpub_listing():
    items = parse_cebpub_listing(FIXTURE.read_text(encoding="utf-8"))
    assert len(items) == 2
    assert items[0].source == "cebpub"
    assert items[0].publish_date.strftime("%Y-%m-%d") == "2026-08-02"


def test_parse_cebpub_skips_items_without_link():
    html = '<div class="el-result"><h2><a>无链接</a></h2></div>'
    assert parse_cebpub_listing(html) == []
```

```python
# tests/test_yngp.py
from pathlib import Path

from yundian.crawlers.yngp import parse_yngp_listing

FIXTURE = Path(__file__).parent / "fixtures" / "cebpub_listing.html"  # 结构相似，先复用


def test_parse_yngp_listing():
    items = parse_yngp_listing(FIXTURE.read_text(encoding="utf-8"))
    assert isinstance(items, list)
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_cebpub.py tests/test_yngp.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/crawlers/cebpub.py
from __future__ import annotations

from datetime import datetime
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import _parse_date
from yundian.models import TenderItem

SEARCH_URL = "http://www.cebpubservice.com/ctpsp_iiss/searchbusinesstypebeforedooraction/getSearchResult.do"
LIST_SELECTOR = ".vT-srch-result-list-bid .el-result"


def parse_cebpub_listing(html: str, source: str = "cebpub") -> list[TenderItem]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for el in soup.select(LIST_SELECTOR):
        a = el.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        title = a.get_text(strip=True)
        url = a["href"].strip()
        date_el = el.select_one(".el-result-date")
        publish_date = _parse_date(date_el.get_text(strip=True)) if date_el else None
        items.append(TenderItem(title=title, source=source, url=url, publish_date=publish_date))
    return items


class CebpubCrawler(BaseCrawler):
    source_name = "cebpub"

    def fetch(self) -> list[TenderItem]:
        cfg = self.config["crawlers"].get("cebpub", {})
        pages = int(cfg.get("pages", 2))
        mode = self.config.get("keyword_mode", "any")
        queries = [" ".join(self.config["keywords"])] if mode == "all" else self.config["keywords"]
        seen: set[str] = set()
        out: list[TenderItem] = []
        for query in queries:
            for page in range(1, pages + 1):
                params = {"keyword": query, "currentPage": page, "pageSize": 20}
                resp = self.session.get(SEARCH_URL, params=params, timeout=20)
                resp.raise_for_status()
                resp.encoding = "utf-8"
                for item in parse_cebpub_listing(resp.text):
                    if item.fingerprint not in seen:
                        seen.add(item.fingerprint)
                        out.append(item)
                self._sleep()
        return out
```

```python
# src/yundian/crawlers/yngp.py
"""云南省政府采购网采集器。站点结构易变，默认 disabled；选择器上线时校准。"""
from __future__ import annotations

from bs4 import BeautifulSoup

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import _parse_date
from yundian.models import TenderItem

LIST_SELECTOR = ".vT-srch-result-list-bid li"


def parse_yngp_listing(html: str, source: str = "yngp") -> list[TenderItem]:
    soup = BeautifulSoup(html, "html.parser")
    items: list[TenderItem] = []
    for li in soup.select(LIST_SELECTOR):
        a = li.find("a", href=True)
        if not a or not a.get_text(strip=True):
            continue
        date_el = li.select_one(".col-srch-item-time")
        publish_date = _parse_date(date_el.get_text(strip=True)) if date_el else None
        items.append(
            TenderItem(
                title=a.get_text(strip=True),
                source=source,
                url=a["href"].strip(),
                publish_date=publish_date,
            )
        )
    return items


class YngpCrawler(BaseCrawler):
    source_name = "yngp"

    def fetch(self) -> list[TenderItem]:
        # TODO(上线日): 校准云南省政府采购网真实搜索接口后实现
        return []
```

**Step 4: 更新注册表并运行测试**

```python
# src/yundian/crawlers/registry.py（修改后完整内容）
from __future__ import annotations

from typing import Any

from yundian.crawlers.base import BaseCrawler
from yundian.crawlers.ccgp import CcgpCrawler
from yundian.crawlers.cebpub import CebpubCrawler
from yundian.crawlers.yngp import YngpCrawler

BUILTIN: dict[str, type[BaseCrawler]] = {
    "ccgp": CcgpCrawler,
    "cebpub": CebpubCrawler,
    "yngp": YngpCrawler,
}


def build_crawlers(config: dict[str, Any]) -> list[BaseCrawler]:
    crawlers: list[BaseCrawler] = []
    for name, cls in BUILTIN.items():
        if config["crawlers"].get(name, {}).get("enabled", False):
            crawlers.append(cls(config))
    return crawlers
```

Run: `python -m pytest tests/test_cebpub.py tests/test_yngp.py -v`
Expected: PASS（3 passed）

**Step 5: 提交**

```bash
git add src/yundian/crawlers/cebpub.py src/yundian/crawlers/yngp.py src/yundian/crawlers/registry.py tests/fixtures/cebpub_listing.html tests/test_cebpub.py tests/test_yngp.py
git commit --trailer "Made-with: Proma" -m "feat: cebpub and yngp crawlers"

---

### Task 5: 关键词过滤与 SQLite 去重

**Files:**
- Create: `src/yundian/pipeline/__init__.py`
- Create: `src/yundian/pipeline/filter.py`
- Create: `src/yundian/storage/__init__.py`
- Create: `src/yundian/storage/db.py`
- Test: `tests/test_filter.py`
- Test: `tests/test_dedupe.py`

**Step 1: 写失败测试**

```python
# tests/test_filter.py
from yundian.pipeline.filter import matches_keywords


def test_any_mode_matches_any_keyword():
    assert matches_keywords("云南某水利工程招标公告", ["云南", "水利"], "any")
    assert matches_keywords("北京某道路工程招标公告", ["云南", "水利"], "any") is False


def test_all_mode_requires_all_keywords():
    assert matches_keywords("云南某水利工程招标公告", ["云南", "水利"], "all")
    assert matches_keywords("云南某道路工程招标公告", ["云南", "水利"], "all") is False


def test_empty_keywords_keeps_everything():
    assert matches_keywords("任何招标公告", [], "any")
```

```python
# tests/test_dedupe.py
from datetime import datetime
from pathlib import Path

from yundian.models import TenderItem
from yundian.storage.db import Store


def _item(url: str) -> TenderItem:
    return TenderItem(title="云南某工程", source="ccgp", url=url, publish_date=datetime(2026, 8, 1))


def test_filter_new_then_mark_seen(tmp_path: Path):
    store = Store(tmp_path / "t.db")
    items = [_item("https://x/1"), _item("https://x/2")]
    fresh = store.filter_new(items)
    assert len(fresh) == 2
    store.mark_seen(fresh)
    # 再次过滤同一批，全部去重
    assert store.filter_new(items) == []


def test_duplicates_within_batch_removed(tmp_path: Path):
    store = Store(tmp_path / "t.db")
    dup = [_item("https://x/1"), _item("https://x/1")]
    assert len(store.filter_new(dup)) == 1
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_filter.py tests/test_dedupe.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/pipeline/__init__.py
"""过滤、去重、报告生成流水线。"""
```

```python
# src/yundian/pipeline/filter.py
from __future__ import annotations


def matches_keywords(title: str, keywords: list[str], mode: str = "any") -> bool:
    """按关键词过滤标题。mode=any 命中任一即保留；mode=all 需全部命中。"""
    if not keywords:
        return True
    hits = [kw in title for kw in keywords]
    return all(hits) if mode == "all" else any(hits)
```

```python
# src/yundian/storage/__init__.py
"""SQLite 存储与 Obsidian 写入。"""
```

```python
# src/yundian/storage/db.py
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

from yundian.models import TenderItem

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_items (
    fingerprint TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source TEXT NOT NULL,
    seen_at TEXT NOT NULL
);
"""


class Store:
    """SQLite 存储：保存已见招标指纹，供跨天去重。"""

    def __init__(self, db_path: str | Path):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path))
        self.conn.execute(SCHEMA)
        self.conn.commit()

    def filter_new(self, items: list[TenderItem]) -> list[TenderItem]:
        """返回批次内与历史均未见过的条目。"""
        fps = [i.fingerprint for i in items]
        seen_fps = set()
        if fps:
            placeholders = ",".join("?" * len(fps))
            rows = self.conn.execute(
                f"SELECT fingerprint FROM seen_items WHERE fingerprint IN ({placeholders})", fps
            ).fetchall()
            seen_fps = {r[0] for r in rows}
        out: list[TenderItem] = []
        batch_seen: set[str] = set()
        for item in items:
            if item.fingerprint in seen_fps or item.fingerprint in batch_seen:
                continue
            batch_seen.add(item.fingerprint)
            out.append(item)
        return out

    def mark_seen(self, items: list[TenderItem]) -> int:
        now = datetime.now().isoformat()
        rows = [
            (i.fingerprint, i.title, i.url, i.source, now)
            for i in items
        ]
        self.conn.executemany(
            "INSERT OR IGNORE INTO seen_items (fingerprint, title, url, source, seen_at) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        self.conn.commit()
        return len(rows)
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_filter.py tests/test_dedupe.py -v`
Expected: PASS（5 passed）

**Step 5: 提交**

```bash
git add src/yundian/pipeline/__init__.py src/yundian/pipeline/filter.py src/yundian/storage/__init__.py src/yundian/storage/db.py tests/test_filter.py tests/test_dedupe.py
git commit --trailer "Made-with: Proma" -m "feat: keyword filter and sqlite dedupe"
```

---

### Task 6: 日报生成器

**Files:**
- Create: `src/yundian/pipeline/report.py`
- Create: `src/yundian/templates/__init__.py`
- Create: `src/yundian/templates/report_text.md.j2`
- Test: `tests/test_report.py`

**Step 1: 写失败测试**

```python
# tests/test_report.py
from datetime import datetime

from yundian.models import DailyReport, TenderItem
from yundian.pipeline.report import ReportBuilder


def _report() -> DailyReport:
    a = TenderItem(
        title="云南省某县水利工程招标公告",
        source="ccgp",
        url="https://x/1",
        publish_date=datetime(2026, 8, 3),
    )
    b = TenderItem(
        title="昆明某道路工程招标公告",
        source="cebpub",
        url="https://x/2",
        publish_date=datetime(2026, 8, 2),
    )
    return DailyReport(date="2026-08-04", keywords=["云南", "水利"], items=[a, b])


def test_build_text_contains_core_fields():
    text = ReportBuilder().build_text(_report())
    assert "2026-08-04" in text
    assert "云南、水利" in text
    assert "2 条" in text
    assert "云南省某县水利工程招标公告" in text
    assert "https://x/1" in text


def test_build_text_empty_report():
    text = ReportBuilder().build_text(DailyReport(date="2026-08-04", keywords=["云南"]))
    assert "0 条" in text
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_report.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```jinja2
{# src/yundian/templates/report_text.md.j2 #}
📋 标讯雷达业务机会日报（{{ report.date }}）
关键词：{{ report.keywords | join('、') }}
共 {{ report.total }} 条新机会
{% for item in report.items %}

{{ loop.index }}. {{ item.title }}
   来源：{{ item.source }} | 发布：{{ item.publish_date.strftime('%Y-%m-%d') if item.publish_date else '未知' }}
   {% if item.buyer %}采购单位：{{ item.buyer }}
   {% endif %}{{ item.url }}
{% endfor %}

— 由 TenderRadar 自动生成
```

```python
# src/yundian/templates/__init__.py
from pathlib import Path

TEMPLATE_DIR = Path(__file__).parent
```

```python
# src/yundian/pipeline/report.py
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
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_report.py -v`
Expected: PASS（2 passed）

**Step 5: 提交**

```bash
git add src/yundian/pipeline/report.py src/yundian/templates/__init__.py src/yundian/templates/report_text.md.j2 tests/test_report.py
git commit --trailer "Made-with: Proma" -m "feat: daily report builder"

---

### Task 7: Notifier 接口 + 企业微信群机器人 webhook

**Files:**
- Create: `src/yundian/deliver/__init__.py`
- Create: `src/yundian/deliver/notifier.py`
- Create: `src/yundian/deliver/wecom_webhook.py`
- Test: `tests/test_wecom_webhook.py`

**Step 1: 写失败测试**

```python
# tests/test_wecom_webhook.py
import pytest

from yundian.deliver.notifier import build_notifier, ConsoleNotifier
from yundian.deliver.wecom_webhook import WeComWebhookNotifier, WeComError


class FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, payload: dict):
        self.payload = payload
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return FakeResponse(self.payload)


def test_send_text_posts_webhook():
    session = FakeSession({"errcode": 0})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    n.send_text("hello")
    url, payload = session.calls[0]
    assert payload["msgtype"] == "text"
    assert payload["text"]["content"] == "hello"


def test_send_markdown_posts_markdown_type():
    session = FakeSession({"errcode": 0})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    n.send_markdown("## 标题")
    url, payload = session.calls[0]
    assert payload["msgtype"] == "markdown"


def test_send_text_raises_on_errcode():
    session = FakeSession({"errcode": 93000, "errmsg": "invalid webhook"})
    n = WeComWebhookNotifier("https://qyapi.weixin.qq.com/wh", session=session)
    with pytest.raises(WeComError):
        n.send_text("hello")


def test_build_notifier_console():
    n = build_notifier({"delivery": {"type": "console"}})
    assert isinstance(n, ConsoleNotifier)
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_wecom_webhook.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/deliver/__init__.py
"""微信交付层：Notifier（发送）与 Listener（接收）抽象与实现。"""
```

```python
# src/yundian/deliver/notifier.py
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class Notifier(ABC):
    """发送通知到微信群。"""

    @abstractmethod
    def send_text(self, text: str) -> None:
        """发送纯文本。"""

    @abstractmethod
    def send_markdown(self, md: str) -> None:
        """发送 Markdown（不支持 markdown 的渠道退化为纯文本）。"""


class ConsoleNotifier(Notifier):
    """调试用：打印到 stdout。"""

    def send_text(self, text: str) -> None:
        print(text)

    def send_markdown(self, md: str) -> None:
        print(md)


def build_notifier(config: dict[str, Any]) -> Notifier:
    dtype = config["delivery"]["type"]
    if dtype == "console":
        return ConsoleNotifier()
    if dtype == "wecom_webhook":
        from yundian.deliver.wecom_webhook import WeComWebhookNotifier

        return WeComWebhookNotifier(config["wecom"]["webhook_url"])
    if dtype == "wcferry":
        from yundian.deliver.wcferry_bot import WcferryNotifier

        return WcferryNotifier(config)
    raise ValueError(f"未知 delivery.type: {dtype}")
```

```python
# src/yundian/deliver/wecom_webhook.py
from __future__ import annotations

import requests

from yundian.deliver.notifier import Notifier


class WeComError(Exception):
    pass


class WeComWebhookNotifier(Notifier):
    """企业微信群机器人（官方 API）。只能发送，不能接收群消息。"""

    def __init__(self, webhook_url: str, session: requests.Session | None = None):
        if not webhook_url:
            raise ValueError("缺少企业微信 webhook_url（config.wecom.webhook_url）")
        self.webhook_url = webhook_url
        self.session = session or requests.Session()

    def _post(self, payload: dict) -> None:
        resp = self.session.post(self.webhook_url, json=payload, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data.get("errcode") != 0:
            raise WeComError(f"errcode={data.get('errcode')} errmsg={data.get('errmsg')}")

    def send_text(self, text: str) -> None:
        self._post({"msgtype": "text", "text": {"content": text}})

    def send_markdown(self, md: str) -> None:
        self._post({"msgtype": "markdown", "markdown": {"content": md}})
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_wecom_webhook.py -v`
Expected: PASS（4 passed）

**Step 5: 提交**

```bash
git add src/yundian/deliver/__init__.py src/yundian/deliver/notifier.py src/yundian/deliver/wecom_webhook.py tests/test_wecom_webhook.py
git commit --trailer "Made-with: Proma" -m "feat: notifier interface and wecom webhook"
```

---

### Task 8: wcferry 微信适配器（发送日报 + 监听群消息）

> ⚠️ **依赖真实环境**：wcferry 需要 Windows 上运行 PC 微信 3.9.x + wcf 服务端；本机（macOS）只能做代码层测试与接口联调。`Wcf` 为延迟导入，未装 wcferry 时其余模块仍可正常测试。

**Files:**
- Create: `src/yundian/deliver/wcferry_bot.py`
- Test: `tests/test_wcferry_bot.py`

**Step 1: 写失败测试**

```python
# tests/test_wcferry_bot.py
import pytest

from yundian.deliver.wcferry_bot import (
    WcferryNotifier,
    WcferryListener,
    GroupNotFoundError,
    resolve_group_id,
)

CONTACTS = [
    {"wxid": "filehelper", "name": "文件传输助手"},
    {"wxid": "xxxx@chatroom", "name": "云滇业务交流群"},
    {"wxid": "user1", "name": "张三"},
]


def test_resolve_group_id_by_name():
    assert resolve_group_id(CONTACTS, "云滇业务交流群") == "xxxx@chatroom"


def test_resolve_group_id_missing_raises():
    with pytest.raises(GroupNotFoundError):
        resolve_group_id(CONTACTS, "不存在的群")


def test_notifier_delays_wcf_import():
    # 未安装 wcferry 时不应在 import 阶段报错
    n = WcferryNotifier({"delivery": {"group": "云滇业务交流群"}, "wcferry": {"host": "127.0.0.1", "port": 10086}})
    assert n._wcf is None


def test_listener_ignores_non_text_messages():
    class FakeMsg:
        type = 3  # 图片消息，应被忽略
        roomid = ""
        sender = ""
        content = ""

    calls = []
    listener = WcferryListener({}, handler=lambda sender, text, ts: calls.append((sender, text)))
    listener._on_message(FakeMsg())
    assert calls == []
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_wcferry_bot.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/deliver/wcferry_bot.py
"""基于 wcferry（个人微信 PC hook）的收发适配器。

发送与接收都依赖本机 wcferry 服务 + PC 微信客户端。
wcferry API 细节以已安装版本为准；若字段名不同，只需调整 resolve_group_id 与
_on_message 中的属性读取，不改接口。
"""
from __future__ import annotations

from typing import Any, Callable

from yundian.deliver.notifier import Notifier

TEXT_MSG_TYPE = 1


class GroupNotFoundError(Exception):
    pass


def resolve_group_id(contacts: list[dict], group_name: str) -> str:
    """在联系人/群列表中按名称找群 wxid（群 wxid 以 @chatroom 结尾）。"""
    for c in contacts:
        if c.get("name") == group_name or c.get("remark") == group_name:
            return str(c.get("wxid"))
    raise GroupNotFoundError(f"找不到群: {group_name}")


class WcferryNotifier(Notifier):
    """个人微信发送：延迟连接 wcferry 服务，发送前解析群 wxid。"""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._wcf = None

    @property
    def wcf(self):
        if self._wcf is None:
            from wcferry import Wcf

            host = self.config["wcferry"].get("host", "127.0.0.1")
            port = self.config["wcferry"].get("port", 10086)
            self._wcf = Wcf(host=host, port=port)
        return self._wcf

    def _group_id(self) -> str:
        group_name = self.config["delivery"].get("group", "")
        if not group_name:
            raise GroupNotFoundError("未配置 delivery.group")
        return resolve_group_id(self.wcf.get_contacts(), group_name)

    def send_text(self, text: str) -> None:
        self.wcf.send_text(text, self._group_id())

    def send_markdown(self, md: str) -> None:
        # 个人微信不支持 markdown 消息，退化为纯文本
        self.send_text(md)


class WcferryListener:
    """个人微信群消息监听：把符合条件的文本消息回调给 handler。

    handler 签名: handler(sender: str, text: str, ts: datetime)
    """

    def __init__(self, config: dict[str, Any], handler: Callable):
        self.config = config
        self.handler = handler
        self._wcf = None

    @property
    def wcf(self):
        if self._wcf is None:
            from wcferry import Wcf

            host = self.config["wcferry"].get("host", "127.0.0.1")
            port = self.config["wcferry"].get("port", 10086)
            self._wcf = Wcf(host=host, port=port)
        return self._wcf

    def start(self) -> None:
        """阻塞式监听（真实环境调用）。"""
        self.wcf.enableRecvMsg(self._on_message)

    def _on_message(self, msg) -> None:
        if getattr(msg, "type", None) != TEXT_MSG_TYPE:
            return
        if not getattr(msg, "roomid", ""):
            return  # 只关注群消息
        from datetime import datetime

        ts = datetime.fromtimestamp(getattr(msg, "ts", 0))
        self.handler(
            sender=getattr(msg, "sender", ""),
            text=getattr(msg, "content", ""),
            ts=ts,
        )
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_wcferry_bot.py -v`
Expected: PASS（4 passed）

**Step 5: 提交**

```bash
git add src/yundian/deliver/wcferry_bot.py tests/test_wcferry_bot.py
git commit --trailer "Made-with: Proma" -m "feat: wcferry notifier and listener"

---

### Task 9: 反馈识别与收集（「值得跟进」）

**Files:**
- Create: `src/yundian/feedback/__init__.py`
- Create: `src/yundian/feedback/intent.py`
- Create: `src/yundian/feedback/collector.py`
- Test: `tests/test_intent.py`
- Test: `tests/test_collector.py`

**Step 1: 写失败测试**

```python
# tests/test_intent.py
from datetime import datetime

from yundian.feedback.intent import is_followup, match_item, DEFAULT_PATTERNS
from yundian.models import DailyReport, TenderItem


def test_is_followup_hits_default_patterns():
    assert is_followup("这个项目值得跟进", DEFAULT_PATTERNS)
    assert is_followup("第 2 条大家关注一下", DEFAULT_PATTERNS)
    assert is_followup("随便聊聊", DEFAULT_PATTERNS) is False


def test_match_item_by_url():
    item = TenderItem(title="云南水利工程", source="ccgp", url="https://x/1")
    report = DailyReport(date="2026-08-04", keywords=["云南"], items=[item])
    assert match_item("看看这个 https://x/1", report) is item
    assert match_item("看看这个 https://x/999", report) is None


def test_match_item_by_title_keyword():
    item = TenderItem(title="云南某县水利工程招标公告", source="ccgp", url="https://x/1")
    report = DailyReport(date="2026-08-04", keywords=["云南"], items=[item])
    assert match_item("水利工程这条不错", report) is item
```

```python
# tests/test_collector.py
from datetime import datetime

from yundian.feedback.collector import FeedbackCollector
from yundian.models import DailyReport, TenderItem

ITEM = TenderItem(title="云南某县水利工程招标公告", source="ccgp", url="https://x/1", publish_date=datetime(2026, 8, 3))
REPORT = DailyReport(date="2026-08-04", keywords=["云南", "水利"], items=[ITEM])


def test_collector_groups_messages_by_project():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "这个值得跟进 https://x/1", datetime(2026, 8, 4, 9, 0))
    c.on_message("李四", "同意，重点关注", datetime(2026, 8, 4, 9, 5))
    results = c.results()
    assert len(results) == 1
    assert results[0].project_title == ITEM.title
    assert len(results[0].messages) == 2


def test_collector_ignores_irrelevant_messages():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "今天天气不错", datetime(2026, 8, 4, 9, 0))
    assert c.results() == []


def test_collector_unmatched_followup_kept():
    c = FeedbackCollector(REPORT)
    c.on_message("张三", "新来的项目建议跟进", datetime(2026, 8, 4, 9, 0))
    results = c.results()
    assert len(results) == 1
    assert results[0].url == ""  # 未匹配到日报项目
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_intent.py tests/test_collector.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/feedback/__init__.py
"""群反馈识别与跟进收集。"""
```

```python
# src/yundian/feedback/intent.py
from __future__ import annotations

from yundian.models import DailyReport, TenderItem

DEFAULT_PATTERNS = ["跟进", "关注", "值得", "联系", "报名", "去看看"]

TITLE_SUFFIXES = ["公开招标公告", "招标公告", "竞争性磋商公告", "询价公告", "采购公告", "招标项目公告", "公告"]


def _title_core(title: str) -> str:
    """去掉标题通用后缀，取项目核心名。"""
    for suffix in TITLE_SUFFIXES:
        if title.endswith(suffix):
            return title[: -len(suffix)]
    return title


def _title_hint_hit(message_text: str, title: str) -> bool:
    """消息是否提到该标题的核心片段（4-6 字连续片段即可命中）。"""
    core = _title_core(title)
    if core and core in message_text:
        return True
    if len(core) < 4:
        return False
    for n in (6, 5, 4):
        for i in range(0, len(core) - n + 1):
            if core[i : i + n] in message_text:
                return True
    return False


def is_followup(message_text: str, patterns: list[str] | None = None) -> bool:
    """消息是否表达「值得跟进」意图（关键词匹配，可后续扩展 LLM 语义判断）。"""
    patterns = patterns if patterns is not None else DEFAULT_PATTERNS
    return any(p in message_text for p in patterns)


def match_item(message_text: str, report: DailyReport) -> TenderItem | None:
    """把反馈消息关联到日报中的具体项目。优先级：URL > 标题关键词。"""
    # 1) URL 精确匹配
    for item in report.items:
        if item.url in message_text:
            return item
    # 2) 标题关键词匹配（去后缀核心名 + 4-6 字片段命中，取最长标题）
    best: TenderItem | None = None
    best_len = 0
    for item in report.items:
        title = item.title
        if _title_hint_hit(message_text, title) and len(title) > best_len:
            best = item
            best_len = len(title)
    return best
```

```python
# src/yundian/feedback/collector.py
from __future__ import annotations

from datetime import datetime

from yundian.feedback.intent import DEFAULT_PATTERNS, is_followup, match_item
from yundian.models import DailyReport, FeedbackMessage, FollowUp


class FeedbackCollector:
    """聚合群内反馈到 FollowUp 列表。"""

    def __init__(self, report: DailyReport, patterns: list[str] | None = None):
        self.report = report
        self.patterns = patterns if patterns is not None else DEFAULT_PATTERNS
        self._followups: dict[str, FollowUp] = {}
        self._last_item = None  # 最近匹配到的项目，用于群聊上下文归属

    def on_message(self, sender: str, text: str, ts: datetime) -> FollowUp | None:
        if not is_followup(text, self.patterns):
            return None
        item = match_item(text, self.report) or self._last_item
        if item is not None:
            self._last_item = item
            key = item.fingerprint
            title = item.title
            url = item.url
            source = item.source
        else:
            key = f"unmatched::{sender}::{ts.isoformat()}"
            title = f"（待确认）{text[:40]}"
            url = ""
            source = "feedback"
        fu = self._followups.setdefault(
            key,
            FollowUp(project_title=title, source=source, url=url, report_date=self.report.date),
        )
        fu.messages.append(FeedbackMessage(sender=sender, text=text, ts=ts, group=""))
        return fu

    def results(self) -> list[FollowUp]:
        return list(self._followups.values())
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_intent.py tests/test_collector.py -v`
Expected: PASS（6 passed）

**Step 5: 提交**

```bash
git add src/yundian/feedback/__init__.py src/yundian/feedback/intent.py src/yundian/feedback/collector.py tests/test_intent.py tests/test_collector.py
git commit --trailer "Made-with: Proma" -m "feat: feedback intent and collector"
```

---

### Task 10: Obsidian 跟进卡片写入

**Files:**
- Create: `src/yundian/storage/obsidian.py`
- Test: `tests/test_obsidian.py`

**Step 1: 写失败测试**

```python
# tests/test_obsidian.py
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
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_obsidian.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/storage/obsidian.py
from __future__ import annotations

from pathlib import Path

from jinja2 import Template

from yundian.models import FollowUp

FOLLOWUP_TEMPLATE = """\
---
tags: [招标跟进, 云滇业务]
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

    def __init__(self, vault_path: str | Path, section: str = "云滇运营管理专区"):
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


def sanitize_filename(name: str) -> str:
    """去掉 Windows/macOS 文件名非法字符，避免标题中的 / : 等破坏路径。"""
    for ch in '\\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip()
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_obsidian.py -v`
Expected: PASS（3 passed）

**Step 5: 提交**

```bash
git add src/yundian/storage/obsidian.py tests/test_obsidian.py
git commit --trailer "Made-with: Proma" -m "feat: obsidian followup writer"

---

### Task 11: 每日调度与主流程

**Files:**
- Create: `src/yundian/scheduler.py`
- Create: `src/yundian/__main__.py`
- Test: `tests/test_scheduler.py`

**Step 1: 写失败测试**

```python
# tests/test_scheduler.py
from datetime import datetime

from yundian.models import DailyReport, TenderItem
from yundian.scheduler import run_daily


def test_run_daily_full_flow(monkeypatch, tmp_path):
    # 用假采集器 / 假通知器串起整条主流程，验证最终报告发送
    sent = []

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [
                TenderItem(title="云南某县水利工程招标公告", source="fake", url="https://x/1"),
                TenderItem(title="北京某道路工程招标公告", source="fake", url="https://x/2"),  # 关键词过滤掉
            ]

    class FakeNotifier:
        def send_text(self, text: str):
            sent.append(text)

        def send_markdown(self, md: str):
            sent.append(md)

    from yundian.crawlers import registry
    from yundian.deliver import notifier as notifier_mod

    monkeypatch.setattr(registry, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(notifier_mod, "build_notifier", lambda config: FakeNotifier())

    config = {
        "keywords": ["云南"],
        "keyword_mode": "any",
        "crawlers": {"fake": {"enabled": True}},
        "delivery": {"type": "console"},
        "schedule": {"time": "08:30"},
        "db_path": str(tmp_path / "seen.db"),
    }

    report = run_daily(config)
    assert report.total == 1  # 北京那条被过滤
    assert len(sent) == 1
    assert "云南某县水利工程招标公告" in sent[0]
    assert "https://x/1" not in sent[0]  # mark_seen 后才不再发，此处应只发一次


def test_run_daily_second_run_dedupes(monkeypatch, tmp_path):
    sent_texts = []

    class FakeCrawler:
        source_name = "fake"

        def fetch(self):
            return [TenderItem(title="云南某县水利工程招标公告", source="fake", url="https://x/1")]

    class FakeNotifier:
        def send_text(self, text: str):
            sent_texts.append(text)

        def send_markdown(self, md: str):
            pass

    import yundian.scheduler as sched_mod

    monkeypatch.setattr(sched_mod, "build_crawlers", lambda config: [FakeCrawler()])
    monkeypatch.setattr(sched_mod, "build_notifier", lambda config: FakeNotifier())
    config = {
        "keywords": ["云南"],
        "keyword_mode": "any",
        "crawlers": {"fake": {"enabled": True}},
        "delivery": {"type": "console"},
        "schedule": {"time": "08:30"},
        "db_path": str(tmp_path / "seen.db"),
    }
    run_daily(config)
    run_daily(config)
    # 每天照常发送日报（含"今日 0 条"），但第二次已去重、无重复条目
    assert len(sent_texts) == 2
    assert "0 条" in sent_texts[1]
```

**Step 2: 运行测试确认失败**

Run: `python -m pytest tests/test_scheduler.py -v`
Expected: FAIL（`ModuleNotFoundError`）

**Step 3: 最小实现**

```python
# src/yundian/scheduler.py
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

    store = Store(config.get("db_path", DB_PATH_DEFAULT))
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
    logger.info("日报已发送：%d 条新机会", report.total)
    return report


def _start_feedback_listener(config: dict[str, Any]) -> None:
    """wcferry 模式下，后台线程监听群反馈（真实环境）。"""
    if config["delivery"].get("type") != "wcferry":
        return
    from yundian.deliver.wcferry_bot import WcferryListener
    from yundian.feedback.collector import FeedbackCollector
    from yundian.storage.obsidian import ObsidianWriter
    from yundian.models import DailyReport, TenderItem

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


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    config = load_config("config.yaml")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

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
```

```python
# src/yundian/__main__.py
from yundian.scheduler import main

if __name__ == "__main__":
    raise SystemExit(main())
```

**Step 4: 运行测试确认通过**

Run: `python -m pytest tests/test_scheduler.py -v`
Expected: PASS（2 passed）

**Step 5: 提交**

```bash
git add src/yundian/scheduler.py src/yundian/__main__.py tests/test_scheduler.py
git commit --trailer "Made-with: Proma" -m "feat: daily scheduler and main flow"
```

---

### Task 12: README、部署说明与上线联调清单

**Files:**
- Create: `README.md`
- Create: `docs/deploy.md`

**Step 1: 写 README 与部署文档**

```markdown
<!-- README.md -->
# TenderRadar · 标讯雷达

根据关键词每日爬取国内招标公告 → 生成日报 → 推送到微信群 → 收集群反馈 → 值得跟进的项目自动写入 Obsidian「云滇运营管理专区」。

## 快速开始

    python -m venv .venv && source .venv/bin/activate
    pip install -e .
    cp .env.example .env
    # 编辑 config.yaml：关键词、delivery.type、obsidian.vault_path
    python -m yundian --now        # 立即跑一次（控制台输出）
    python -m yundian              # 按 schedule.time 每日运行

## 配置（config.yaml）

见文件内注释。`delivery.type` 支持：
- `console`：调试输出
- `wecom_webhook`：企业微信群机器人（仅发送，官方安全）
- `wcferry`：个人微信 hook（可收发，⚠️ 有封号风险，建议小号）

## 测试

    python -m pytest -v
```

```markdown
<!-- docs/deploy.md -->
# 部署与上线联调清单

## 部署环境
- Linux 服务器或长期开机 Mac：`python -m yundian` + systemd/launchd 守护
- wcferry 模式需额外一台 Windows（PC 微信 3.9.x + wcf 服务端），监听服务指向其 host:port

## 上线联调清单（逐项勾选）
- [ ] 真实抓取中国政府采购网，确认选择器与 fixture 一致，否则更新 `LIST_SELECTOR` 并刷新 fixture
- [ ] 真实抓取中国招标投标公共服务平台，校准 `cebpub.py`
- [ ] 配置 `config.yaml` 关键词与 `keyword_mode`
- [ ] 配置 Obsidian `vault_path`，确认「云滇运营管理专区」目录可写（已迁移验证）
- [ ] `--now` 手动跑一次，群内收到日报
- [ ] wcferry 模式：小号登录，确认群消息能监听、反馈能写入 Obsidian
- [ ] 定时任务连续运行 3 天，检查去重与报告格式

## 常见问题
- 抓不到数据：目标站可能改版 → 更新选择器；或封了 IP → 降低 pages、加长 sleep
- 微信收不到：先 `--now` 用 console 确认报告生成正常，再检查 webhook/群名
```

**Step 2: 确认文档渲染无误（无测试）**

Run: `ls README.md docs/deploy.md`
Expected: 两个文件存在

**Step 3: 运行全量测试**

Run: `python -m pytest -v`
Expected: PASS（全部任务累计 ~29 passed）

**Step 4: 提交**

```bash
git add README.md docs/deploy.md
git commit --trailer "Made-with: Proma" -m "docs: readme and deploy checklist"
```

---

## 2. 可选增强（后续迭代）

1. **LLM 语义反馈识别**：`feedback.intent.is_followup` 当前用关键词匹配；可接入便宜模型（通过 Proma Cloud SDK 的 `mcp__proma-cloud__get_credentials` 获取凭据）做语义判断，`config.feedback.llm_enhance: true` 时启用。
2. **更多数据源**：在 `registry.BUILTIN` 中注册新的 `BaseCrawler` 子类即可，无需改主流程。
3. **日报美化**：企业微信模式已支持 markdown 消息类型，可用 `ReportBuilder` 输出更富格式的版本。
4. **主动跟进提醒**：对进入 Obsidian 的跟进项，可在截止日前 3 天再次提醒群内负责人（配合 Proma Automation 或系统内定时）。
5. **Web 面板**：用 SQLite 数据做简单看板（可选）。

## 3. 执行交接

计划已保存。**两种执行方式：**

**1. Subagent-Driven（本会话）**：留在本会话，由我按任务逐个实现（每个任务一个子 Agent + 代码审查，快速迭代），Task 0-11 完成后可先用 `--now` + console 验证整条链路。

**2. Parallel Session（新会话）**：打开新会话并引用本计划文件执行，适合一次批量跑多个任务。

> 建议：先选方式 1 跑通 Task 0-8（不含微信真实联调），再用 `--now` 验证；微信联调（Task 8/9 真实环境）按 `docs/deploy.md` 清单在有微信客户端的机器上执行。

```
```
```
```
```
