"""共享仓库列表、个人分组、批量操作及保护明细权限。"""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from cs2_inventory.database import db
from cs2_inventory.models import ScanJob, SteamTarget, Subscription, User, utcnow
from cs2_inventory.services import state_set
from cs2_inventory.warehouse import WarehouseMark
from tests.test_admin_workspace import ADMIN, MEMBER, PASSWORD, fixture

OWNER = "cs2inventory_admin"
MARKS = "/api/warehouse/marks"
SUBSCRIBE = "/api/warehouse/subscriptions"
TAGS = "/api/warehouse/tags"


class WarehouseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = fixture(Path(self.directory.name))
        self.client = self.app.test_client()
        with self.app.app_context():
            person = User.query.filter_by(username=MEMBER).one()
            owner = User.query.filter_by(username=OWNER).one()
            owner.password_hash = person.password_hash
            self.member = person.id
            targets = SteamTarget.query.order_by(SteamTarget.id).all()
            self.ids = [row.id for row in targets]
            for target in targets[:-1]:
                db.session.add(Subscription(user_id=person.id, target_id=target.id, remark="客户备注"))
            targets[0].scan_status = "private"
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.directory.cleanup()

    def login(self, name):
        csrf = self.client.get("/api/bootstrap").json["csrf_token"]
        result = self.client.post("/api/auth/login", json={"username": name, "password": PASSWORD},
                                  headers={"X-CSRF-Token": csrf})
        self.assertEqual(result.status_code, 200, result.json)
        self.headers = {"X-CSRF-Token": self.client.get("/api/bootstrap").json["csrf_token"]}

    def mark(self, ids, kind, enabled=True, label=""):
        return self.client.patch(MARKS, headers=self.headers,
                                 json={"target_ids": ids, "kind": kind, "enabled": enabled, "label": label})

    def test_marks_apply_to_whole_query_and_stay_private_across_shared_warehouses(self):
        self.login(MEMBER)
        first, second = self.ids[:2]
        self.assertEqual(self.mark([first], "pinned").status_code, 200)
        self.assertEqual(self.mark([second], "favorite").status_code, 200)
        tag = "黄锁_50% & 短线"
        self.assertEqual(self.mark([first, second, first], "tag", label=tag).json["count"], 2)
        all_rows = self.client.get("/api/monitors").json
        self.assertEqual(all_rows["items"][0]["id"], first)
        self.assertTrue(all_rows["items"][0]["marks"]["pinned"])
        self.assertEqual(self.client.get(TAGS).json["tags"], [tag])
        match = self.client.get("/api/monitors", query_string={"tag": tag, "warehouse_filter": "favorite"}).json
        self.assertEqual([x["id"] for x in match["items"]], [second])
        self.assertEqual(self.client.get("/api/monitors?warehouse_filter=attention").json["total"], 1)
        self.assertEqual(self.client.get("/api/monitors?warehouse_filter=not_mine").status_code, 400)
        self.assertEqual(self.client.get(TAGS + "?scope=all&user_id=1").status_code, 403)
        self.login(OWNER)
        self.assertEqual(self.client.get(TAGS).json["tags"], [])
        self.assertEqual(self.client.get("/api/admin/targets?warehouse_filter=pinned").json["total"], 0)
        self.assertEqual(self.mark([second, self.ids[-1]], "tag", label="重点").status_code, 200)
        self.assertEqual(self.mark([self.ids[-1]], "tag", label="未分配").status_code, 200)
        self.assertEqual(self.client.get(TAGS + f"?user_id={self.member}").json["tags"], ["重点"])
        result = self.client.get("/api/admin/targets", query_string={
            "tag": "重点", "subscriber_id": self.member, "q": "客户备注",
        }).json
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["marks"]["tags"], ["重点"])
        self.assertFalse(result["items"][0]["mine"])
        self.assertEqual(self.mark([second], "tag", False, "重点").status_code, 200)
        self.assertEqual(self.client.get(TAGS + f"?user_id={self.member}").json["tags"], [])

    def test_subscription_batch_is_atomic_and_never_triggers_scan_or_changes_others(self):
        self.login(OWNER)
        ids = self.ids[:2]
        url = "/api/admin/targets?warehouse_filter=not_mine"
        before = self.client.get(url).json["total"]
        self.assertEqual(self.client.post(SUBSCRIBE, headers=self.headers,
                                          json={"target_ids": ids + [99999]}).status_code, 404)
        self.assertEqual(self.client.get(url).json["total"], before)
        for added in (2, 0):
            self.assertEqual(self.client.post(SUBSCRIBE, headers=self.headers,
                                              json={"target_ids": ids}).json["added"], added)
        self.assertEqual(self.client.get(url).json["total"], before - 2)
        self.assertEqual(self.client.patch(f"/api/monitors/{ids[0]}", headers=self.headers,
                                           json={"remark": "个人备注"}).status_code, 200)
        row = self.client.get(f"/api/admin/targets?subscriber_id={self.member}&q=个人备注").json["items"][0]
        self.assertEqual((row["mine"], row["my_remark"], row["label"]), (True, "个人备注", "客户备注"))
        with self.app.app_context():
            self.assertEqual(ScanJob.query.count(), 0)
        for name in (MEMBER, ADMIN):
            self.login(name)
            self.assertEqual(self.client.post(SUBSCRIBE, headers=self.headers,
                                              json={"target_ids": ids}).status_code, 403)

    def test_invalid_payload_invisible_targets_and_membership_changes(self):
        self.login(MEMBER)
        first, last = self.ids[0], self.ids[-1]
        self.assertEqual(self.client.patch(MARKS, json={}).status_code, 400)
        for ids in ([], [True], [0], [1.5], ["1"], list(range(1, 502))):
            self.assertEqual(self.mark(ids, "pinned").status_code, 400)
        self.assertEqual(self.mark([first], "tag", label="\n").status_code, 400)
        self.assertEqual(self.mark([first, last], "favorite").status_code, 404)
        self.assertEqual(self.client.get("/api/monitors?warehouse_filter=favorite").json["total"], 0)
        self.assertEqual(self.client.get(f"/api/monitors/{last}/protected-additions").status_code, 404)
        own = f"/api/monitors/{first}/protected-additions"
        self.assertEqual(self.client.get(own + "?days=2").status_code, 400)
        self.assertEqual(self.client.get(own).json["state"], "no_observation")
        with self.app.app_context():
            state_set("maintenance", "1")
            db.session.commit()
        self.assertEqual(self.mark([first], "favorite").status_code, 423)
        with self.app.app_context():
            state_set("maintenance", "0")
            db.session.commit()
        self.assertEqual(self.mark([first], "favorite").status_code, 200)
        with self.app.app_context():
            member = db.session.get(User, self.member)
            member.account_kind = "customer"
            member.plan = "monthly"
            member.activation_expires_at = utcnow() - timedelta(hours=1)
            db.session.commit()
        self.assertEqual(self.mark([first], "pinned").status_code, 403)
        self.assertEqual(self.client.get("/api/monitors?warehouse_filter=attention").status_code, 400)
        with self.app.app_context():
            db.session.delete(db.session.get(SteamTarget, first))
            db.session.commit()
            self.assertEqual(WarehouseMark.query.count(), 0)
