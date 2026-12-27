"""跨页黄锁汇总使用本人的可见分区，未知、零件和管理员加扫分别核对。"""
import gzip
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import (
    ScanJob,
    SteamTarget,
    Subscription,
    SubscriptionScan,
    User,
    utcnow,
)
from cs2_inventory.warehouse import WarehouseMark
from tests.session_fixture import sign_in_fixture
from tests.test_admin_target_cards import snapshot
from tests.test_admin_workspace import MEMBER, fixture


class WarehouseTotalsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = fixture(Path(self.temp.name))
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.member = User.query.filter_by(username=MEMBER).one()
        self.admin = User.query.filter_by(username="cs2inventory_admin").one()
        self.mine = self.app.test_client()
        self.all = self.app.test_client()
        sign_in_fixture(self.mine, self.member)
        sign_in_fixture(self.all, self.admin)
        self.targets = SteamTarget.query.order_by(SteamTarget.id).limit(25).all()
        self.now = utcnow().replace(hour=6, minute=5)
        self.subs = []
        for i, target in enumerate(self.targets):
            sub = Subscription(target=target, user=self.member, remark=f"收藏 {i}",
                               created_at=self.now - timedelta(days=3, minutes=i))
            self.subs.append(sub)
            db.session.add(sub)
        db.session.commit()

    def tearDown(self):
        db.session.remove()
        db.engine.dispose()
        self.ctx.pop()
        self.temp.cleanup()

    def listing(self, *, admin=False, **params):
        api = "/api/admin/targets" if admin else "/api/monitors"
        req = (self.all if admin else self.mine).get(api, query_string={"include_protected_summary": 1, **params})
        self.assertEqual(req.status_code, 200, req.get_data(as_text=True)[:160])
        return req.json

    def test_whole_scope_zeros_unknown_pages_and_personal_order(self):
        for i, target in enumerate(self.targets[:-1]):
            snapshot(target, self.now, 0 if i == 4 else i+1, 2)
        db.session.commit()
        page = self.listing(page=2)
        self.assertEqual([row["id"] for row in page["items"]], [t.id for t in self.targets[20:]])
        expected = dict(accounts=23, items=sum(range(1, 25))-5, observed=24, total=25)
        self.assertEqual(page["protected_summary"], expected)
        filtered = self.listing(warehouse_filter="protected", page=2)
        self.assertEqual(filtered["protected_summary"], expected)
        self.assertEqual(filtered["total"], 23)
        self.assertEqual(len(filtered["items"]), 3)
        self.assertTrue(all(x["inventory_sections"]["protected"]["total_items"] for x in filtered["items"]))
        self.assertEqual(self.listing(q="收藏 4")["protected_summary"], dict(accounts=0, items=0, observed=1, total=1))
        self.assertEqual(self.listing(q="收藏 24")["protected_summary"], dict(accounts=0, items=0, observed=0, total=1))
        self.assertEqual(self.listing(q="无此项")["protected_summary"], dict(accounts=0, items=0, observed=0, total=0))

    def test_scope_respects_tags_chosen_subscriber_and_private_snapshots(self):
        first, second, third = self.targets[:3]
        for i, target in enumerate([first, second, third]):
            snapshot(target, self.now-timedelta(days=1), i+1, 0)
        snapshot(first, self.now, 12, 1, partial=True, scheduled=False)
        initial = snapshot(second, self.now, 8, 2, scheduled=False)
        job = ScanJob(kind="initial", steamid=second.steamid, target_id=second.id,
                      requested_by=self.member.id, status="completed", finished_at=self.now)
        db.session.add(job)
        db.session.flush()
        db.session.add(SubscriptionScan(subscription_id=self.subs[1].id, job_id=job.id, snapshot_id=initial.id))
        db.session.add(WarehouseMark(user_id=self.member.id, target_id=second.id, kind="tag", label="短期"))
        extra = [{"asset_key": "example", "name": "测试", "amount": 20, "is_trade_protected": True}]
        db.session.add(AdminScanRun(target_id=third.id, scheduled_at=self.now, finished_at=self.now,
                                    status="success", total_items=20, item_types=1, coverage="complete",
                                    payload_gzip=gzip.compress(json.dumps(extra).encode())))
        db.session.commit()
        member = self.listing()
        self.assertEqual(member["protected_summary"]["items"], 1+8+3)
        self.assertEqual(self.listing(tag="短期")["protected_summary"], dict(items=8, accounts=1, observed=1, total=1))
        admin = self.listing(admin=True, subscriber_id=self.member.id, warehouse_filter="protected")
        self.assertEqual(admin["protected_summary"], dict(items=12+8+20, accounts=3, observed=3, total=25))
        self.assertEqual(sum(i["inventory_sections"]["protected"]["total_items"] for i in admin["items"]), 40)
        self.assertEqual(self.listing(admin=True, subscriber_id=self.admin.id)["protected_summary"]["total"], 0)

    def test_admin_extra_supersedes_whole_round_but_not_newer_independent_partition(self):
        for i, target in enumerate(self.targets[:2]):
            ordinary = snapshot(target, self.now-timedelta(minutes=1), 2, 0, partial=bool(i))
            payload = json.loads(gzip.decompress(ordinary.payload_gzip))
            # 分区与应用服务器的时钟略有偏差，完整结果不能拆成两个来源。
            portion = payload["quality"]["api_contexts"]["protected"]
            portion["scanned_at"] = (self.now+timedelta(seconds=5)).isoformat()
            ordinary.payload_gzip = gzip.compress(json.dumps(payload).encode())
            extra = [{"asset_key": "new", "name": "测试", "amount": 5, "is_trade_protected": True}]
            db.session.add(AdminScanRun(target_id=target.id, scheduled_at=self.now, finished_at=self.now,
                                        status="success", total_items=5, item_types=1, coverage="complete",
                                        payload_gzip=gzip.compress(json.dumps(extra).encode())))
        db.session.commit()
        admin = self.listing(admin=True, subscriber_id=self.member.id, warehouse_filter="protected")
        per_target = {i["id"]: i["inventory_sections"]["protected"]["total_items"] for i in admin["items"]}
        self.assertEqual(per_target, {self.targets[0].id: 5, self.targets[1].id: 2})
        self.assertEqual(admin["protected_summary"]["items"], sum(per_target.values()))
        self.assertEqual(self.listing()["protected_summary"]["items"], 4)

    def test_category_totals_and_only_locked_are_both_scoped_before_paging(self):
        for index, count in enumerate((12, 3, 0)):
            target = self.targets[index]
            snapshot(target, self.now, count, 1)
            if index == 0:
                db.session.add(Subscription(target_id=target.id, user_id=self.admin.id))
                continue
            for kind in ("favorite", "pinned"):
                db.session.add(WarehouseMark(user_id=self.member.id, target_id=target.id, kind=kind, label=""))
        db.session.commit()
        expected = dict(accounts=1, items=3, observed=2, total=2)
        for category in ("favorite", "pinned"):
            result = self.listing(warehouse_filter=category)
            self.assertEqual(result["protected_summary"], expected)
            self.assertEqual(result["total"], 2)
            filtered = self.listing(warehouse_filter=category, protected_only=1)
            self.assertEqual(filtered["protected_summary"], expected)
            self.assertEqual([row["id"] for row in filtered["items"]], [self.targets[1].id])
        attention = self.listing(warehouse_filter="attention")
        self.assertEqual(attention["protected_summary"], dict(accounts=0, items=0, observed=0, total=0))
        unowned = self.listing(admin=True, subscriber_id=self.member.id, warehouse_filter="not_mine")
        self.assertEqual(unowned["protected_summary"], dict(accounts=1, items=3, observed=2, total=24))
        self.assertEqual(self.listing(protected_only=1)["total"], self.listing(warehouse_filter="protected")["total"])

    def test_latest_missing_protected_uses_previous_visible_section_and_preserves_zero(self):
        for position, count in enumerate((7, 0, None)):
            target = self.targets[position]
            if count is not None:
                snapshot(target, self.now - timedelta(days=2), count, 1)
            # 其他人的首扫不会成为当前登录人的回查来源。
            snapshot(target, self.now - timedelta(days=1), 90, 3, scheduled=False)
            partial = snapshot(target, self.now, 0, 3, partial=True)
            payload = json.loads(gzip.decompress(partial.payload_gzip))
            payload["quality"]["api_contexts"]["protected"].update(complete=False, displayable=False)
            partial.payload_gzip = gzip.compress(json.dumps(payload).encode())
        db.session.commit()
        result = self.listing(warehouse_filter="protected")
        self.assertEqual(result["protected_summary"], dict(items=7, accounts=1, observed=2, total=25))
        self.assertEqual([row["id"] for row in result["items"]], [self.targets[0].id])
        self.assertEqual(result["items"][0]["inventory_sections"]["protected"]["total_items"], 7)
        admin = self.listing(admin=True, subscriber_id=self.member.id, warehouse_filter="protected")
        self.assertEqual(admin["protected_summary"], dict(items=270, accounts=3, observed=3, total=25))

    def test_grace_freezes_counts_and_expiry_hides_them(self):
        now = utcnow()
        snapshot(self.targets[0], self.now-timedelta(days=2), 4, 4)
        snapshot(self.targets[0], self.now, 8, 2)
        self.member.account_kind = "customer"
        self.member.plan = "monthly"
        self.member.activation_expires_at = min(now, self.now) - timedelta(hours=1)
        db.session.commit()
        self.assertEqual(self.listing(warehouse_filter="protected")["protected_summary"]["items"], 4)
        self.member.activation_expires_at = now-timedelta(days=60)
        db.session.commit()
        self.assertEqual(self.listing()["protected_summary"], dict(items=0, accounts=0, observed=0, total=0))
