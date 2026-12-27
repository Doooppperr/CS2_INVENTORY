"""聚合读取的件数和逐件详情一致。列表与历史不为不可见的页面构造 ORM 明细。"""
import gzip
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from sqlalchemy import event

from cs2_inventory.database import db
from cs2_inventory.inventory_metrics import card_metrics, section_totals, stored_totals
from cs2_inventory.inventory_views import inventory_sources, inventory_view
from cs2_inventory.models import SnapshotItem
from cs2_inventory.observation import snapshot_metadata, snapshot_quality
from cs2_inventory.services import snapshot_public
from tests import test_api_inventory as fixtures
from tests.test_admin_scans import START
from tests.test_admin_target_cards import snapshot


class InventoryMetricsTests(unittest.TestCase):
    setUp = fixtures.ApiInventoryTests.setUp
    tearDown = fixtures.ApiInventoryTests.tearDown
    client = fixtures.ApiInventoryTests.client

    def test_amounts_repeated_contexts_transfers_and_old_keys_match_the_detail_view(self):
        old = START - timedelta(days=1)
        previous = snapshot(self.target, old, 2, 3)
        latest = snapshot(self.target, START, 5, 4)
        current = next(row for row in latest.items if row.is_trade_protected)
        current.evidence_json = json.dumps({"api_contexts": ["other", "protected", "protected"]})
        for key, value, first_seen, info in (
            ("returning", 9, old, '{"api_contexts":["protected"]}'),
            ("synthetic:1", 5, START, '{"api_contexts":["protected"]}'),
            ("not-evidenced", 2, START, "invalid"),
            ("new", 4, START, '{"api_contexts":["protected"]}'),
        ):
            latest.items.append(SnapshotItem(name="测试", asset_key=key, amount=value, first_seen_at=first_seen,
                                             is_trade_protected=True, evidence_json=info))
        db.session.commit()
        plan = inventory_sources([latest, previous])
        totals, growth = card_metrics({self.target.id: plan}, {self.target.id: latest})
        self.assertEqual(totals[latest.id], {"protected": 23, "other": 4})
        self.assertEqual(growth[self.target.id], {"7": None, "1": 7})
        detailed = inventory_view(self.target.id, self.user, sources=plan, include_items=False)
        measured = inventory_view(self.target.id, self.user, sources=plan, include_items=False,
                                  totals=totals, growth=growth[self.target.id])
        self.assertEqual(measured, detailed)
        self.assertEqual(snapshot_public(latest, include_items=False),
                         snapshot_public(latest, include_items=False, totals=totals))
        self.assertEqual(section_totals([latest.id], protected_only=True)[latest.id]["protected"], 23)

    def test_stored_totals_include_observed_zero_and_use_one_fallback_for_legacy_rows(self):
        old = snapshot(self.target, START - timedelta(days=1), 2, 3)
        latest = snapshot(self.target, START, 0, 4)
        payload = json.loads(gzip.decompress(latest.payload_gzip))
        payload["inventory_sections"] = {"protected": {"total_items": 0}, "other": {"total_items": 4}}
        latest.payload_gzip = gzip.compress(json.dumps(payload).encode())
        db.session.commit()
        with patch("cs2_inventory.inventory_metrics.section_totals", wraps=section_totals) as read:
            totals = stored_totals([latest, old, latest])
            read.assert_called_once_with({old.id})
        self.assertEqual(totals, {latest.id: {"protected": 0, "other": 4}, old.id: {"protected": 2, "other": 3}})
        client = self.client(self.user)
        with patch("cs2_inventory.warehouse_totals.section_totals", wraps=section_totals) as read:
            result = client.get("/api/monitors?include_protected_summary=1").get_json()
            self.assertFalse(read.call_args.args[0])
        self.assertEqual(result["protected_summary"], {"items": 0, "observed": 1, "accounts": 0, "total": 1})

    def test_metadata_is_content_based_and_does_not_share_mutable_fields(self):
        latest = snapshot(self.target, START, 4, 1)
        payload = json.loads(gzip.decompress(latest.payload_gzip))
        payload["inventory_sections"] = {"protected": {"total_items": 4, "items": [{"name": "示例"}]}}
        latest.payload_gzip = gzip.compress(json.dumps(payload).encode())
        with patch("cs2_inventory.observation.gzip.decompress", wraps=gzip.decompress) as read:
            quality, totals = snapshot_metadata(latest)
            quality["api_contexts"]["protected"]["complete"] = False
            quality["messages"] = ["仅本次请求"]
            totals["protected"]["total_items"] = 99
            quality, totals = snapshot_metadata(latest)
            self.assertEqual(read.call_count, 1)
            self.assertTrue(quality["api_contexts"]["protected"]["complete"])
            self.assertNotIn("messages", quality)
            self.assertEqual(totals, {"protected": {"total_items": 4}})
            payload["inventory_sections"]["protected"]["total_items"] = 5
            latest.payload_gzip = gzip.compress(json.dumps(payload).encode())
            self.assertEqual(snapshot_metadata(latest)[1]["protected"]["total_items"], 5)
            self.assertEqual(read.call_count, 2)

    def test_selecting_current_and_comparison_days_skips_unrelated_payloads(self):
        rows = [snapshot(self.target, START - timedelta(days=day), 20-day, 2) for day in range(15)]
        with patch("cs2_inventory.inventory_views.snapshot_quality", wraps=snapshot_quality) as decoded:
            sources = inventory_sources(iter(rows))
        self.assertIs(sources.full, rows[0])
        self.assertEqual(sources.baselines, {"1": rows[1], "7": rows[7]})
        self.assertEqual([call.args[0] for call in decoded.call_args_list], [rows[0], rows[1], rows[7]])

    def test_no_item_instances_on_lists_and_no_item_loading_per_history_row(self):
        for offset in range(15):
            snapshot(self.target, START - timedelta(days=offset), 17-offset, 3)
        db.session.commit()
        client, tid = self.client(self.user), self.target.id
        db.session.remove()
        loaded = []

        def record(item, _ctx):
            loaded.append(item.snapshot_id)

        event.listen(SnapshotItem, "load", record)
        try:
            listing = client.get("/api/monitors?include_protected_summary=1").get_json()
            self.assertEqual(listing["items"][0]["protected_additions"], {"1": 1, "7": 7})
            self.assertEqual(listing["protected_summary"]["items"], 17)
            self.assertEqual(loaded, [])
            detail = client.get(f"/api/monitors/{tid}").get_json()
            self.assertEqual(len(detail["history"]), 15)
            self.assertEqual([r["inventory_sections"]["protected"]["total_items"] for r in detail["history"]],
                             list(range(17, 2, -1)))
            self.assertLessEqual(len(set(loaded)), 4)
        finally:
            event.remove(SnapshotItem, "load", record)
