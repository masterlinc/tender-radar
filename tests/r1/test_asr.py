"""腾讯云一句话识别客户端：凭证选择与错误映射（不打真实网络）。"""
import os
import unittest
from unittest import mock

from r1 import asr


class CredTest(unittest.TestCase):
    def test_prefer_persistent_key_without_token(self):
        env = {
            "RADAR_ASR_SID": "AKIDxxx",
            "RADAR_ASR_SKEY": "skey",
            "TENCENTCLOUD_SECRETID": "tmpid",
            "TENCENTCLOUD_SECRETKEY": "tmpskey",
            "TENCENTCLOUD_SESSIONTOKEN": "tmptoken",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(asr._cred(), ("AKIDxxx", "skey", ""))

    def test_fallback_to_temp_credential_keeps_token(self):
        env = {
            "TENCENTCLOUD_SECRETID": "tmpid",
            "TENCENTCLOUD_SECRETKEY": "tmpskey",
            "TENCENTCLOUD_SESSIONTOKEN": "tmptoken",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(asr._cred(), ("tmpid", "tmpskey", "tmptoken"))

    def test_enabled_requires_both(self):
        with mock.patch.dict(os.environ, {"RADAR_ASR_SID": "AKIDxxx"}, clear=True):
            self.assertFalse(asr.enabled())


class ErrorMapTest(unittest.TestCase):
    def _call(self, payload):
        fake = mock.MagicMock()
        fake.read.return_value = payload.encode("utf-8")
        fake.__enter__ = lambda s: s
        fake.__exit__ = lambda *a: False
        with mock.patch.dict(os.environ,
                             {"RADAR_ASR_SID": "AKIDxxx", "RADAR_ASR_SKEY": "skey"},
                             clear=True), \
                mock.patch("urllib.request.urlopen", return_value=fake):
            return asr.transcribe(b"fake-audio", "mp3")

    def test_token_failure_is_unauthorized(self):
        body = '{"Response":{"Error":{"Code":"AuthFailure.TokenFailure","Message":"x"}}}'
        text, err = self._call(body)
        self.assertEqual((text, err), ("", "UNAUTHORIZED"))

    def test_service_not_open(self):
        body = '{"Response":{"Error":{"Code":"FailedOperation.ServiceNotOpen","Message":"x"}}}'
        self.assertEqual(self._call(body)[1], "SERVICE_NOT_OPEN")

    def test_success_returns_text(self):
        body = '{"Response":{"Result":"预算80万","AudioDuration":1000}}'
        self.assertEqual(self._call(body), ("预算80万", ""))
