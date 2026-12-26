"""腾讯云一句话识别（SentenceRecognition）客户端。

只用标准库手写 TC3-HMAC-SHA256 签名，云函数 vendor 里不需要装 SDK。

凭证优先级：
1. RADAR_ASR_SID / RADAR_ASR_SKEY（自建永久密钥，显式配置）
2. TENCENTCLOUD_SECRETID / TENCENTCLOUD_SECRETKEY（云函数运行时平台注入的临时凭证）

注意：临时凭证是否具备 asr:SentenceRecognition 权限，取决于云函数绑定的角色；
没有权限时返回 UnauthorizedOperation，调用方应降级提示用户改用键盘输入。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

HOST = "asr.tencentcloudapi.com"
SERVICE = "asr"
VERSION = "2019-06-14"
ACTION = "SentenceRecognition"
REGION = os.environ.get("RADAR_ASR_REGION", "ap-shanghai")
TIMEOUT = float(os.environ.get("RADAR_ASR_TIMEOUT", "12"))
# 一句话识别：音频时长 ≤ 60s，数据 ≤ 3MB
MAX_BYTES = 2 * 1024 * 1024
ALLOWED_FORMATS = {"mp3", "wav", "m4a", "aac", "ogg-opus", "speex", "silk", "pcm"}
ENGINE = os.environ.get("RADAR_ASR_ENGINE", "16k_zh")


def _cred():
    """凭证三元组。

    注意：云函数运行时会注入 TENCENTCLOUD_SECRETID/SECRETKEY/SESSIONTOKEN 这组临时凭证，
    其中 SESSIONTOKEN 是临时的。一旦改用自建永久密钥（RADAR_ASR_SID），就不能再带那个
    token，否则腾讯云会返回 AuthFailure.TokenFailure。
    """
    req_sid = (os.environ.get("RADAR_ASR_SID") or "").strip()
    req_skey = (os.environ.get("RADAR_ASR_SKEY") or "").strip()
    if req_sid and req_skey:
        return req_sid, req_skey, (os.environ.get("RADAR_ASR_TOKEN") or "").strip()
    sid = (os.environ.get("TENCENTCLOUD_SECRETID") or "").strip()
    skey = (os.environ.get("TENCENTCLOUD_SECRETKEY") or "").strip()
    token = (os.environ.get("TENCENTCLOUD_SESSIONTOKEN") or "").strip()
    return sid, skey, token


def enabled() -> bool:
    sid, skey, _ = _cred()
    return bool(sid and skey)


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sign(payload: bytes, sid: str, skey: str, token: str, ts: int) -> str:
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    ct = "application/json; charset=utf-8"
    canonical = "\n".join([
        "POST", "/", "",
        f"content-type:{ct}",
        f"host:{HOST}",
        "",
        "content-type;host",
        hashlib.sha256(payload).hexdigest(),
    ])
    scope = f"{day}/{SERVICE}/tc3_request"
    to_sign = "\n".join([
        "TC3-HMAC-SHA256", str(ts), scope,
        hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    ])
    k = _hmac(("TC3" + skey).encode("utf-8"), day)
    k = _hmac(k, SERVICE)
    k = _hmac(k, "tc3_request")
    sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"TC3-HMAC-SHA256 Credential={sid}/{scope}, SignedHeaders=content-type;host, Signature={sig}"


def transcribe(blob: bytes, voice_format: str = "mp3", engine: str | None = None) -> tuple[str, str]:
    """识别一段音频。返回 (文本, 错误码)；成功时错误码为空字符串。

    错误码含义：
      EMPTY_AUDIO / TOO_LARGE / BAD_FORMAT  入参问题
      NO_CREDENTIAL                        没有可用凭证
      UNAUTHORIZED                         凭证没有 asr 权限（需开通服务或换密钥）
      SERVICE_NOT_OPEN                     账号未开通语音识别
      TIMEOUT / NETWORK / UNKNOWN          其它失败
    """
    if not blob:
        return "", "EMPTY_AUDIO"
    if len(blob) > MAX_BYTES:
        return "", "TOO_LARGE"
    fmt = (voice_format or "mp3").lower()
    if fmt not in ALLOWED_FORMATS:
        return "", "BAD_FORMAT"
    sid, skey, token = _cred()
    if not sid or not skey:
        return "", "NO_CREDENTIAL"

    data = base64.b64encode(blob).decode("ascii")
    body = json.dumps({
        "EngSerViceType": engine or ENGINE,
        "SourceType": 1,
        "VoiceFormat": fmt,
        "Data": data,
        "DataLen": len(data),
        "ProjectId": 0,
    }, ensure_ascii=False).encode("utf-8")

    ts = int(datetime.now(timezone.utc).timestamp())
    headers = {
        "Authorization": _sign(body, sid, skey, token, ts),
        "Content-Type": "application/json; charset=utf-8",
        "Host": HOST,
        "X-TC-Action": ACTION,
        "X-TC-Timestamp": str(ts),
        "X-TC-Version": VERSION,
        "X-TC-Region": REGION,
    }
    if token:
        headers["X-TC-Token"] = token

    req = urllib.request.Request(f"https://{HOST}/", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return "", "TIMEOUT" if "timed out" in str(e).lower() else "NETWORK"

    try:
        payload = json.loads(raw)
    except ValueError:
        return "", "UNKNOWN"
    resp_obj = payload.get("Response") or {}
    err = resp_obj.get("Error") or {}
    if err:
        code = str(err.get("Code") or "")
        logging.warning("asr error code=%s msg=%s region=%s", code, err.get("Message"), REGION)
        if "UnauthorizedOperation" in code or "AuthFailure" in code:
            return "", "UNAUTHORIZED" if "SecretIdNotFound" not in code else "NO_CREDENTIAL"
        if "FailedOperation.ServiceNotOpen" in code or "ServiceNotOpened" in code:
            return "", "SERVICE_NOT_OPEN"
        return "", "UNKNOWN"
    text = (resp_obj.get("Result") or "").strip()
    if not text:
        return "", "EMPTY_RESULT"
    return text, ""
