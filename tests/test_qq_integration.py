"""通过真实的库存处理和群管理接口验证通知。仅模拟外部服务。"""
import json
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cs2_inventory import qq_delivery, qq_transport, worker
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import QuotaUsage, ScanJob, utcnow
from cs2_inventory.qq_models import QQBot, QQDelivery, QQGroup, QQSubscription
from tests import test_api_inventory as fixtures
from tests.session_fixture import sign_in_fixture

ADMIN = "/api/admin/qq"
SECRET = "qq-fixture-secret-32bytes-000001"


class QQIntegrationTests(unittest.TestCase):
    setUp = fixtures.ApiInventoryTests.setUp
    tearDown = fixtures.ApiInventoryTests.tearDown
    query = fixtures.ApiInventoryTests.query

    def login(self):
        self.browser = self.app.test_client()
        sign_in_fixture(self.browser, self.admin)
        token = self.browser.get("/api/bootstrap").json["csrf_token"]
        self.headers = {"X-CSRF-Token": token}
        bot = QQBot(app_id="123456789")
        bot.set_secret(SECRET)
        db.session.add(bot)
        db.session.commit()
        self.assertNotIn(SECRET, bot.secret_ciphertext)

    def post_event(self, kind, data):
        payload = json.dumps({"op": 0, "id": "event-fixture", "t": kind, "d": data},
                             ensure_ascii=False, separators=(",", ":")).encode()
        ts = str(int(time.time()))
        signer = Ed25519PrivateKey.from_private_bytes((SECRET * 2).encode()[:32])
        signature = signer.sign(ts.encode() + payload).hex()
        return self.browser.post("/api/qq/webhook", data=payload, content_type="application/json", headers={
            "X-Signature-Ed25519": signature, "X-Signature-Timestamp": ts, "X-Bot-Appid": "123456789",
        })

    def bind(self):
        self.login()
        binding = self.browser.post(ADMIN + "/binding", json={}, headers=self.headers).json
        r = self.post_event("GROUP_AT_MESSAGE_CREATE", {
            "group_openid": "qq-group-1", "group_id": "qq-group-1", "author": {"member_openid": "user"},
            "content": f" 绑定 {binding['code']}", "id": "msg-fixture", "timestamp": utcnow().isoformat(),
        })
        self.assertEqual(r.status_code, 200)
        self.assertEqual(QQGroup.query.count(), 0)
        pending = self.browser.get(ADMIN).json["binding"]
        self.assertEqual(pending["binding_id"], binding["binding_id"])
        confirmed = self.browser.post(ADMIN + "/groups", headers=self.headers,
                                      json={"name": "测试群", "binding_id": pending["binding_id"]})
        self.assertIn("id", confirmed.json)
        gid = confirmed.json["id"]
        selected = {"id": self.target.id, "steamid": self.target.steamid}
        settings = self.browser.put(f"{ADMIN}/groups/{gid}", headers=self.headers,
                                    json={"targets": [selected], "enabled": True})
        self.assertEqual(settings.status_code, 200)
        self.assertEqual(QQSubscription.query.one().target_id, self.target.id)
        self.assertEqual(QuotaUsage.query.count(), 0)
        return gid

    def run_scan(self, keys, *, extra=False):
        def inventory(_steamid, *, round_id, on_progress, **kwargs):
            return self.query(second=fixtures.ordinary(keys), round_id=round_id, on_progress=on_progress)[0]

        with patch.object(worker, "run_api_inventory_query", side_effect=inventory):
            if extra:
                run = AdminScanRun(target_id=self.target.id, status="running", manual_by=self.admin.id,
                                   started_at=utcnow(), scheduled_at=utcnow())
                db.session.add(run)
                db.session.commit()
                worker.process_extra_scan(run.id)
                self.assertEqual(run.status, "success")
            else:
                job = fixtures.scheduled_job(self.target, status="running")
                job.started_at = utcnow()
                db.session.commit()
                worker.process_job(job.id)
                self.assertEqual(job.status, "completed")

    def test_binding_scheduled_extra_and_delivery_history(self):
        gid = self.bind()
        self.run_scan(["102"])
        self.run_scan(["102"])
        self.assertEqual(QQDelivery.query.count(), 0)
        self.run_scan(["102", "103"], extra=True)
        delivery = QQDelivery.query.one()
        self.assertEqual((delivery.group_id, delivery.kind, delivery.status), (gid, "change", "pending"))
        self.run_scan(["102", "103"])
        self.assertEqual(QQDelivery.query.count(), 1)
        before = db.session.query(db.func.sum(QuotaUsage.credits)).scalar()
        with patch.object(qq_transport, "send_group_message", return_value="msg-123") as send:
            self.assertTrue(qq_delivery.dispatch_once())
            self.assertFalse(qq_delivery.dispatch_once())
            send.assert_called_once()
        records = self.browser.get(ADMIN + "/deliveries").json["items"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["status"], "sent")
        self.assertEqual(records[0]["group_name"], "测试群")
        self.assertEqual(db.session.query(db.func.sum(QuotaUsage.credits)).scalar(), before)
        self.assertEqual(ScanJob.query.count(), 3)

    def test_scheduled_change_and_notification_error_do_not_rescan(self):
        self.bind()
        self.run_scan(["102"])
        self.run_scan(["102", "103"])
        self.assertEqual(QQDelivery.query.one().status, "pending")
        with patch.object(qq_delivery, "observe_snapshot", side_effect=RuntimeError("fixture")), self.assertLogs(
                self.app.logger, level="WARNING"):
            self.run_scan(["102"])
        self.assertEqual(ScanJob.query.filter_by(status="completed").count(), 3)
        self.assertEqual(QQDelivery.query.count(), 1)

    def test_revalidating_same_bot_keeps_pending_notification(self):
        self.bind()
        self.run_scan(["102"])
        self.run_scan(["102", "103"])
        key = db.session.get(QQBot, 1).secret_ciphertext
        with patch.object(qq_transport, "check_credentials") as validate:
            r = self.browser.post(ADMIN + "/bot", headers=self.headers,
                                  json={"app_id": "123456789", "secret": ""})
            self.assertEqual(r.status_code, 200)
            validate.assert_called_once_with("123456789", SECRET)
        self.assertEqual(db.session.get(QQBot, 1).secret_ciphertext, key)
        with patch.object(qq_transport, "send_group_message", return_value="msg-124") as send:
            self.assertTrue(qq_delivery.dispatch_once())
            send.assert_called_once()
        self.assertEqual(QQDelivery.query.one().status, "sent")

    def test_group_permission_event_stops_queued_message(self):
        gid = self.bind()
        self.run_scan(["102"])
        self.run_scan(["102", "103"])
        self.assertEqual(QQDelivery.query.one().status, "pending")
        event = {"group_openid": "qq-group-1", "allow_proactive_msg": False}
        self.assertEqual(self.post_event("GROUP_BOT_PROACTIVE_MSG_CHANGE", event).status_code, 200)
        with patch.object(qq_transport, "send_group_message") as send:
            self.assertFalse(qq_delivery.dispatch_once())
            send.assert_not_called()
        self.assertEqual(QQDelivery.query.one().status, "cancelled")
        self.assertFalse(db.session.get(QQGroup, gid).can_send)
        self.assertEqual(self.post_event("GROUP_DEL_ROBOT", event).status_code, 200)
        self.assertIsNone(db.session.get(QQGroup, gid))
        self.assertEqual(QQSubscription.query.count(), 0)
        self.assertEqual(QQDelivery.query.count(), 0)
