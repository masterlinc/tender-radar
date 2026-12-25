"""云函数内的 sqlite 持久化：本地 /tmp 跑库，云存储 COS 做真身。

不依赖任何第三方 SDK，只用标准库按 COS 的 q-sign-algorithm=sha1 签名直连。

策略：
- 冷启动 ensure()：优先从 COS 拉最新 radar.db；拉不到就用包里自带的种子库，并推上去。
- 每个写请求前 pull_if_changed()：COS 上的 ETag 变了就重新拉，避免多实例各写各的。
- 每个写请求成功后 push()：先 wal_checkpoint(TRUNCATE) 把 WAL 合并进主库，再整文件上传。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger("radar.store")

BUCKET = os.environ.get("RADAR_COS_BUCKET", "6c69-linc-env-d1gmhyggt886ca9d1-1411126719")
REGION = os.environ.get("RADAR_COS_REGION", "ap-shanghai")
KEY = os.environ.get("RADAR_COS_KEY", "radar/radar.db")

_db_path: Path | None = None
_etag: str | None = None
_cred_ready = False
_cred = None
last_error = None
# 数据库快照（备份）相关；由 /_health 回显，便于确认"库有备份"
SNAP_PREFIX = os.environ.get("RADAR_COS_SNAPSHOT_PREFIX", "radar/snapshots")
SNAP_KEEP_DAYS = int(os.environ.get("RADAR_SNAPSHOT_KEEP_DAYS", "14"))
SNAP_KEEP_MONTHS = int(os.environ.get("RADAR_SNAPSHOT_KEEP_MONTHS", "12"))
last_snapshot: str | None = None
last_conflict: str | None = None
_snapshot_day: str | None = None


def _credentials():
    global _cred_ready, _cred
    if _cred_ready:
        return _cred
    _cred_ready = True
    sid = os.environ.get("TENCENTCLOUD_SECRETID") or os.environ.get("TCB_SECRETID") or ""
    sk = os.environ.get("TENCENTCLOUD_SECRETKEY") or os.environ.get("TCB_SECRETKEY") or ""
    token = os.environ.get("TENCENTCLOUD_SESSIONTOKEN") or os.environ.get("TCB_SESSIONTOKEN") or ""
    if not sid or not sk:
        log.warning("没有云函数临时密钥，数据只落 /tmp，重启会丢")
        _cred = None
    else:
        _cred = (sid, sk, token)
    return _cred


def _hmac_sha1(key: bytes, msg: str) -> str:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha1).hexdigest()


def _sign(method: str, key: str, ttl: int = 900) -> str:
    sid, sk, _token = _credentials()
    now = int(time.time())
    sign_time = f"{now};{now + ttl}"
    key_time = sign_time
    host = f"{BUCKET}.cos.{REGION}.myqcloud.com"
    path = "/" + quote(key.lstrip("/"))
    header_list = "host"
    http_string = f"{method.lower()}\n{path}\n\nhost={host}\n"
    string_to_sign = f"sha1\n{sign_time}\n{hashlib.sha1(http_string.encode('utf-8')).hexdigest()}\n"
    # COS 用的是 SignKey 的十六进制字符串本身作为 HMAC key
    sign_key = _hmac_sha1(sk.encode("utf-8"), key_time)
    signature = _hmac_sha1(sign_key.encode("utf-8"), string_to_sign)
    return (
        f"q-sign-algorithm=sha1&q-ak={sid}&q-sign-time={sign_time}&q-key-time={key_time}"
        f"&q-header-list={header_list}&q-url-param-list=&q-signature={signature}"
    )


def _request(method: str, key: str, data: bytes | None = None, timeout: int = 15):
    cred = _credentials()
    if cred is None:
        return None
    host = f"{BUCKET}.cos.{REGION}.myqcloud.com"
    url = f"https://{host}/" + quote(key.lstrip("/"))
    headers = {"Host": host, "Authorization": _sign(method, key)}
    if cred[2]:
        headers["x-cos-security-token"] = cred[2]
    if data is not None:
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(len(data))
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, dict(resp.headers), resp.read()


def _clean_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass


def _head_etag() -> str | None:
    try:
        got = _request("HEAD", KEY)
        if not got:
            return None
        return got[1].get("ETag") or got[1].get("Etag")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            log.info("HEAD 失败：%s", exc)
        return None
    except Exception as exc:
        log.info("HEAD 异常：%s", exc)
        return None


def _download(path: Path) -> bool:
    global _etag
    if _credentials() is None:
        return False
    try:
        got = _request("GET", KEY, timeout=30)
        if not got:
            return False
        _, headers, body = got
    except urllib.error.HTTPError as exc:
        log.info("云存储暂无数据库（%s），跳过下载", exc.code)
        return False
    except Exception as exc:
        log.info("下载失败：%s", exc)
        return False
    tmp = Path(tempfile.mkdtemp()) / "radar.db"
    tmp.write_bytes(body)
    _etag = headers.get("ETag") or headers.get("Etag")
    _clean_sidecars(path)
    shutil.move(str(tmp), str(path))
    return True


def checkpoint(path: Path | None = None) -> None:
    p = path or _db_path
    if not p or not Path(p).exists():
        return
    try:
        conn = sqlite3.connect(str(p), timeout=5.0)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    except Exception as exc:
        log.warning("WAL checkpoint 失败：%s", exc)


def push() -> bool:
    global _etag, last_snapshot, last_conflict
    if _credentials() is None or _db_path is None or not _db_path.exists():
        return False
    checkpoint()
    try:
        data = _db_path.read_bytes()
        # 覆盖保护：上传前发现远端已被别的实例改过，先把"被覆盖的现场"另存一份，
        # 万一这次写把别人的改动盖掉了，还能从这里捞回来。
        remote = _head_etag()
        if remote and _etag and remote != _etag:
            stamp = _stamp()
            if _put(f"{SNAP_PREFIX}/conflict/{stamp}-local.db", data, timeout=30):
                last_conflict = f"{SNAP_PREFIX}/conflict/{stamp}-local.db"
                log.warning("检测到并发写，已另存现场：%s", last_conflict)
        got = _request("PUT", KEY, data=data, timeout=30)
        if not got:
            return False
        _etag = got[1].get("ETag") or got[1].get("Etag") or _head_etag()
        last_snapshot = _snapshot_daily(data)
        return True
    except Exception as exc:
        global last_error
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        last_error = f"{exc!r} {detail}" 
        log.warning("数据库上传云存储失败：%s", exc)
        return False


def pull_if_changed() -> bool:
    remote = _head_etag()
    if not remote or remote == _etag or _db_path is None:
        return False
    return _download(_db_path)


# ---------------- 快照备份：数据库每天留一份，可随时回滚 ----------------

def _stamp() -> str:
    """北京时间戳，形如 20261225-093015。"""
    t = time.gmtime(time.time() + 8 * 3600)
    return time.strftime("%Y%m%d-%H%M%S", t)


def _day() -> str:
    t = time.gmtime(time.time() + 8 * 3600)
    return time.strftime("%Y%m%d", t)


def _put(key: str, data: bytes, timeout: int = 30) -> bool:
    try:
        got = _request("PUT", key, data=data, timeout=timeout)
        return bool(got)
    except Exception as exc:
        log.warning("上传 %s 失败：%s", key, exc)
        return False


def head_exists(key: str) -> bool:
    try:
        got = _request("HEAD", key)
        return bool(got)
    except Exception:
        return False


def _delete(key: str) -> bool:
    try:
        _request("DELETE", key)
        return True
    except Exception as exc:
        log.info("删除 %s 失败：%s", key, exc)
        return False


def _snapshot_daily(data: bytes) -> str | None:
    """当天第一次写库时留一份日快照；每月 1 号另留一份月快照；顺手清理过期快照。"""
    global _snapshot_day
    day = _day()
    if _snapshot_day == day:
        return last_snapshot or None
    key = f"{SNAP_PREFIX}/daily/{day}.db"
    ok = _put(key, data, timeout=30)
    if day.endswith("01"):
        _put(f"{SNAP_PREFIX}/monthly/{day[:6]}.db", data, timeout=30)
    if ok:
        _snapshot_day = day
        _prune_snapshots()
        return key
    return None


def _prune_snapshots() -> None:
    """日快照留 14 天、月快照留 12 个月：按日期直接删到期的那几个对象，不用列桶。"""
    try:
        for back in (SNAP_KEEP_DAYS, SNAP_KEEP_DAYS + 1):
            t = time.gmtime(time.time() + 8 * 3600 - back * 86400)
            _delete(f"{SNAP_PREFIX}/daily/{time.strftime('%Y%m%d', t)}.db")
        t = time.gmtime(time.time() + 8 * 3600)
        year, month = t.tm_year, t.tm_mon - SNAP_KEEP_MONTHS
        while month <= 0:
            month += 12
            year -= 1
        _delete(f"{SNAP_PREFIX}/monthly/{year:04d}{month:02d}.db")
    except Exception as exc:
        log.info("清理旧快照失败：%s", exc)


def today_snapshot_key() -> str:
    return f"{SNAP_PREFIX}/daily/{_day()}.db"


def backup_now() -> str | None:
    """立即做一份带时间戳的手工快照（改大动作前手动打点用）。"""
    global last_snapshot
    if _db_path is None or not _db_path.exists():
        return None
    checkpoint()
    key = f"{SNAP_PREFIX}/manual/{_stamp()}.db"
    if _put(key, _db_path.read_bytes(), timeout=30):
        last_snapshot = key
        return key
    return None


def start_autosync(interval: float = 5.0) -> None:
    """后台线程：本地库一有变化就 checkpoint + 上传（Web 模式用；事件模式走请求钩子）。"""
    if _credentials() is None or _db_path is None:
        return
    import threading

    def loop() -> None:
        last = None
        while True:
            time.sleep(interval)
            try:
                st = _db_path.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig != last and push():
                    last = (_db_path.stat().st_mtime_ns, _db_path.stat().st_size)
            except Exception as exc:
                log.warning("自动同步失败：%s", exc)

    threading.Thread(target=loop, name="radar-autosync", daemon=True).start()


def ensure(data_dir: str | Path) -> Path:
    """冷启动：确定一个可用的本地库，并尽量与云存储对齐。"""
    global _db_path
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "radar.db"
    _db_path = path
    if _download(path):
        log.info("已从云存储拉取数据库")
        return path
    seed = Path(__file__).parent / "data" / "radar.db"
    if not path.exists() and seed.exists():
        _clean_sidecars(path)
        shutil.copy(seed, path)
        log.info("首次启动，使用内置种子库")
        push()
    return path
