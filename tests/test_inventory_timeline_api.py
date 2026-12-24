"""同仓库的基础扫描与管理员加扫合并展示、历史读取和任意两轮对比。"""

import gzip
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.models import SteamTarget, Subscription
from cs2_inventory.unified import evidence_json
from tests import test_api_inventory as fixtures

# 四次扫描在同一 UTC 日，分别落在两个北京时间自然日。
MIDNIGHT = datetime(2026, 12, 21, 16, tzinfo=timezone.utc)


class InventoryTimelineApiTests(unittest.TestCase):
    tearDown = fixtures.ApiInventoryTests.tearDown
    query = fixtures.ApiInventoryTests.query
    save = fixtures.ApiInventoryTests.save
    client = fixtures.ApiInventoryTests.client
    assert_business = fixtures.ApiInventoryTests.assert_business

    def setUp(self):
        fixtures.ApiInventoryTests.setUp(self)
        self.url = f"/api/monitors/{self.target.id}"
        first = self.regular(MIDNIGHT - timedelta(hours=1), ("102",))
        early = self.extra(MIDNIGHT - timedelta(minutes=1), ("102", "103"))
        second = self.regular(MIDNIGHT + timedelta(minutes=5), ("102", "103", "104"))
        late = self.extra(MIDNIGHT + timedelta(hours=1), ("102", "103", "104", "105"))
        # 两张表中的主键故意重合，数字路径只指向基础扫描。
        self.assertEqual((first.id, second.id), (early.id, late.id))
        self.s1, self.s2 = f"s:{first.id}", f"s:{second.id}"
        self.a1, self.a2 = f"a:{early.id}", f"a:{late.id}"
        self.numeric = str(second.id)

    def regular(self, finished, ids):
        # 分区时间和整轮落库时间分别取时，必须固定在同一轮。
        with mock.patch("cs2_inventory.api_inventory.datetime") as clock, \
                mock.patch("cs2_inventory.services.utcnow", return_value=finished):
            clock.now.return_value = finished
            return self.save(second=fixtures.ordinary(ids))

    def extra(self, finished, ids, *, target=None, status="success"):
        result, _ = self.query(second=fixtures.ordinary(ids))
        items = [dict(asset, evidence_json=evidence_json(asset)) for asset in result["_api_assets"]]
        run = AdminScanRun(
            target_id=(target or self.target).id, status=status, coverage="complete",
            scheduled_at=finished - timedelta(minutes=1), finished_at=finished,
            total_items=len(items), item_types=1, payload_gzip=gzip.compress(json.dumps(items).encode()),
        )
        db.session.add(run)
        db.session.commit()
        return run

    def get(self, client, suffix=""):
        response = client.get(self.url + suffix)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def test_detail_history_and_calendar_baseline_are_scoped_to_viewer(self):
        # 即使失败记录还带有完整载荷，也不能把它选为最新库存。
        self.extra(MIDNIGHT + timedelta(hours=2), ("111",), status="failed")
        regular = [(self.s2, "regular"), (self.s1, "regular")]
        merged = [(self.a2, "extra"), regular[0], (self.a1, "extra"), regular[1]]
        for viewer, timeline, totals in (
            (self.admin, merged, [5, 4, 3, 2]),
            (self.user, regular, [4, 2]),
            (self.other_admin, regular, [4, 2]),
        ):
            with self.subTest(viewer=viewer.username):
                client = self.client(viewer)
                detail = self.get(client)
                self.assertEqual([(row["ref"], row["source"]) for row in detail["timeline"]], timeline)
                self.assertEqual([row["total_items"] for row in detail["history"]], totals)
                self.assertEqual(detail["snapshot"]["total_items"], totals[0])
                self.assertEqual(detail["total_items"], totals[0])
                self.assertEqual(detail["inventory_sections"]["protected"]["total_items"], 1)
                self.assertEqual(detail["inventory_sections"]["other"]["total_items"], totals[0] - 1)
                comparison = self.get(client, "/compare?days=1")
                self.assertEqual(comparison["requested_baseline_date"], "2026-12-21")
                self.assert_pair(comparison, totals[0] - 2, totals[0])
                if viewer is not self.admin:
                    self.assert_business(detail)
                    self.assert_business(comparison)

    def assert_pair(self, data, before, after):
        self.assertEqual(data["baseline"]["total_items"], before)
        self.assertEqual(data["current"]["total_items"], after)
        self.assertEqual(data["diff"]["changed"], [
            {"name": "测试皮肤", "before": before, "after": after, "delta": after - before},
        ])

    def test_snapshot_previous_round_respects_visibility_and_numeric_compatibility(self):
        for viewer, ref, before, after in (
            (self.admin, self.a2, 4, 5),
            (self.admin, self.s2, 3, 4),
            (self.admin, self.numeric, 3, 4),
            (self.user, self.s2, 2, 4),
            (self.user, self.numeric, 2, 4),
        ):
            with self.subTest(viewer=viewer.username, ref=ref):
                data = self.get(self.client(viewer), f"/snapshots/{ref}")
                self.assertEqual(data["snapshot"]["total_items"], after)
                self.assertEqual(data["diff"]["changed"][0]["before"], before)

    def test_comparison_uses_the_selected_rounds_including_nonadjacent_ones(self):
        for viewer, start, end, before, after in (
            (self.admin, self.s1, self.a1, 2, 3),
            (self.admin, self.s1, self.a2, 2, 5),
            (self.admin, self.a1, self.s2, 3, 4),
            (self.admin, self.a1, self.a2, 3, 5),
            (self.user, self.s1, self.s2, 2, 4),
        ):
            with self.subTest(viewer=viewer.username, start=start, end=end):
                data = self.get(self.client(viewer), f"/compare?from={start}&to={end}")
                self.assert_pair(data, before, after)

    def test_only_extra_scans_can_supply_the_first_inventory_and_both_comparison_ends(self):
        target = SteamTarget(steamid="76561198000000002")
        db.session.add(Subscription(user=self.user, target=target))
        db.session.flush()
        self.url = f"/api/monitors/{target.id}"
        first = self.extra(MIDNIGHT, ("110",), target=target)
        second = self.extra(MIDNIGHT + timedelta(hours=1), ("110", "111"), target=target)
        admin = self.client(self.admin)
        self.assertEqual(self.get(admin)["snapshot"]["total_items"], 3)
        self.assert_pair(self.get(admin, f"/compare?from=a:{first.id}&to=a:{second.id}"), 2, 3)
        regular = self.get(self.client(self.user))
        self.assertIsNone(regular["snapshot"])
        self.assertEqual(regular["timeline"], [])
        self.assertEqual(regular["history"], [])

    def assert_inaccessible(self, client, ref):
        for suffix in (f"/snapshots/{ref}", f"/compare?from={ref}&to={self.s2}",
                       f"/compare?from={self.s1}&to={ref}"):
            with self.subTest(suffix=suffix):
                self.assertEqual(client.get(self.url + suffix).status_code, 404)

    def test_private_references_are_hidden_at_either_end_even_with_admin_source(self):
        for viewer in (self.user, self.other_admin):
            with self.subTest(viewer=viewer.username):
                client = self.client(viewer)
                detail = self.get(client, "?source=admin")
                self.assertEqual([row["ref"] for row in detail["timeline"]], [self.s2, self.s1])
                self.assert_inaccessible(client, self.a1)

    def test_cross_target_failed_and_unknown_references_are_inaccessible(self):
        other = SteamTarget(steamid="76561198000000002")
        db.session.add(other)
        db.session.flush()
        elsewhere = self.extra(MIDNIGHT, ("110",), target=other)
        with mock.patch.object(self, "target", other):
            other_scan = self.regular(MIDNIGHT, ("110",))
        failed = self.extra(MIDNIGHT, ("111",), status="failed")
        admin = self.client(self.admin)
        for ref in (f"a:{elsewhere.id}", f"s:{other_scan.id}", f"a:{failed.id}", "a:99999", "s:99999"):
            self.assert_inaccessible(admin, ref)
        user = self.client(self.user)
        for suffix in ("", f"/snapshots/{other_scan.id}", f"/compare?from=s:{other_scan.id}&to={self.s2}"):
            self.assertEqual(user.get(f"/api/monitors/{other.id}{suffix}").status_code, 404)

    def test_same_or_reversed_rounds_are_invalid(self):
        admin = self.client(self.admin)
        for start, end in ((self.s1, self.s1), (self.a1, self.a1), (self.s2, self.a1), (self.a2, self.s1)):
            with self.subTest(start=start, end=end):
                response = admin.get(f"{self.url}/compare?from={start}&to={end}")
                self.assertEqual(response.status_code, 400)
