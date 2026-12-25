"""存储位置解析：所有库与文件都挂在同一个存储根下，不依赖启动目录。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_ROOT_NAME = "tenderradar"


class StorageError(Exception):
    """存储根不可用或不可写。"""


@dataclass(frozen=True)
class StoragePaths:
    root: Path
    db_main: Path
    seen_db: Path
    files: Path
    backup: Path

    def dirs(self) -> list[Path]:
        return [self.root, self.files, self.backup]

    def ensure(self) -> "StoragePaths":
        """建目录并做一次真实写入自检，失败时抛 StorageError。"""
        for d in self.dirs():
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise StorageError(f"存储目录无法创建：{d}（{exc}）") from exc
        probe = self.root / ".write-test"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            raise StorageError(f"存储根不可写：{self.root}（{exc}）") from exc
        return self

    def as_dict(self) -> dict[str, str]:
        return {
            "root": str(self.root),
            "db_main": str(self.db_main),
            "seen_db": str(self.seen_db),
            "files": str(self.files),
            "backup": str(self.backup),
        }


def _base_dir(config: dict[str, Any], base_dir: str | Path | None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    cfg_path = config.get("_config_path")
    if cfg_path:
        return Path(cfg_path).parent
    return Path.cwd()


def _resolve_under(root: Path, value: str, default: str) -> Path:
    name = (value or default).strip()
    p = Path(os.path.expanduser(name))
    return p if p.is_absolute() else root / p


def resolve_storage(
    config: dict[str, Any] | None = None,
    base_dir: str | Path | None = None,
) -> StoragePaths:
    """按 config['storage'] 解析存储布局。

    - root 为空时取用户目录下的 tenderradar；
    - root 写相对路径时相对配置文件所在目录，而不是当前工作目录；
    - 其余各项若写相对路径，则挂在 root 下。
    """
    config = config or {}
    storage_cfg = config.get("storage") or {}
    raw_root = str(storage_cfg.get("root") or "").strip()
    if raw_root:
        root = Path(os.path.expanduser(raw_root))
        if not root.is_absolute():
            root = _base_dir(config, base_dir) / root
    else:
        root = Path.home() / DEFAULT_ROOT_NAME
    root = root.resolve()

    return StoragePaths(
        root=root,
        db_main=_resolve_under(root, str(storage_cfg.get("db_main") or ""), "tender.db"),
        seen_db=_resolve_under(root, str(storage_cfg.get("seen_db") or ""), "seen.db"),
        files=_resolve_under(root, str(storage_cfg.get("files") or ""), "files"),
        backup=_resolve_under(root, str(storage_cfg.get("backup") or ""), "backup"),
    )


def legacy_candidates(config: dict[str, Any] | None = None, base_dir: str | Path | None = None) -> list[Path]:
    """v1.0.0 遗留库的默认位置：webapp/data/tasks.db 与 data/seen.db。"""
    config = config or {}
    base = _base_dir(config, base_dir)
    configured = (config.get("storage") or {}).get("legacy") or []
    if configured:
        out = []
        for item in configured:
            p = Path(os.path.expanduser(str(item)))
            out.append(p if p.is_absolute() else base / p)
        return out
    return [base / "webapp" / "data" / "tasks.db", base / "data" / "seen.db"]


def seen_db_for(config: dict[str, Any], base_dir: str | Path | None = None) -> Path:
    """去重库路径：兼容旧的 config['db_path']，否则走存储根。"""
    legacy = config.get("db_path")
    if legacy:
        return Path(os.path.expanduser(str(legacy)))
    return resolve_storage(config, base_dir).seen_db
