"""QQ 官方握手样例、真实事件签名和离线 OpenAPI 测试。"""
import json
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Flask

from cs2_inventory import qq_transport as transport
from cs2_inventory.database import db
from cs2_inventory.qq_models import QQBot
from cs2_inventory.qq_transport import QQError, check_credentials, send_group_message

# 腾讯文档的公开回调地址验证样例
# https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/event-emit/webhook.html
APP_ID = "11111111"
SECRET = "DG5g3B4j9X2KOErG"
CALLBACK = "/api/qq/webhook"


class QQWebhookTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="local-only", SQLALCHEMY_DATABASE_URI="sqlite://")
        db.init_app(self.app)
        self.app.register_blueprint(transport.qq_webhook_bp)
        self.client = self.app.test_client()
        with self.app.app_context():
            QQBot.__table__.create(db.engine)
            bot = QQBot(id=1, app_id=APP_ID)
            bot.set_secret(SECRET)
            db.session.add(bot)
            db.session.commit()
        self.handler = Mock()
        stub = SimpleNamespace(handle_qq_event=self.handler)
        self.enterContext(patch.dict(sys.modules, {"cs2_inventory.qq_admin": stub}))

    def tearDown(self):
        with self.app.app_context():
            db.engine.dispose()

    def signed_headers(self, body, offset=0):
        timestamp = str(int(time.time()) + offset)
        key = Ed25519PrivateKey.from_private_bytes((SECRET * 2).encode())
        return {
            "X-Bot-Appid": APP_ID,
            "X-Signature-Timestamp": timestamp,
            "X-Signature-Ed25519": key.sign(timestamp.encode() + body).hex(),
        }

    def test_official_challenge(self):
        token = "Arq0D5A61EgUu4OxUvOp"
        payload = {"d": {"plain_token": token, "event_ts": "1725442341"}, "op": 13}
        response = self.client.post(CALLBACK, headers={"X-Bot-Appid": APP_ID}, json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {
            "plain_token": token,
            "signature": "87befc99c42c651b3aac0278e71ada338433ae26fcb24307bdc5ad38c1adc2d0"
                         "1bcfcadc0842edac85e85205028a1132afe09280305f13aa6909ffc2d652c706",
        })
        self.handler.assert_not_called()

    def test_challenge_rejects_invalid_app_and_arbitrary_payloads(self):
        challenge = {"op": 13, "d": {"plain_token": "valid", "event_ts": "1725442341"}}
        for headers in ({"X-Bot-Appid": "wrong"}, {"X-Signature-Ed25519": "broken"}):
            self.assertEqual(self.client.post(CALLBACK, json=challenge, headers=headers).status_code, 401)
        for token, ts in ((None, "123"), ("", "123"), ('{"op":0}', "123"), ("abc", "123{"), ([], "123")):
            response = self.client.post(CALLBACK, json={"op": 13, "d": {"event_ts": ts, "plain_token": token}})
            self.assertEqual(response.status_code, 400)
        self.handler.assert_not_called()

    def test_signed_challenge_checks_headers_and_current_bot_secret(self):
        body = b'{"op":13,"d":{"plain_token":"abc","event_ts":"1725442341"}}'
        signed = self.signed_headers(body)
        self.assertEqual(self.client.post(CALLBACK, data=body, headers=signed).status_code, 200)
        with self.app.app_context():
            db.session.get(QQBot, 1).set_secret("changed")
            db.session.commit()
        self.assertEqual(self.client.post(CALLBACK, data=body, headers=signed).status_code, 401)
        self.handler.assert_not_called()

    def test_signed_raw_bytes_dispatch_original_group_data(self):
        for event, data in (
            ("GROUP_AT_MESSAGE_CREATE", {"group_openid": "G", "content": "绑定 群", "author": {"id": "M"}}),
            ("GROUP_BOT_PROACTIVE_MSG_CHANGE", {"group_openid": "G", "allow_proactive_msg": False}),
        ):
            body = json.dumps({"op": 0, "t": event, "id": "outer", "d": data}, ensure_ascii=False, indent=2).encode()
            response = self.client.post(CALLBACK, data=body, headers=self.signed_headers(body))
            self.assertEqual(response.json, {"op": 12, "d": 0})
            self.handler.assert_called_once_with(event, data)
            self.handler.reset_mock()

    def test_bad_or_expired_signatures_never_dispatch(self):
        body = b'{"op":0, "t":"GROUP_DEL_ROBOT", "d":{"group_openid":"G"}}'
        valid = self.signed_headers(body)
        for headers in (
            {}, {**valid, "X-Bot-Appid": "other"}, self.signed_headers(body + b" "),
            self.signed_headers(body, -360), self.signed_headers(body, 360),
            {**valid, "X-Signature-Timestamp": "x"}, {**valid, "X-Signature-Ed25519": "zz" * 64},
            {**valid, "X-Signature-Ed25519": "ff" * 64}, {**valid, "X-Signature-Ed25519": ""},
        ):
            self.assertEqual(self.client.post(CALLBACK, data=body, headers=headers).status_code, 401)
        with self.app.app_context():
            db.session.get(QQBot, 1).secret_ciphertext = "unreadable"
            db.session.commit()
        self.assertEqual(self.client.post(CALLBACK, data=body, headers=valid).status_code, 401)
        self.handler.assert_not_called()

    def test_invalid_event_shape(self):
        for body in (b"bad", b"[]", b'{"op":0,"d":[]}', b'{"op":0,"d":{}}', b'{"op":13.0,"d":{}}'):
            response = self.client.post(CALLBACK, data=body, headers=self.signed_headers(body))
            self.assertEqual(response.status_code, 400)
        self.handler.assert_not_called()

    def test_handler_failure_returns_negative_ack_without_private_data(self):
        self.handler.side_effect = RuntimeError(SECRET)
        body = b'{"op":0,"t":"GROUP_ADD_ROBOT","d":{"group_openid":"G"}}'
        with self.assertLogs(self.app.logger, "ERROR") as logs:
            response = self.client.post(CALLBACK, data=body, headers=self.signed_headers(body))
        self.assertEqual(response.json, {"op": 12, "d": 1})
        self.assertNotIn(SECRET, str(logs.output))


TOKEN = {"access_token": "private-token", "expires_in": "7200"}
SENT = {"id": "message-id"}
CONTENT = "库存变动\n新增 1 件"


class QQOpenAPITests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(transport, "_token_cache", {}))
        self.https = self.enterContext(patch.object(transport, "HTTPSConnection", autospec=True))
        self.connection = self.https.return_value

    def replies(self, *items):
        responses = []
        for item in items:
            status, data = item if isinstance(item, tuple) else (200, item)
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            responses.append(SimpleNamespace(status=status, read=Mock(return_value=raw)))
        self.connection.getresponse.side_effect = responses

    def send(self, secret=SECRET):
        return send_group_message(APP_ID, secret, "group-id", CONTENT)

    def test_credentials_and_proactive_text_request(self):
        self.replies(TOKEN, SENT)
        self.assertIsNone(check_credentials(APP_ID, SECRET))
        self.assertEqual(self.send(), SENT["id"])
        self.https.assert_called_with("api.bot.qq.com", timeout=10)
        auth, push = self.connection.request.call_args_list
        self.assertEqual(auth.args[:2], ("POST", "/app/getAppAccessToken"))
        self.assertEqual(json.loads(auth.args[2]), {"appId": APP_ID, "clientSecret": SECRET})
        self.assertNotIn("Authorization", auth.args[3])
        self.assertEqual(push.args[:2], ("POST", "/v2/groups/group-id/messages"))
        self.assertEqual(json.loads(push.args[2]), {"msg_type": 0, "content": CONTENT})
        self.assertEqual(push.args[3]["Authorization"], "QQBot private-token")
        self.assertEqual(push.args[3]["Content-Type"], "application/json")
        self.assertEqual(self.connection.close.call_count, 2)

    def test_cache_ttl_and_rotation(self):
        self.replies(TOKEN, SENT, SENT, {"access_token": "second", "expires_in": 7200}, SENT,
                     {"access_token": "rotated", "expires_in": 7200}, SENT)
        with patch.object(transport.time, "monotonic", side_effect=[0, 7139, 7140, 7141]):
            self.send()
            self.send()
            self.send()
            self.send("new-secret")
        headers = [call.args[3].get("Authorization") for call in self.connection.request.call_args_list]
        self.assertEqual(headers, [None, "QQBot private-token", "QQBot private-token",
                                   None, "QQBot second", None, "QQBot rotated"])

    def test_explicit_check_revalidates_and_does_not_echo_provider_message(self):
        self.replies(TOKEN, {"code": 100016, "message": SECRET})
        check_credentials(APP_ID, SECRET)
        with self.assertRaises(QQError) as caught:
            check_credentials(APP_ID, SECRET)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.code, 100016)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertIn("AppID", str(caught.exception))

    def test_invalid_token_refreshed_once_with_same_payload(self):
        self.replies(TOKEN, (401, {"err_code": 40011027}), {**TOKEN, "access_token": "new"}, SENT)
        self.assertEqual(self.send(), "message-id")
        _, first, _, second = self.connection.request.call_args_list
        self.assertEqual(first.args[:3], second.args[:3])
        self.assertEqual(second.args[3]["Authorization"], "QQBot new")

    def test_token_rate_limit_defers_delivery_without_sending(self):
        self.replies({"code": 100001, "message": SECRET})
        with self.assertRaises(QQError) as caught:
            self.send()
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.code, 100001)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(self.connection.request.call_count, 1)

    def test_invalid_token_retry_stops_and_discards_last_token(self):
        self.replies(TOKEN, (401, b""), TOKEN, {"err_code": "40011027"}, TOKEN, SENT)
        with self.assertRaises(QQError) as caught:
            self.send()
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.code, 40011027)
        self.assertEqual(self.connection.request.call_count, 4)
        self.assertEqual(self.send(), "message-id")
        self.assertEqual(self.connection.request.call_count, 6)

    def test_error_codes_and_http_status(self):
        self.replies(TOKEN)
        check_credentials(APP_ID, SECRET)
        for status, code, retryable, phrase in (
            (200, 40034105, False, "群主"), (400, 40034101, False, "不在该群"),
            (401, 40011026, False, "不在该群"), (400, 40034146, False, "上限"),
            (429, 40034100, False, "限流"), (429, 0, False, "限流"),
            (400, 40054005, False, "重复"), (202, 40034120, False, "审核"),
            (500, 40034006, False, "审核"), (200, 50055001, True, "暂时不可用"),
            (503, 0, True, "暂时不可用"), (400, 49999999, False, "接口请求失败"),
        ):
            with self.subTest(status=status, code=code):
                self.replies((status, {"err_code": code, "message": SECRET + " private-token"} if code else b""))
                with self.assertRaises(QQError) as caught:
                    self.send()
                self.assertEqual(caught.exception.code, code)
                self.assertIs(caught.exception.retryable, retryable)
                self.assertIn(phrase, str(caught.exception))
                self.assertNotIn(SECRET, str(caught.exception))
                self.assertNotIn("private-token", str(caught.exception))

    def test_incomplete_results_do_not_count_as_sent(self):
        for invalid in (b"bad", [], {}, {"access_token": "x", "expires_in": "bad"},
                        {"access_token": "\n", "expires_in": 60}, {"code": "bad"}):
            self.replies(invalid)
            with self.assertRaises(QQError):
                check_credentials(APP_ID, SECRET)
        self.replies(TOKEN, {"id": ""}, b"invalid", {"id": None})
        for _ in range(3):
            with self.assertRaises(QQError) as caught:
                self.send()
            self.assertEqual(caught.exception.code, 0)
            self.assertFalse(caught.exception.retryable)

    def test_connection_failure_distinct_from_lost_message_response(self):
        self.connection.connect.side_effect = OSError(SECRET)
        with self.assertRaises(QQError) as caught:
            self.send()
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn(SECRET, str(caught.exception))
        self.connection.connect.side_effect = None
        self.replies(TOKEN)
        check_credentials(APP_ID, SECRET)
        self.connection.getresponse.side_effect = TimeoutError("private-token")
        with self.assertRaises(QQError) as caught:
            self.send()
        self.assertFalse(caught.exception.retryable)
        self.assertNotIn("private-token", str(caught.exception))
        self.assertEqual(self.connection.request.call_count, 2)
