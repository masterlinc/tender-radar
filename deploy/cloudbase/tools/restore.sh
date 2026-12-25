#!/usr/bin/env bash
# 从 COS 快照回滚线上数据库。
# 用法：
#   bash tools/restore.sh                                  # 列出可回滚的快照
#   bash tools/restore.sh radar/snapshots/daily/20261225.db # 回滚到指定快照
set -euo pipefail

ENV_ID="${ENV_ID:-linc-env-d1gmhyggt886ca9d1}"
LIVE_KEY="${LIVE_KEY:-radar/radar.db}"

if [ $# -lt 1 ]; then
  echo "线上现有的快照（按时间倒序）："
  tcb storage list radar -e "$ENV_ID" 2>/dev/null | grep -oE "radar/snapshots/[A-Za-z0-9_./-]+" | sort -r | sed 's/^/  /' 
  echo
  echo "用法：bash tools/restore.sh <快照key>"
  exit 0
fi

SNAP="$1"
TMP="$(mktemp -d)/restore.db"

echo "① 下载快照 $SNAP"
tcb storage download "$SNAP" "$TMP" -e "$ENV_ID" >/dev/null

echo "② 校验文件是不是可用的 SQLite"
python3 - "$TMP" <<'PY'
import sqlite3, sys
p = sys.argv[1]
conn = sqlite3.connect(p)
ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
projects = conn.execute("SELECT COUNT(*) FROM project").fetchone()[0]
tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
print(f"   integrity={ok} tables={tables} projects={projects}")
if ok != "ok":
    sys.exit("快照损坏，已中止，线上库未改动")
PY

echo "③ 先给当前线上库打一份保底快照"
BEFORE="radar/snapshots/manual/before-restore-$(date +%Y%m%d-%H%M%S).db"
tcb storage download "$LIVE_KEY" "${TMP}.before" -e "$ENV_ID" >/dev/null
tcb storage upload "${TMP}.before" "$BEFORE" -e "$ENV_ID" >/dev/null
echo "   已备份到 $BEFORE"

echo "④ 把快照覆盖成主库"
tcb storage upload "$TMP" "$LIVE_KEY" -e "$ENV_ID" >/dev/null

echo "⑤ 完成。云函数下次请求会按 ETag 自动拉取新库（也可等一两分钟再访问）"
curl -s https://radar.masterlinc.com/_health | python3 -c "import sys,json;d=json.load(sys.stdin);print('   health:',{k:d.get(k) for k in ('ok','tables','project')})" || true
