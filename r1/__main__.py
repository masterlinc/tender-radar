"""本地启动：python -m r1（默认 127.0.0.1:8010，数据目录 data/r1）。"""
from __future__ import annotations

import os
from pathlib import Path

from .app import create_app
from .core import Settings
from .seed import bootstrap, seed_demo


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    data_dir = Path(os.environ.get("RADAR_DATA") or root / "data" / "r1")
    dev = os.environ.get("RADAR_DEV", "1") == "1"
    settings = Settings(
        data_dir=data_dir,
        dev=dev,
        secret=os.environ.get("RADAR_SECRET"),
        admin_password=os.environ.get("RADAR_ADMIN_PASSWORD"),
        team=os.environ.get("RADAR_TEAM", "云南瀚树机器人科技"),
        voice_enabled=os.environ.get("RADAR_VOICE", "0") == "1",
    )
    app = create_app(settings)
    info = bootstrap(settings, app.config["DB"]) if not os.environ.get("RADAR_DEMO") else \
        seed_demo(settings, app.config["DB"])
    print("数据目录:", settings.data_dir)
    print("团队:", info["team"], "部门:", info.get("deptName"))
    if info.get("adminPassword"):
        print("管理员:", info["admin"], "初始密码:", info["adminPassword"])
    if info.get("logins"):
        print("演示账号:", info["logins"])
    host = os.environ.get("RADAR_HOST", "127.0.0.1")
    port = int(os.environ.get("RADAR_PORT", "8010"))
    app.run(host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
