"""通过内存库验证列表、库存明细和新增展开使用同一批可见扫描。"""
import unittest
from datetime import timedelta
from unittest import mock

from sqlalchemy import event

from cs2_inventory import inventory_cards
from cs2_inventory.database import db
from cs2_inventory.models import (
    ScanBatch,
    ScanJob,
    SteamTarget,
    Subscription,
    beijing_iso,
)
from cs2_inventory.services import monitor_public, target_public
from tests import test_api_inventory as fixtures
from tests import test_scan_list_sync as scans
from tests.test_admin_scans import START
from tests.test_admin_target_cards import snapshot


class InventoryCardTests(unittest.TestCase):
    tearDown = fixtures.ApiInventoryTests.tearDown
    client = fixtures.ApiInventoryTests.client
    extra = scans.ScanListTests.extra

    def setUp(self):
        fixtures.ApiInventoryTests.setUp(self)
        self.sub = Subscription(user=self.admin, target=self.target, remark="个人备注")
        db.session.add(self.sub)
        db.session.commit()
        self.tid = self.target.id
        self.scopes = ["/api/monitors", "/api/admin/targets", f"/api/admin/targets?subscriber_id={self.user.id}"]

    def regular(self, when, protected, ordinary, slot=None, partial=False):
        row = snapshot(self.target, when, protected, ordinary, partial=partial, scheduled=False)
        row.scheduled_slot = slot
        self.target.last_scan_at = when
        self.target.scan_status = "partial" if partial else "ready"
        if not partial:
            self.target.last_success_at = when
        db.session.commit()
        return row

    def test_all_scopes_use_viewer_authority_and_same_calendar_baselines(self):
        public = self.regular(START, 1, 2, "2026-12-22-R2")
        self.extra(self.target, -7 * 1440, 1, 5)
        self.extra(self.target, -1440, 2, 5)
        self.extra(self.target, 30, 3, 5)
        self.extra(self.target, 45, 4, 6, status="failed")
        db.session.commit()
        client = self.client(self.admin)
        detail = client.get(f"/api/monitors/{self.tid}").get_json()
        self.assertEqual(detail["protected_additions"], {"1": 1, "7": 2})
        for path in self.scopes:
            with self.subTest(path=path):
                card = client.get(path).get_json()["items"][0]
                self.assertEqual(card["latest"]["id"], detail["snapshot"]["id"])
                self.assertEqual(card["last_success_at"], detail["snapshot"]["scanned_at"])
                self.assertEqual(card["last_scan_at"], detail["snapshot"]["scanned_at"])
                for field in ("total_items", "item_types", "protected_additions", "last_complete_snapshot_at"):
                    self.assertEqual(card[field], detail[field])
                self.assertEqual(card["inventory_sections"], detail["monitor"]["inventory_sections"])
        for prefix in ("/api/monitors", "/api/admin/targets"):
            for period, count in (("1", 1), ("7", 2)):
                report = client.get(f"{prefix}/{self.tid}/protected-additions?days={period}").get_json()
                self.assertEqual((report["total"], report["state"]), (count, "ready"))
                self.assertEqual(report["observed_at"], detail["snapshot"]["scanned_at"])
        for viewer, path in ((self.user, self.scopes[0]), (self.other_admin, self.scopes[1])):
            card = self.client(viewer).get(path).get_json()["items"][0]
            self.assertEqual(card["latest"]["id"], public.id)
            self.assertEqual(card["total_items"], 3)
            self.assertEqual(card["protected_additions"], {"1": None, "7": None})

    def test_newer_partial_keeps_one_section_and_tie_prefers_regular(self):
        self.extra(self.target, 30, 3, 5)
        self.regular(START + timedelta(minutes=60), 11, 0, "2026-12-22-R3", partial=True)
        client = self.client(self.admin)
        for path in self.scopes:
            card = client.get(path).get_json()["items"][0]
            self.assertEqual(card["total_items"], 8)
            self.assertEqual(card["inventory_sections"]["protected"]["total_items"], 11)
            self.assertEqual(card["inventory_sections"]["other"]["total_items"], 5)
            self.assertFalse(card["sections_same_complete_round"])
            self.assertEqual(card["last_scan_at"], beijing_iso(START + timedelta(minutes=60)))
        self.extra(self.target, 90, 6, 5)
        regular = self.regular(START + timedelta(minutes=90), 4, 6, "2026-12-22-R5")
        self.assertEqual(target_public(self.target, user=self.admin)["latest"]["id"], regular.id)

    def test_hidden_rounds_cannot_advance_public_clocks_or_erase_failure(self):
        self.regular(START, 1, 2)
        sub = Subscription.query.filter_by(target_id=self.tid, user_id=self.user.id).one()
        card = monitor_public(sub, self.user)
        self.assertEqual(card["scan_status"], "pending")
        for field in ("latest", "last_success_at", "last_scan_at", "total_items"):
            self.assertIsNone(card[field])
        stamp = START + timedelta(minutes=15)
        self.regular(stamp, 2, 3, "2026-12-22-R2")
        self.regular(START + timedelta(minutes=30), 10, 15)
        card = target_public(self.target, user=self.other_admin)
        self.assertEqual((card["total_items"], card["last_success_at"]), (5, beijing_iso(stamp)))
        self.assertEqual(card["last_scan_at"], beijing_iso(stamp))
        failure = START + timedelta(hours=6)
        batch = ScanBatch(kind="daily", slot_key="2026-12-22-R3")
        db.session.add(batch)
        db.session.flush()
        db.session.add(ScanJob(target_id=self.tid, steamid=self.target.steamid, kind="daily_light",
                               status="failed", batch_id=batch.id, finished_at=failure))
        self.target.scan_status, self.target.last_error, self.target.last_scan_at = "failed", "扫描失败", failure
        db.session.commit()
        card = monitor_public(sub, self.user)
        self.assertEqual((card["scan_status"], card["last_scan_at"]), ("failed", beijing_iso(failure)))
        self.assertEqual((card["total_items"], card["last_success_at"]), (5, beijing_iso(stamp)))

    def test_extra_queries_are_bounded_to_page_and_selected_days(self):
        second = SteamTarget(steamid="76561198000000002")
        db.session.add(Subscription(user=self.admin, target=second))
        db.session.flush()
        for target in (self.target, second):
            for minute in (-10080, -1440, -1425, -1410, 15, 30, 45):
                self.extra(target, minute, 3, 5)
        db.session.commit()
        client = self.client(self.admin)
        steamid = self.target.steamid
        statements = []

        def capture(_conn, _cursor, statement, *_args):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", capture)
        try:
            for path in self.scopes[:2]:
                statements.clear()
                client.get(path, query_string={"q": steamid})
                one = len(statements)
                statements.clear()
                with mock.patch.object(inventory_cards, "_extra_snapshot", wraps=inventory_cards._extra_snapshot) as read:
                    rows = client.get(path).get_json()["items"]
                    self.assertEqual(len(rows), 2)
                    self.assertEqual(read.call_count, 6)
                    self.assertEqual(len(statements), one)
        finally:
            event.remove(db.engine, "before_cursor_execute", capture)

    def test_attention_query_count_is_independent_of_matching_warehouse_count(self):
        second = SteamTarget(steamid="76561198000000002")
        db.session.add(Subscription(user=self.user, target=second))
        batch = ScanBatch(kind="daily", slot_key="2026-12-22-R3")
        db.session.add(batch)
        db.session.flush()
        for target in (self.target, second):
            db.session.add(ScanJob(target_id=target.id, steamid=target.steamid, kind="daily_light",
                                   status="failed", batch_id=batch.id, finished_at=START))
        db.session.commit()
        client, steamid = self.client(self.user), self.target.steamid
        statements = []

        def capture(_conn, _cursor, statement, *_args):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", capture)
        try:
            counts = []
            for term, expected in ((steamid, 1), ("", 2)):
                statements.clear()
                response = client.get("/api/monitors", query_string={"warehouse_filter": "attention", "q": term})
                self.assertEqual(response.json["total"], expected)
                counts.append(len(statements))
            self.assertEqual(counts[0], counts[1])
        finally:
            event.remove(db.engine, "before_cursor_execute", capture)

    def test_grace_view_stops_at_the_last_visible_scheduled_round(self):
        self.user.account_kind = "customer"
        self.user.plan = "monthly"
        self.user.activation_expires_at = START + timedelta(minutes=30)
        self.regular(START, 1, 2, "2026-12-22-R2")
        self.regular(START + timedelta(minutes=10), 4, 6)
        self.regular(START + timedelta(hours=6), 7, 8, "2026-12-22-R3")
        with mock.patch("cs2_inventory.entitlements.utcnow", return_value=START + timedelta(days=1)):
            client = self.client(self.user)
            card = client.get("/api/monitors").get_json()["items"][0]
            self.assertEqual(client.get("/api/monitors?order=recent_scan").status_code, 400)
        self.assertEqual((card["total_items"], card["last_success_at"]), (3, beijing_iso(START)))

    def test_recent_scan_uses_only_visible_clocks_in_all_scopes(self):
        self.target.created_at = START - timedelta(days=3)
        self.regular(START, 1, 2, "2026-12-22-R2")
        self.regular(START + timedelta(minutes=40), 2, 3)  # 未公开，普通账号的顺序不能改变。
        second = SteamTarget(steamid="76561198000000002", created_at=START - timedelta(days=2))
        third = SteamTarget(steamid="76561198000000003", created_at=START - timedelta(days=1))
        for target in (second, third):
            for viewer in (self.admin, self.user):
                db.session.add(Subscription(user=viewer, target=target))
        db.session.flush()
        second.last_scan_at = second.last_success_at = START + timedelta(minutes=20)
        snapshot(second, second.last_success_at, 3, 4)
        self.extra(second, 10, 4, 5)
        self.extra(self.target, 60, 5, 6)
        self.extra(third, 55, 4, 5)  # 尚未有基础扫描。
        self.extra(second, 75, 1, 2, status="failed")
        self.extra(second, 80, 1, 2, coverage="partial")
        db.session.commit()
        first, middle, last = self.tid, second.id, third.id
        for viewer, paths, expected in (
            (self.admin, self.scopes, [first, last, middle]),
            (self.other_admin, self.scopes[1:], [middle, first, last]),
            (self.user, self.scopes[:1], [middle, first, last]),
        ):
            client = self.client(viewer)
            for path in paths:
                with self.subTest(viewer=viewer.username, path=path):
                    url = path + ("&" if "?" in path else "?") + "order=recent_scan"
                    recent = client.get(url).get_json()["items"]
                    self.assertEqual([card["id"] for card in recent], expected)
                    default = client.get(path).get_json()["items"]
                    self.assertEqual([card["id"] for card in default], [last, middle, first])
