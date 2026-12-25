from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "keywords": ["税务局"],
    "keyword_mode": "any",  # any: 命中任一关键词即保留; all: 全部命中
    "crawlers": {
        "ccgp": {"enabled": True, "pages": 2},
        "cebpub": {"enabled": True, "pages": 2},
        "yngp": {"enabled": False, "pages": 2},
    },
    "delivery": {"type": "console", "group": ""},
    "wecom": {"webhook_url": ""},
    "wcferry": {"host": "127.0.0.1", "port": 10086},
    "obsidian": {"vault_path": "", "section": "03-业务与项目/运营管理专区", "auto_write": True},
    "feedback": {"followup_patterns": ["跟进", "关注", "值得", "不错", "联系", "报名", "去看看"], "llm_enhance": False},
    "schedule": {"time": "08:30"},
    # v3.0 存储布局：根为空时取用户目录下的 tenderradar
    "storage": {"root": "", "db_main": "tender.db", "seen_db": "seen.db", "files": "files", "backup": "backup", "legacy": []},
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
    # 记下配置文件位置：存储根等相对路径以此为基准，不依赖启动时的当前目录
    cfg["_config_path"] = str(path.resolve())
    # 环境变量可覆盖 webhook（敏感项）
    if os.getenv("WECOM_WEBHOOK_URL"):
        cfg["wecom"]["webhook_url"] = os.environ["WECOM_WEBHOOK_URL"]
    if os.getenv("OBSIDIAN_VAULT_PATH"):
        cfg["obsidian"]["vault_path"] = os.environ["OBSIDIAN_VAULT_PATH"]
    return cfg
