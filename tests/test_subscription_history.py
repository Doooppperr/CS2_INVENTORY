"""首扫身份只影响本人的回流判断，库存、同名新资产和其他订阅的新增照常计算。"""
import importlib
import json
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from cs2_inventory.analysis.archive import unpack
from cs2_inventory.database import db
from cs2_inventory.models import (
    ScanBatch,
    ScanJob,
    Snapshot,
    SubscriptionScan,
    beijing_iso,
)
from cs2_inventory.protected_feed import prune_scan_signals
from cs2_inventory.services import delete_monitor, prune_expired
from cs2_inventory.subscription_history import (
    apply_returns,
    initial_assets,
    observed_identities,
    protected_units,
)
from tests import test_subscription_scans as fixtures
from tests.test_subscription_scans import FEED, NOW

KNOWN = "71490638692506722"
OTHER = "70281342870376632"
NEW = "82207770703812064"


class SubscriptionHistoryTests(unittest.TestCase):
    setUp = fixtures.SubscriptionScanTests.setUp
    tearDown = fixtures.SubscriptionScanTests.tearDown
    query = fixtures.SubscriptionScanTests.query
    client = fixtures.SubscriptionScanTests.client
    subscribe = fixtures.SubscriptionScanTests.subscribe
    scan = fixtures.SubscriptionScanTests.scan

    def initial(self, hour):
        a = self.scan(self.subscribe(self.user, hour), hour, [KNOWN, OTHER])
        b = self.scan(self.subscribe(self.second, hour + 1), hour + 1, [OTHER])
        return a, b

    def regular(self, hour, suffix, *items):
        date = beijing_iso(NOW + timedelta(hours=hour))[:10]
        batch = ScanBatch(kind="daily", slot_key=f"{date}-{suffix}")
        db.session.add(batch)
        db.session.flush()
        job = ScanJob(target_id=self.target.id, steamid=self.target.steamid, batch_id=batch.id,
                      kind="daily" if suffix == "R2" else "daily_light")
        db.session.add(job)
        db.session.flush()
        return self.scan(job, hour, [OTHER, *items]), job

    def test_return_and_same_name_arrival_stay_separate_across_accounts(self):
        first, _ = self.initial(-12)
        previous, earlier = self.regular(-8, "R3")
        current, job = self.regular(-1, "R5", KNOWN, NEW)
        link = SubscriptionScan.query.filter_by(snapshot_id=first.id).one()
        stored = unpack(link.report)
        self.assertNotIn(KNOWN, json.dumps(stored))
        self.assertNotIn("_returns", json.loads(earlier.result_json)["protected_signal"])
        signal = json.loads(job.result_json)["protected_signal"]
        self.assertEqual(signal["items"][0]["count"], 2)
        self.assertEqual(len(signal["_returns"]["assets"]), 1)
        token = signal["_returns"]["assets"][0][0]
        self.assertIn(token, stored["identities"])
        self.assertNotIn(KNOWN, json.dumps(signal))
        for viewer, additions, returns in ((self.a, 1, 1), (self.b, 2, 0), (self.owner, 2, 0)):
            for path in (FEED, FEED + "?slot=21", FEED + "?date=recent"):
                data = viewer.get(path).json
                self.assertEqual(data["summary"]["added_units"], additions)
                self.assertEqual(data["items"][0]["count"], additions)
                self.assertEqual(data["items"][0]["accounts"][0]["count"], additions)
                self.assertNotIn(token, json.dumps(data))
                self.assertNotIn("_returns", json.dumps(data))
            for path in (f"/compare?from=s:{previous.id}&to=s:{current.id}", f"/snapshots/{current.id}"):
                diff = viewer.get(self.url + path).json["diff"]
                self.assertEqual(sum(i["count"] for i in diff["added"]), additions)
                self.assertEqual(sum(i["count"] for i in diff["reappeared"]), returns)
                self.assertEqual(diff["changed"][0]["delta"], 2)
            # 持仓的实际流入仍有两件，首扫回流不会扣减持仓。
            self.assertEqual(viewer.get("/api/analysis/warehouses").json["rows"][0]["locked"], 3)
            self.assertEqual(viewer.get("/api/analysis/matrix").json["today_total"], 2)
            for path in (self.url, "/api/monitors", "/api/analysis/warehouses", f"/api/jobs/{job.id}"):
                self.assertNotIn(token, viewer.get(path).get_data(as_text=True))

    def test_two_initial_results_in_same_second_as_scheduled_baseline(self):
        # A、B 首扫分别比定时基线早和晚 0.18 秒，两人都见过同一资产。
        self.scan(self.subscribe(self.user, -7.99995), -7.99995, [KNOWN, OTHER])
        self.regular(-7.99990, "R3")
        later = self.scan(self.subscribe(self.second, -7.99985), -7.99985, [KNOWN, OTHER])
        _, job = self.regular(-1, "R5", KNOWN)
        self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 0)
        # B 的直接后继轮用本人首扫作对照。其首扫时间更晚，不能修改 14 时公共基线。
        self.assertEqual(self.b.get(FEED).json["summary"]["added_units"], 0)
        link = SubscriptionScan.query.filter_by(snapshot_id=later.id).one()
        signal = json.loads(job.result_json)["protected_signal"]
        apply_returns(signal, unpack(link.report))
        self.assertEqual(signal["items"][0]["count"], 1)

    def test_calendar_baselines_and_unarchived_feed(self):
        self.app.config["SNAPSHOT_RETENTION_DAYS"] = 14
        self.initial(-180)
        self.regular(-169, "R5")
        self.regular(-25, "R5")
        self.regular(-8, "R3", KNOWN)
        # 早期无作业摘要的时间段使用仍保留的原始快照。
        ScanJob.query.update({"result_json": None})
        db.session.commit()
        for viewer, expected in ((self.a, 0), (self.b, 1)):
            feed = viewer.get(FEED).json
            self.assertEqual(feed["summary"]["added_units"], expected)
            self.assertEqual(feed["summary"]["compared_accounts"], 1)
            listing = viewer.get("/api/monitors?include_protected_summary=1").json
            self.assertEqual(listing["protected_summary"]["items"], 2)
            card = listing["items"][0]
            detail = viewer.get(self.url).json
            for source in (card, detail, detail["monitor"]):
                self.assertEqual(source["protected_additions"], {"1": expected, "7": expected})
            for days in (1, 7):
                additions = viewer.get(self.url + f"/protected-additions?days={days}").json
                self.assertEqual(additions["total"], expected)
                self.assertEqual(sum(i["count"] for i in additions["items"]), expected)
                diff = viewer.get(self.url + f"/compare?days={days}").json["diff"]
                self.assertEqual(sum(i["count"] for i in diff["added"]), expected)

    def test_compaction_and_new_subscription_do_not_reassign_return(self):
        first, _ = self.initial(-24)
        self.regular(-15, "R2")
        db.session.delete(first)
        db.session.commit()
        current, job = self.regular(-8, "R3", KNOWN)
        row_id = current.id
        self.regular(-1, "R5", KNOWN)
        with patch("cs2_inventory.services.utcnow", return_value=NOW + timedelta(days=3)):
            prune_expired()
        self.assertIsNone(db.session.get(Snapshot, row_id))
        path = FEED + "?slot=14"
        self.assertEqual(self.a.get(path).json["summary"]["added_units"], 0)
        self.assertEqual(self.a.get(path).json["summary"]["changed_accounts"], 0)
        self.assertEqual(self.b.get(path).json["summary"]["added_units"], 1)
        self.assertFalse(delete_monitor(self.user, self.target))
        self.scan(self.subscribe(self.user, -0.5), -0.5, [KNOWN, OTHER])
        # 新订阅在本轮之后才见到这件资产，不能用新首扫重写旧轮次。
        self.assertEqual(self.a.get(path).json["summary"]["added_units"], 1)
        prune_scan_signals("2026-12-27")
        db.session.commit()
        self.assertNotIn("protected_signal", json.loads(job.result_json))

    def test_recovered_initial_keeps_identity_and_existing_stack_growth(self):
        self.initial(-12)
        self.regular(-8, "R3")
        migration = importlib.import_module("migrations.versions.20261227_14_subscription_scans")
        SubscriptionScan.query.delete()
        db.session.commit()
        migration._backfill(db.session.connection())
        db.session.expire_all()
        self.regular(-1, "R5", KNOWN)
        self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 0)
        self.assertEqual(self.b.get(FEED).json["summary"]["added_units"], 1)
        first = initial_assets(self.user, [self.target.id])[self.target.id]
        before, after = (NOW - timedelta(hours=h) for h in (15, 8))
        self.assertEqual(protected_units(KNOWN, 4, NOW, 1, after, first), 3)
        self.assertEqual(protected_units(KNOWN, 4, NOW, None, before, first), 4)
        self.assertEqual(protected_units(KNOWN, 4, NOW, None, after, first), 0)

    def test_unobserved_cached_or_unreliable_identity_is_not_used(self):
        def item(key, source, observation="live", locked=False):
            evidence = json.dumps({"observation": observation, "api_contexts": [source]})
            return SimpleNamespace(asset_key=key, is_trade_protected=locked, evidence_json=evidence)
        row = SimpleNamespace(target_id=self.target.id, items=[
            item(KNOWN, "other"), item(OTHER, "protected", locked=True),
            item(NEW, "other", "cached"), item("unknown", "other", "unknown"),
            item("synthetic:auto", "other"), item("not-shown", "other", locked=True),
        ])
        self.assertEqual(len(observed_identities(row, {"other"})), 1)
        self.assertEqual(len(observed_identities(row, {"protected"})), 1)
        self.assertEqual(len(observed_identities(row, {"other", "protected"})), 2)
        self.assertFalse(observed_identities(row, set()))
        one = observed_identities(row, {"other"})
        row.target_id += 1
        self.assertNotEqual(one, observed_identities(row, {"other"}))
