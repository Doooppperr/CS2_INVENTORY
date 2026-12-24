"""Read the two saved streams in isolated SQLite. No scheduler or network."""
import gzip
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event

from cs2_inventory import inventory_timeline
from cs2_inventory.api_inventory import SECTIONS, SOURCE_POLICY
from cs2_inventory.app import create_app
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanRun
from cs2_inventory.inventory_timeline import apply_latest, resolve, timeline
from cs2_inventory.models import (
    ItemNameLocalization,
    Snapshot,
    SnapshotItem,
    SteamTarget,
    Subscription,
    TargetAssetHistory,
    User,
    beijing_iso,
)
from cs2_inventory.services import snapshot_diff, snapshot_public
from cs2_inventory.unified import evidence_json

NOW = datetime(2026, 12, 23, 16, 1, tzinfo=timezone.utc)


def asset(key, name, amount=1, protected=False):
    return dict(asset_key=key, name=name, raw_name=name, amount=amount, is_trade_protected=protected,
                observation="live", api_contexts=["protected"] if protected else ["other"])


def packed(value):
    return gzip.compress(json.dumps(value).encode())


class TimelineTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        app = create_app({"TESTING": True, "STATE_DIR": Path(temp), "STEAMWEBAPI_KEY": "",
                          "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        self.enterContext(app.app_context())
        self.addCleanup(db.engine.dispose)
        self.addCleanup(db.session.remove)
        self.admin = User.query.filter_by(username="cs2inventory_admin").one()
        self.member = User.query.filter_by(username="cs2inventory_user").one()
        self.target = SteamTarget(steamid="76561198000000001")
        self.other = SteamTarget(steamid="76561198000000002")
        db.session.add_all([self.other, Subscription(user=self.member, target=self.target)])
        db.session.flush()

    def regular(self, when, *assets, target=None, coverage="complete"):
        contexts = {name: {"complete": True, "scanned_at": beijing_iso(when)} for name in SECTIONS}
        quality = dict(comparable=True, source_policy=SOURCE_POLICY, api_contexts=contexts)
        suffix = "R2" if when <= NOW else "R3"
        row = Snapshot(target=target or self.target, scanned_at=when, coverage=coverage,
                       scheduled_slot=f"{beijing_iso(when)[:10]}-{suffix}",
                       total_items=sum(a["amount"] for a in assets), item_types=len(assets),
                       payload_gzip=packed({"quality": quality}))
        for item in assets:
            row.items.append(SnapshotItem(asset_key=item["asset_key"], name=item["name"], amount=item["amount"],
                                          is_trade_protected=item["is_trade_protected"], first_seen_at=when,
                                          evidence_json=evidence_json(item)))
        db.session.add(row)
        db.session.flush()
        return row

    def extra(self, when, *assets, target=None, **changes):
        values = dict(target_id=(target or self.target).id, scheduled_at=when - timedelta(minutes=1),
                      started_at=when - timedelta(seconds=2), finished_at=when, coverage="complete",
                      status="success", payload_gzip=packed([dict(a, evidence_json=evidence_json(a)) for a in assets]),
                      total_items=sum(a["amount"] for a in assets), item_types=len(assets))
        row = AdminScanRun(**{**values, **changes})
        db.session.add(row)
        db.session.flush()
        return row

    def test_order_by_actual_time_without_opening_any_inventory(self):
        base = self.regular(NOW)
        latest = self.extra(NOW + timedelta(microseconds=1), asset("1", "加扫", 3))
        self.extra(NOW - timedelta(minutes=3))
        self.regular(NOW + timedelta(hours=1), coverage="partial")
        self.regular(NOW + timedelta(hours=2), target=self.other)
        self.extra(NOW + timedelta(hours=3), target=self.other)
        invalid = [self.extra(NOW + timedelta(minutes=n), **changes) for n, changes in enumerate((
            {"status": "failed"}, {"status": "skipped"}, {"coverage": "partial"}, {"payload_gzip": None},
            {"finished_at": None}, {"payload_gzip": b""},
        ), start=1)]
        sql = []

        def capture(_conn, _cursor, statement, *_args):
            sql.append(statement.lower())

        event.listen(db.engine, "before_cursor_execute", capture)
        try:
            with patch("gzip.decompress", side_effect=AssertionError("loaded inventory")):
                entries = timeline(self.target, self.admin)
        finally:
            event.remove(db.engine, "before_cursor_execute", capture)
        self.assertEqual(len(sql), 2)
        for statement in sql:
            self.assertNotIn("payload_gzip", statement.partition("from ")[0])
            self.assertNotIn("snapshot_items", statement)
        self.assertEqual([row["source"] for row in entries], ["extra", "regular", "extra"])
        self.assertEqual(entries[0], {"ref": f"a:{latest.id}", "id": f"a:{latest.id}", "source": "extra",
                                      "scanned_at": "2026-12-24T00:01:00+08:00", "total_items": 3, "item_types": 1})
        self.assertEqual((entries[1]["ref"], entries[1]["id"]), (f"s:{base.id}", base.id))
        for row in invalid:
            self.assertIsNone(resolve(self.target, self.admin, f"a:{row.id}"))

    def test_refs_are_scoped_to_target_subscription_and_active_super_admin(self):
        regular = self.regular(NOW)
        foreign = self.regular(NOW, target=self.other)
        private = self.extra(NOW + timedelta(seconds=2))
        ref = f"a:{private.id}"
        for key in (regular.id, str(regular.id), f"s:{regular.id}"):
            self.assertIs(resolve(self.target, self.member, key), regular)
        self.assertIsNone(resolve(self.other, self.admin, ref))
        self.assertIsNone(resolve(self.other, self.member, foreign.id))
        self.assertEqual(timeline(self.other, self.member), [])
        for key in (foreign.id, f"s:{foreign.id}", "a:-1", "a:1.0", "a:1:2", None, True, 2**63, "1" * 100):
            self.assertIsNone(resolve(self.target, self.admin, key))
        for role in ("user", "admin"):
            self.member.role = role
            self.assertEqual([e["id"] for e in timeline(self.target, self.member)], [regular.id])
            self.assertIsNone(resolve(self.target, self.member, ref))
            self.assertEqual(apply_latest(self.target, self.member, {}), {})
        self.admin.is_active = False
        self.assertEqual(timeline(self.target, self.admin), [])
        self.assertIsNone(resolve(self.target, self.admin, ref))

    def test_regular_history_respects_grace_period_cutoff(self):
        self.member.account_kind = "customer"
        self.member.plan = "monthly"
        self.member.activation_expires_at = NOW
        old = self.regular(NOW - timedelta(minutes=1))
        new = self.regular(NOW + timedelta(minutes=1))
        with patch("cs2_inventory.entitlements.utcnow", return_value=NOW + timedelta(days=1)):
            self.assertEqual([e["id"] for e in timeline(self.target, self.member)], [old.id])
            self.assertIsNone(resolve(self.target, self.member, new.id))

    def test_private_snapshot_and_diff_reuse_api_evidence_without_publishing(self):
        old = NOW - timedelta(minutes=3)  # Previous Beijing date.
        base = self.regular(old, asset("1", "红线", 2, True), asset("2", "旧物品"))
        locked = asset("1", "Redline", 3, True)
        locked["api_contexts"].append("other")
        run = self.extra(NOW, locked, asset("3", "新增", 2, True), asset("4", "回流", 1, True), asset("5", "普通"))
        db.session.add_all([
            ItemNameLocalization(source_name="Redline", localized_name="红线"),
            TargetAssetHistory(target_id=self.target.id, asset_key="4", first_seen_at=old, last_seen_at=old),
        ])
        db.session.commit()
        ref = f"a:{run.id}"
        current = resolve(self.target, self.admin, ref)
        self.assertEqual(current.id, ref)
        diff = snapshot_diff(current, base)
        self.assertTrue(diff["comparable"])
        self.assertEqual(diff["changed"], [{"name": "红线", "before": 2, "after": 3, "delta": 1}])
        self.assertEqual(diff["removed"], [{"name": "旧物品", "count": 1}])
        self.assertEqual(diff["reappeared"], [{"name": "回流", "count": 1}])
        self.assertEqual({a["name"]: a["count"] for a in diff["added"]}, {"新增": 2, "普通": 1})
        detail = {"snapshot": snapshot_public(base), "last_complete_snapshot_at": beijing_iso(old),
                  "monitor": {"label": "备注", "last_scan_at": beijing_iso(old)}}
        self.assertIs(apply_latest(self.target, self.admin, detail), detail)
        self.assertEqual(detail["snapshot"], snapshot_public(current))
        self.assertEqual(detail["inventory_sections"], detail["snapshot"]["inventory_sections"])
        self.assertTrue(detail["sections_same_complete_round"])
        self.assertEqual(detail["inventory_sections"]["protected"]["total_items"], 6)
        self.assertEqual(detail["inventory_sections"]["other"]["items"],
                         [{"name": "普通", "count": 1, "is_trade_protected": False}])
        self.assertEqual(detail["protected_additions"], {"1": 3, "7": None})
        for view in (detail, detail["monitor"]):
            self.assertEqual((view["last_complete_snapshot_id"], view["last_complete_snapshot_at"]), (ref, beijing_iso(NOW)))
            self.assertEqual((view["total_items"], view["item_types"]), (7, 4))
        self.assertEqual(detail["monitor"]["label"], "备注")
        self.assertEqual(detail["monitor"]["last_success_at"], beijing_iso(NOW))
        self.assertFalse(db.session.dirty or db.session.new)
        self.assertEqual((Snapshot.query.count(), SnapshotItem.query.count(), ItemNameLocalization.query.count()), (1, 2, 1))
        self.assertIsNone(self.target.last_success_at)

    def test_empty_complete_scan_is_valid_and_newer_public_data_is_preserved(self):
        self.extra(NOW)
        detail = apply_latest(self.target, self.admin, {"monitor": {"updating": True, "scan_status": "running"}})
        self.assertEqual((detail["total_items"], detail["snapshot"]["items"]), (0, []))
        self.assertEqual(detail["monitor"]["scan_status"], "running")
        section = {"items": [], "total_items": 0, "updated_at": beijing_iso(NOW + timedelta(minutes=1))}
        detail = apply_latest(self.target, self.admin, {"inventory_sections": {"other": section}})
        self.assertFalse(detail["sections_same_complete_round"])
        self.assertEqual(detail["inventory_sections"]["other"], section)
        self.regular(NOW + timedelta(minutes=5))
        with patch("gzip.decompress", side_effect=AssertionError("loaded an older scan")):
            self.assertEqual(apply_latest(self.target, self.admin, {}), {})

    def test_detail_reuses_picker_and_opens_only_latest_and_two_calendar_baselines(self):
        for days in range(1, 8):
            for minutes in (3, 2, 1):
                self.extra(NOW - timedelta(days=days, minutes=minutes),
                           asset("1", "红线", days + minutes, True))
        self.extra(NOW, asset("1", "红线", 10, True))
        detail = {"timeline": timeline(self.target, self.admin), "sections_same_complete_round": True,
                  "inventory_sections": {"protected": {"updated_at": beijing_iso(NOW + timedelta(hours=1))}}}
        with (
            patch.object(inventory_timeline, "timeline", side_effect=AssertionError("listed twice")),
            patch.object(inventory_timeline, "_extra_items", wraps=inventory_timeline._extra_items) as opened,
        ):
            apply_latest(self.target, self.admin, detail)
        self.assertEqual(opened.call_count, 3)
        self.assertEqual(detail["protected_additions"], {"1": 8, "7": 2})
        self.assertEqual(detail["inventory_sections"]["protected"]["total_items"], 10)

    def test_damaged_or_inconsistent_archive_cannot_replace_inventory(self):
        for n, payload in enumerate((b"bad", packed([]), packed([None]), packed([asset("1", "物品", 2)]))):
            run = self.extra(NOW + timedelta(minutes=n), asset("1", "物品"), payload_gzip=payload)
            self.assertIsNone(resolve(self.target, self.admin, f"a:{run.id}"))
            self.assertEqual(apply_latest(self.target, self.admin, {}), {})
