"""管理员最新轮次按真实时间合并加扫，定时筛选和订阅用户互不影响。"""

import gzip
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import event

from cs2_inventory import protected_extra_feed
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import SteamTarget
from cs2_inventory.unified import evidence_json
from tests import test_protected_feed as fixtures
from tests.test_api_inventory import ordinary, protected


class ProtectedExtraFeedTests(unittest.TestCase):
    setUp = fixtures.ProtectedFeedTests.setUp
    tearDown = fixtures.ProtectedFeedTests.tearDown
    query = fixtures.ProtectedFeedTests.query
    client = fixtures.ProtectedFeedTests.client
    get = fixtures.ProtectedFeedTests.get
    revision = fixtures.ProtectedFeedTests.revision
    scheduled_job = fixtures.ProtectedFeedTests.scheduled_job
    snapshot = fixtures.ProtectedFeedTests.snapshot
    job = fixtures.ProtectedFeedTests.job

    def extra(self, offset, ids, *, status="success", coverage="complete"):
        stamp = fixtures.NOW + timedelta(hours=offset)
        result, _ = self.query(first=[row for key in ids for row in protected(key)], second=ordinary(()))
        assets = [dict(asset, evidence_json=evidence_json(asset)) for asset in result["_api_assets"]]
        run = AdminScanRun(
            target_id=self.target.id, scheduled_at=stamp - timedelta(minutes=1), finished_at=stamp,
            status=status, coverage=coverage, total_items=len(assets), item_types=1,
            payload_gzip=gzip.compress(json.dumps(assets).encode()),
        )
        db.session.add(run)
        db.session.commit()

    def test_newer_extra_affects_only_super_admin_latest_and_revision(self):
        self.job(-15, "R2", protected("101"))
        user_before, admin_before = self.get(), self.revision(self.admin)
        self.extra(-13, ["101", "104"], status="failed")
        self.extra(-11, ["101", "104"], coverage="partial")
        self.assertEqual(self.revision(self.admin), admin_before)
        self.extra(-10, ["101", "102", "103"])
        self.assertEqual(self.get(), user_before)
        self.assertNotEqual(self.revision(self.admin), admin_before)
        for args in ("", "?date=recent", "?date=2026-11-19&slot=latest"):
            data = self.get(args, self.admin)
            self.assertEqual(data["revision"], self.revision(self.admin))
            self.assertEqual(data["updated_at"], "2026-11-19T12:00:00+08:00")
            self.assertEqual(data["targets"][0]["baseline_at"], "2026-11-19T07:00:00+08:00")
            self.assertEqual(data["summary"]["added_units"], 2)
        self.assertIsNone(self.get("?slot=07", self.admin)["summary"]["added_units"])
        self.assertEqual(self.get("?scope=mine", self.admin)["summary"]["observed_accounts"], 0)

    def test_regular_after_extra_keeps_fixed_filter_unchanged(self):
        self.job(-15, "R2", protected("100"))
        self.extra(-10, ["100", "101"])
        self.job(-8, "R3", protected("100") + protected("101") + protected("103"))
        data = self.get("?date=recent", self.admin)
        self.assertEqual(data["targets"][0]["baseline_at"], "2026-11-19T12:00:00+08:00")
        self.assertEqual(data["summary"]["added_units"], 1)
        self.assertEqual(self.get("?slot=14", self.admin)["summary"]["added_units"], 2)
        self.assertEqual(self.get()["summary"]["added_units"], 2)

    def test_extra_only_across_midnight_and_preceding_day(self):
        self.extra(-24, ["101"])
        self.extra(-20, ["101", "102"])
        self.extra(-1, ["101", "102", "103"])
        data = self.get("?date=2026-11-18", self.admin)
        self.assertEqual(data["updated_at"], "2026-11-18T22:00:00+08:00")
        self.assertIsNone(data["summary"]["added_units"])
        latest = self.get("?date=recent", self.admin)
        self.assertEqual(latest["date"], "2026-11-19")
        self.assertEqual(latest["targets"][0]["baseline_at"], "2026-11-19T02:00:00+08:00")
        self.assertEqual(latest["summary"]["added_units"], 1)
        self.assertEqual(self.get()["summary"]["observed_accounts"], 0)

    def test_corrupt_extra_does_not_displace_a_valid_regular_comparison(self):
        self.job(-15, "R2", protected("100"))
        self.extra(-11, ["100", "101"])
        AdminScanRun.query.one().payload_gzip = b"invalid"
        self.job(-8, "R3", protected("100") + protected("103"))
        latest = self.get(user=self.admin)
        self.assertEqual(latest["targets"][0]["baseline_at"], "2026-11-19T07:00:00+08:00")
        self.assertEqual(latest["summary"]["added_units"], 1)

    def test_extra_reads_are_batched_and_skip_unselected_payloads(self):
        def seed():
            self.extra(-15, ["101"])
            self.extra(-12, ["101", "102"])
            self.extra(-9, ["101", "102", "103"])

        client = self.client(self.admin)

        def measure(count):
            statements = []

            def capture(conn, cursor, statement, params, context, many):
                statements.append(statement)

            event.listen(db.engine, "before_cursor_execute", capture)
            try:
                with patch.object(protected_extra_feed, "_extra_snapshot",
                                  wraps=protected_extra_feed._extra_snapshot) as decode:
                    response = client.get(fixtures.ROUTE + "?date=recent")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json["summary"]["added_units"], count)
                self.assertEqual(decode.call_count, 2 * count)
                return len(statements)
            finally:
                event.remove(db.engine, "before_cursor_execute", capture)

        seed()
        one = measure(1)
        for index in range(2, 7):
            self.target = SteamTarget(steamid=f"7656119800000000{index}")
            db.session.add(self.target)
            db.session.flush()
            seed()
        self.assertLessEqual(measure(6), one)
