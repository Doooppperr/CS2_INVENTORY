"""仓库卡片只读取每个目标最新的完整加扫，不将私有结果写入公共库存。"""
import gzip
import json
import unittest
from datetime import timedelta
from unittest import mock

from sqlalchemy import event

from cs2_inventory import admin_scans
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import SteamTarget
from tests import test_api_inventory as fixtures
from tests.test_admin_scans import START, URL


class ScanListTests(unittest.TestCase):
    setUp = fixtures.ApiInventoryTests.setUp
    tearDown = fixtures.ApiInventoryTests.tearDown
    client = fixtures.ApiInventoryTests.client

    def extra(self, target, minute, locked, other, **changes):
        finished = START + timedelta(minutes=minute)
        assets = [
            dict(asset_key=str(i), name="测试", amount=n, is_trade_protected=(i == 1))
            for i, n in enumerate((locked, other), 1) if n
        ]
        values = dict(
            target_id=target.id, scheduled_at=finished - timedelta(seconds=5), finished_at=finished,
            status="success", coverage="complete", total_items=locked + other, item_types=int(bool(assets)),
            payload_gzip=gzip.compress(json.dumps(assets).encode()),
        )
        db.session.add(AdminScanRun(**(values | changes)))

    def test_card_counts_are_batched_and_optional(self):
        other = SteamTarget(steamid="76561198000000002")
        db.session.add(other)
        db.session.flush()
        self.extra(self.target, 30, 3, 5)
        self.extra(self.target, 15, 8, 8)  # 写入顺序与完成时间相反。
        self.extra(self.target, 45, 4, 6, coverage="partial")
        self.extra(self.target, 60, 1, 2, status="failed")
        self.extra(other, 60, 0, 0)
        db.session.commit()
        url = f"{URL}?target_ids={self.target.id},{other.id}"
        client = self.client(self.admin)
        with mock.patch.object(admin_scans, "_protected_items", wraps=admin_scans._protected_items) as read:
            default = client.get(url).get_json()["plans"]
            self.assertNotIn("protected_items", default[0]["latest_success"])
            read.assert_not_called()
            queries = []

            def log(_conn, _cursor, statement, *_args):
                if "admin_scan_runs" in statement:
                    queries.append(statement)

            event.listen(db.engine, "before_cursor_execute", log)
            try:
                one, two = client.get(url + "&include_counts=1").get_json()["plans"]
            finally:
                event.remove(db.engine, "before_cursor_execute", log)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(len(queries), 2)  # Latest status and latest success, no per-row SELECT.
        self.assertEqual(one["latest"]["status"], "failed")
        self.assertEqual(one["latest_success"]["total_items"], 8)
        self.assertEqual(one["latest_success"]["protected_items"], 3)
        self.assertEqual(two["latest_success"]["total_items"], 0)
        self.assertEqual(two["latest_success"]["protected_items"], 0)
        for user in (self.other_admin, self.user):
            self.assertEqual(self.client(user).get(url + "&include_counts=1").status_code, 403)

    def test_corrupt_archive_cannot_supply_inventory_counts(self):
        self.extra(self.target, 30, 3, 5, payload_gzip=b"damaged")
        db.session.commit()
        url = f"{URL}?target_ids={self.target.id}&include_counts=1"
        client = self.client(self.admin)
        plan = client.get(url).get_json()["plans"][0]
        self.assertIsNone(plan["latest_success"]["protected_items"])
        self.extra(self.target, 45, 3, 5, total_items=200)
        db.session.commit()
        plan = client.get(url).get_json()["plans"][0]
        self.assertIsNone(plan["latest_success"]["protected_items"])
