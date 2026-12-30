"""QQ 管理接口使用独立 SQLite，隔离凭据校验和消息投递。"""
from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from unittest import mock

from cs2_inventory import qq_admin
from cs2_inventory.app import create_app
from cs2_inventory.database import db
from cs2_inventory.models import QuotaUsage, ScanJob, SteamTarget, Subscription, User
from cs2_inventory.qq_models import QQBot, QQDelivery, QQGroup, QQSubscription
from cs2_inventory.services import delete_monitor
from tests.session_fixture import sign_in_fixture

URL = "/api/admin/qq"
NOW = datetime(2026, 12, 22, 7, 0, tzinfo=timezone.utc)
OPENID = "C9E1A2F3B4D5E6F7A8B9C0D1E2F3A4B5"
NO_BINDING = {"binding_id": None, "pending_name": None, "expires_at": None}


class QQAdminTests(unittest.TestCase):
    def setUp(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = create_app({
            "TESTING": True, "STATE_DIR": state, "PAGE_SIZE": 2,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{(state / 'test.db').as_posix()}",
            "SECRET_KEY": "test-only", "PASSWORD_VAULT_KEY": "test-vault",
        })
        if qq_admin.qq_admin_bp.name not in self.app.blueprints:
            self.app.register_blueprint(qq_admin.qq_admin_bp)
        self.enterContext(self.app.app_context())
        self.addCleanup(db.engine.dispose)
        self.addCleanup(db.session.remove)
        self.client = self.app.test_client()
        self.admin = User.query.filter_by(username="cs2inventory_admin").one()
        self.user = User.query.filter_by(username="cs2inventory_user").one()
        self.login(self.admin)
        self.clock = self.enterContext(mock.patch.object(qq_admin, "utcnow", return_value=NOW))
        self.check = self.enterContext(mock.patch.object(qq_admin.qq_transport, "check_credentials"))
        self.enqueue = self.enterContext(mock.patch.object(qq_admin.qq_delivery, "enqueue_test"))

    def login(self, user):
        sign_in_fixture(self.client, user)
        token = self.client.get("/api/bootstrap").get_json()["csrf_token"]
        self.headers = {"X-CSRF-Token": token}

    def post(self, path, **data):
        return self.client.post(URL + path, json=data, headers=self.headers)

    def put(self, gid, **data):
        return self.client.put(f"{URL}/groups/{gid}", json=data, headers=self.headers)

    def state(self):
        return self.client.get(URL).get_json()

    def configure(self):
        result = self.post("/bot", app_id="123456789", secret="test-secret")
        self.assertEqual(result.get_json(), {"ok": True})

    def claim(self, code, openid=OPENID, **fields):
        qq_admin.handle_qq_event("GROUP_AT_MESSAGE_CREATE", {
            "group_openid": openid, "content": f" 绑定 {code} ",
            "author": {"username": "发起人昵称", "member_openid": "member"},
            "message_type": 0, **fields,
        })

    def bind(self, openid=OPENID, name="饰品群"):
        binding = self.post("/binding").get_json()
        self.claim(binding["code"], openid)
        return self.confirm(binding, name).get_json()["id"]

    def confirm(self, binding, name):
        return self.post("/groups", name=name, binding_id=binding["binding_id"])

    def test_all_routes_require_super_admin_and_writes_require_csrf(self):
        writes = [
            ("POST", "/bot"), ("POST", "/binding"), ("POST", "/groups"),
            ("PUT", "/groups/1"), ("DELETE", "/groups/1"), ("POST", "/groups/1/test"),
        ]
        for method, path in writes:
            response = self.client.open(URL + path, method=method, json={})
            self.assertEqual(response.status_code, 400)
            self.assertIn("CSRF", response.get_json()["error"])
        routes = writes + [("GET", ""), ("GET", "/deliveries")]
        anonymous = self.app.test_client()
        for method, path in routes:
            self.assertEqual(anonymous.open(URL + path, method=method).status_code, 401)
        for role in ("user", "admin"):
            self.user.role = role
            db.session.commit()
            self.login(self.user)
            for method, path in routes:
                response = self.client.open(URL + path, method=method, headers=self.headers)
                self.assertEqual(response.status_code, 403)
        self.check.assert_not_called()
        self.enqueue.assert_not_called()

    def test_credentials_checked_before_storage_and_never_returned(self):
        self.assertEqual(self.state(), {
            "bot": {"app_id": "", "configured": False, "callback_at": None,
                    "callback_url": "https://localhost/api/qq/webhook"},
            "binding": NO_BINDING, "groups": [], "targets": [],
        })
        self.assertEqual(self.post("/binding").status_code, 400)
        self.assertEqual(self.post("/bot", app_id="123456789", secret="").status_code, 400)
        self.assertEqual(self.post("/bot", app_id=[], secret="test").status_code, 400)
        self.check.assert_not_called()
        self.configure()
        bot = QQBot.query.one()
        self.assertEqual(bot.get_secret(), "test-secret")
        self.assertNotIn("test-secret", bot.secret_ciphertext)
        self.assertEqual(self.post("/bot", app_id="123456789", secret="").status_code, 200)
        self.check.assert_called_with("123456789", "test-secret")
        self.assertEqual(self.post("/bot", app_id="987654321", secret="").status_code, 400)

        class InvalidCredentials(Exception):
            retryable = False

        with mock.patch.object(qq_admin.qq_transport, "QQError", InvalidCredentials):
            self.check.side_effect = InvalidCredentials("机器人凭据无效")
            result = self.post("/bot", app_id="123456789", secret="wrong-secret")
            self.assertEqual(result.status_code, 400)
            self.assertEqual(result.get_json(), {"error": "机器人凭据无效"})
        self.assertEqual(QQBot.query.one().get_secret(), "test-secret")
        result = self.client.get(URL)
        self.assertIn("no-store", result.headers["Cache-Control"])
        self.assertTrue(result.get_json()["bot"]["configured"])
        self.assertNotIn("secret", result.text)
        self.assertNotIn(bot.secret_ciphertext, result.text)

    def test_switch_bot_requires_unbinding_and_invalidates_pending_group(self):
        self.configure()
        gid = self.bind()
        binding = self.post("/binding").get_json()
        self.claim(binding["code"], "second")
        self.assertEqual(self.post("/bot", app_id="987654321", secret="new").status_code, 409)
        self.assertEqual(QQBot.query.one().app_id, "123456789")
        self.assertEqual(QQGroup.query.one().id, gid)
        result = self.client.delete(f"{URL}/groups/{gid}", headers=self.headers)
        self.assertEqual(result.get_json(), {"ok": True})
        self.assertEqual(self.post("/bot", app_id="987654321", secret="new").status_code, 200)
        self.assertEqual(self.confirm(binding, "旧群").status_code, 409)
        self.assertIsNone(self.state()["bot"]["callback_at"])
        self.assertIsNone(self.state()["binding"]["pending_name"])
        self.assertEqual(QQBot.query.one().get_secret(), "new")

    def test_group_at_code_requires_exact_message_and_confirmation(self):
        self.configure()
        with mock.patch.object(qq_admin.secrets, "randbelow", return_value=123):
            binding = self.post("/binding").get_json()
        self.assertEqual(binding["code"], "000123")
        self.assertEqual(binding["expires_at"], "2026-12-22T15:05:00+08:00")
        self.assertTrue(binding["binding_id"])
        self.assertEqual(self.state()["binding"]["binding_id"], binding["binding_id"])
        self.assertNotEqual(QQBot.query.one().bind_digest, binding["code"])
        self.assertNotIn("code", self.state()["binding"])
        for event in ("C2C_MESSAGE_CREATE", "GROUP_ADD_ROBOT", "GROUP_MESSAGE_CREATE"):
            qq_admin.handle_qq_event(event, {"group_openid": OPENID, "content": "绑定 000123"})
        for content in ("绑定 000124", "绑定 000123 转发", "请绑定 000123", 123):
            self.claim("000123", content=content)
        self.claim("000123", openid="", union_group_openid="other")
        self.assertIsNone(self.state()["binding"]["pending_name"])
        self.assertEqual(self.confirm(binding, "饰品群").status_code, 409)
        self.claim("000123")
        self.claim("000123", "other", group_name="重复回调")
        self.assertEqual(QQGroup.query.count(), 0)
        bot = QQBot.query.one()
        self.assertNotIn(qq_admin._digest("000123"), bot.bind_digest)
        self.assertEqual(bot.pending_openid, OPENID)
        state = self.state()
        self.assertEqual(state["binding"]["pending_name"], "新 QQ 群")
        self.assertEqual(state["binding"]["binding_id"], binding["binding_id"])
        self.assertNotIn(OPENID, self.client.get(URL).text)
        self.assertEqual(state["bot"]["callback_at"], "2026-12-22T15:00:00+08:00")
        self.assertEqual(self.confirm(binding, " ").status_code, 400)
        gid = self.confirm(state["binding"], " 饰品群 ").get_json()["id"]
        self.assertEqual(self.confirm(binding, "重复").status_code, 409)
        self.assertEqual(self.state()["groups"], [
            dict(id=gid, name="饰品群", enabled=True, can_send=None,
                 notify_added=True, notify_removed=True, notify_protected=True, target_ids=[]),
        ])
        self.assertNotIn(OPENID, self.client.get(URL).text)
        self.assertEqual(self.state()["binding"], NO_BINDING)
        duplicate = self.post("/binding").get_json()
        self.claim(duplicate["code"])
        self.assertTrue(self.state()["binding"]["already_bound"])
        self.assertIsNone(self.state()["binding"]["pending_name"])
        self.assertEqual(self.confirm(duplicate, "重复").status_code, 409)
        self.assertEqual(self.state()["binding"], NO_BINDING)
        self.assertEqual(QQGroup.query.one().name, "饰品群")

    def test_stale_confirmation_cannot_consume_another_tabs_binding(self):
        self.configure()
        with mock.patch.object(qq_admin.secrets, "randbelow", return_value=123456):
            first = self.post("/binding").get_json()
            self.claim(first["code"])
            second = self.post("/binding").get_json()
        self.assertEqual(first["expires_at"], second["expires_at"])
        self.assertNotEqual(first["binding_id"], second["binding_id"])
        self.assertEqual(self.confirm(first, "旧群名").status_code, 409)
        self.claim(second["code"], "other-group")
        pending = self.state()["binding"]
        self.assertEqual(pending["binding_id"], second["binding_id"])
        self.assertNotIn("other-group", self.client.get(URL).text)
        for payload in ({}, {"binding_id": first["binding_id"]}, {"binding_id": None}, {"binding_id": []}):
            response = self.post("/groups", name="旧群名", **payload)
            self.assertEqual(response.status_code, 409)
            self.assertIn("失效", response.get_json()["error"])
            self.assertEqual(self.state()["binding"], pending)
            self.assertEqual(QQGroup.query.count(), 0)
        self.assertEqual(self.confirm(pending, "新群名").status_code, 200)
        group = QQGroup.query.one()
        self.assertEqual((group.name, group.openid), ("新群名", "other-group"))

    def test_expiry_applies_to_claim_and_confirmation_and_new_code_replaces_old(self):
        self.configure()
        with mock.patch.object(qq_admin.secrets, "randbelow", side_effect=[123456, 654321]):
            old = self.post("/binding").get_json()["code"]
            new = self.post("/binding").get_json()
        self.claim(old)
        self.assertIsNone(self.state()["binding"]["pending_name"])
        self.claim(new["code"], group_name="第二个群")
        self.assertEqual(self.state()["binding"]["pending_name"], "第二个群")
        self.clock.return_value += timedelta(minutes=5)
        self.assertEqual(self.state()["binding"], NO_BINDING)
        self.assertEqual(self.confirm(new, "已过期").status_code, 409)
        expired = self.post("/binding").get_json()["code"]
        self.clock.return_value += timedelta(minutes=6)
        self.claim(expired)
        self.assertIsNone(QQBot.query.one().pending_openid)
        self.assertEqual(QQGroup.query.count(), 0)

    def test_simultaneous_claims_cannot_replace_the_winning_group(self):
        self.configure()
        binding = self.post("/binding").get_json()
        start = Barrier(2)

        def claim(openid):
            with self.app.app_context():
                start.wait(timeout=5)
                self.claim(binding["code"], openid)
                return QQBot.query.one().pending_openid

        with ThreadPoolExecutor(2) as pool:
            winners = list(pool.map(claim, ["first", "second"]))
        self.assertIn(winners[0], {"first", "second"})
        self.assertEqual(winners[0], winners[1])
        self.assertEqual(self.confirm(binding, "确认").status_code, 200)
        self.assertEqual(QQGroup.query.one().openid, winners[0])

    def targets(self):
        first = SteamTarget(steamid="76561198000000001", persona_name=" 公开昵称 ")
        second = SteamTarget(steamid="76561198000000002")
        db.session.add_all([
            Subscription(user=self.user, target=first, remark="私人备注"),
            Subscription(user=self.admin, target=first, remark="管理备注"),
            Subscription(user=self.user, target=second, remark="另一备注"),
        ])
        db.session.commit()
        return first.id, second.id

    def selected(self, *ids):
        return [dict(id=i, steamid=db.session.get(SteamTarget, i).steamid) for i in ids]

    def test_settings_cover_all_monitors_without_remarks_or_scan_changes(self):
        self.configure()
        first, second = self.targets()
        gid = self.bind()
        self.assertEqual(self.state()["targets"], [
            dict(id=second, name="76561198000000002", steamid="76561198000000002"),
            dict(id=first, name="公开昵称", steamid="76561198000000001"),
        ])
        self.assertEqual(self.put(gid, name="黄锁群", notify_added=False,
                                  notify_removed=False, targets=self.selected(second, first, first)).get_json(), {"ok": True})
        self.assertEqual(self.put(gid, notify_protected=True).get_json(), {"ok": True})
        group = self.state()["groups"][0]
        self.assertEqual(group, dict(id=gid, name="黄锁群", enabled=True, can_send=None,
                                     notify_added=False, notify_removed=False, notify_protected=True,
                                     target_ids=[first, second]))
        for changes in ({"enabled": "false"}, {"notify_added": 1}, {"name": " "},
                        {"name": "x" * 129}, {"target_ids": [first]}, {"targets": [first]},
                        {"targets": [{"id": first}]}, {"targets": [{"id": True, "steamid": "1"}]},
                        {"targets": [{"id": 2**63, "steamid": "1"}]}, {"targets": "1"},
                        {"can_send": True}, {"openid": "fake"}):
            result = self.put(gid, **changes)
            self.assertEqual(result.status_code, 400, changes)
            self.assertIn("error", result.get_json())
        self.assertEqual(self.state()["groups"][0], group)
        self.assertEqual(self.put(gid, targets=[]).status_code, 200)
        self.assertEqual(QQSubscription.query.count(), 0)
        self.assertEqual(Subscription.query.count(), 3)
        self.assertEqual(ScanJob.query.count(), 0)
        self.assertEqual(QuotaUsage.query.count(), 0)
        self.assertEqual(self.put(999, enabled=False).status_code, 404)

    def add_delivery(self, gid, key, target_id=None, **values):
        row = QQDelivery(group_id=gid, event_key=key, target_id=target_id,
                         content="测试消息" if target_id is None else "库存新增 1 件",
                         kind="test" if target_id is None else "change", created_at=NOW, **values)
        db.session.add(row)
        return row

    def test_deleted_or_reused_target_rejects_entire_edit_until_reselected(self):
        self.configure()
        gid = self.bind()
        first, second = self.targets()
        self.assertEqual(self.put(gid, targets=self.selected(first)).status_code, 200)
        queued = self.add_delivery(gid, "keep", first)
        db.session.commit()
        before = self.state()["groups"]
        selection = self.selected(second)
        self.assertTrue(delete_monitor(self.user, db.session.get(SteamTarget, second)))

        def assert_rejected():
            result = self.put(gid, name="修改", enabled=False, targets=selection)
            self.assertEqual(result.status_code, 409)
            self.assertIn("重新选择", result.get_json()["error"])
            self.assertEqual(self.state()["groups"], before)
            self.assertEqual(queued.status, "pending")

        assert_rejected()
        new = SteamTarget(steamid="76561199999999999")
        db.session.add(Subscription(user=self.admin, target=new))
        db.session.commit()
        self.assertEqual(new.id, second)
        assert_rejected()
        self.assertEqual(self.put(gid, target_ids=[second]).status_code, 400)
        self.assertEqual(self.state()["groups"], before)
        self.assertEqual(self.put(gid, targets=self.selected(second)).status_code, 200)
        self.assertEqual(QQSubscription.query.one().target_id, new.id)
        self.assertEqual(queued.status, "cancelled")

    def test_pending_changes_cancelled_only_for_affected_subscriptions(self):
        self.configure()
        first, second = self.targets()
        gid, other = self.bind(), self.bind("other")
        self.put(gid, targets=self.selected(first, second))
        self.put(other, targets=self.selected(first))
        removed = self.add_delivery(gid, "remove", first)
        retained = self.add_delivery(gid, "retain", second)
        elsewhere = self.add_delivery(other, "other", first)
        history = self.add_delivery(gid, "sent", first, status="sent", sent_at=NOW)
        db.session.commit()
        self.assertEqual(self.put(gid, targets=self.selected(second)).status_code, 200)
        self.assertEqual(removed.status, "cancelled")
        self.assertEqual(retained.status, "pending")
        self.assertEqual(self.put(gid, enabled=False).status_code, 200)
        self.assertEqual(retained.status, "cancelled")
        self.assertEqual(elsewhere.status, "pending")
        self.assertEqual(history.status, "sent")
        self.assertEqual(self.client.delete(f"{URL}/groups/{gid}", headers=self.headers).status_code, 200)
        self.assertEqual(QQSubscription.query.one().group_id, other)
        self.assertEqual(QQDelivery.query.one().group_id, other)

    def test_proactive_permission_is_separate_from_receive_scope_and_group_enabled(self):
        self.configure()
        gid = self.bind()
        queued = self.add_delivery(gid, "test")
        db.session.commit()

        def change(value):
            qq_admin.handle_qq_event("GROUP_BOT_PROACTIVE_MSG_CHANGE", {
                "group_openid": OPENID, "bot_openid": "bot", "op_member_openid": "operator",
                "timestamp": 1796119332, "allow_proactive_msg": value,
                "previous_allow_proactive_msg": not value,
            })

        change(False)
        self.assertIs(self.state()["groups"][0]["can_send"], False)
        self.assertTrue(self.state()["groups"][0]["enabled"])
        self.assertEqual(queued.status, "cancelled")
        self.assertEqual(self.post(f"/groups/{gid}/test").status_code, 409)
        self.enqueue.assert_not_called()
        change("true")
        qq_admin.handle_qq_event("GROUP_BOT_RECV_SCOPE_CHANGE", {
            "group_openid": OPENID, "recv_msg_setting": "all",
        })
        self.assertIs(self.state()["groups"][0]["can_send"], False)
        self.put(gid, enabled=False)
        change(True)
        group = self.state()["groups"][0]
        self.assertIs(group["can_send"], True)
        self.assertFalse(group["enabled"])

    def test_removal_clears_confirmed_and_pending_groups(self):
        self.configure()
        gid = self.bind()
        binding = self.post("/binding").get_json()
        self.claim(binding["code"], "pending")
        qq_admin.handle_qq_event("GROUP_DEL_ROBOT", {"group_openid": "pending"})
        self.assertEqual(self.confirm(binding, "不再入群").status_code, 409)
        self.assertEqual(QQGroup.query.one().id, gid)
        for _ in range(2):
            qq_admin.handle_qq_event("GROUP_DEL_ROBOT", {
                "group_openid": OPENID, "timestamp": 1784570535, "op_member_openid": "operator",
            })
        self.assertEqual(self.state()["groups"], [])
        self.assertEqual(self.post(f"/groups/{gid}/test").status_code, 404)
        self.enqueue.assert_not_called()

    def test_manual_queue_and_group_filtered_paginated_history(self):
        self.configure()
        gid, other = self.bind(), self.bind("other", "其他群")
        first, _ = self.targets()
        self.add_delivery(gid, "sent", first, status="sent", sent_at=NOW)
        self.add_delivery(gid, "failed", first, status="failed", error="发送失败")
        self.add_delivery(other, "other")
        db.session.commit()
        self.enqueue.side_effect = lambda group: self.add_delivery(group.id, "manual")
        delivery = self.post(f"/groups/{gid}/test").get_json()
        self.enqueue.assert_called_once_with(db.session.get(QQGroup, gid))
        db.session.remove()
        self.assertEqual(QQDelivery.query.count(), 4)
        history = self.client.get(URL + "/deliveries").get_json()
        self.assertEqual(history["total"], 4)
        self.assertEqual(history["page_size"], 2)
        self.assertEqual(history["page"], 1)
        self.assertEqual(history["items"][0], {
            "id": delivery["id"], "group_id": gid, "group_name": "饰品群", "kind": "test",
            "status": "pending", "content": "测试消息", "error": None,
            "created_at": "2026-12-22T15:00:00+08:00", "sent_at": None,
        })
        self.assertEqual(history["items"][1]["group_name"], "其他群")
        path = f"{URL}/deliveries?group_id={gid}"
        filtered = self.client.get(path).get_json()
        self.assertEqual(filtered["total"], 3)
        self.assertEqual(filtered["items"][1]["error"], "发送失败")
        last = self.client.get(path + "&page=2").get_json()
        self.assertEqual(last["page"], 2)
        self.assertEqual(len(last["items"]), 1)
        self.assertEqual(last["items"][0]["sent_at"], "2026-12-22T15:00:00+08:00")
        self.assertEqual(self.client.get(URL + "/deliveries?group_id=no").status_code, 400)
