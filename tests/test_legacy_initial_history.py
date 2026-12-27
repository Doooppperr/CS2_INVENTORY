"""v14 只隔离可追溯到本人首扫的旧共享身份，使用内存库实跑增量与回退。"""
import importlib
import unittest
from datetime import timedelta

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from cs2_inventory.database import db
from cs2_inventory.models import (
    ScanJob,
    SteamTarget,
    Subscription,
    SubscriptionScan,
    TargetAssetHistory,
)
from tests import test_subscription_scans as fixtures
from tests.test_admin_target_cards import snapshot


class LegacyInitialHistoryTests(unittest.TestCase):
    def setUp(self):
        self.t = fixtures.SubscriptionScanTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.addCleanup(self.t.tearDown)
        self.migration = importlib.import_module("migrations.versions.20261227_14_subscription_scans")
        self.archive = self.migration._legacy_history()

    def seed(self, keys, *, progress=False):
        """旧写入流程把首扫实物的首次、末次时间直接记入共享历史。"""
        self.job = self.t.subscribe(self.t.user, -36)
        self.first = self.t.scan(self.job, -36, keys, progress=progress)
        for item in self.first.items:
            row = db.session.get(TargetAssetHistory, (self.first.target_id, item.asset_key))
            if not row:
                row = TargetAssetHistory(target_id=self.first.target_id, asset_key=item.asset_key,
                                         first_seen_at=item.first_seen_at)
                db.session.add(row)
            row.last_seen_at = self.first.scanned_at
        SubscriptionScan.query.delete()
        db.session.commit()

    def migrate(self, action="upgrade"):
        db.session.commit()
        with Operations.context(MigrationContext.configure(db.session.connection())):
            getattr(self.migration, action)()
        db.session.commit()
        db.session.expire_all()
        self.assertEqual(db.session.connection().exec_driver_sql("PRAGMA foreign_key_check").all(), [])

    def has_archive(self):
        return sa.inspect(db.session.connection()).has_table(self.archive.name)

    def archived(self):
        return {row.asset_key: tuple(row) for row in db.session.execute(self.archive.select())}

    def shared(self):
        db.session.flush()
        return {row.asset_key: tuple(row) for row in db.session.execute(
            TargetAssetHistory.__table__.select().filter_by(target_id=self.t.target.id)
        )}

    def test_only_the_original_subscriber_recognizes_a_return(self):
        t = self.t
        self.seed(["1", "2"], progress=True)
        older = t.scheduled(-32, ["1"])
        original = self.shared()
        self.migrate()
        self.assertEqual(self.shared(), {"1": original["1"]})
        self.assertEqual(self.archived(), {"2": (*original["2"], self.job.id, self.first.id)})
        other = t.scan(t.subscribe(t.second, -31), -31, ["1"])
        newest = t.scheduled(-25, ["1", "2"], "R5")
        for client, baseline, added in ((t.a, older, 0), (t.b, other, 1)):
            self.assertEqual(client.get(fixtures.FEED).json["summary"]["added_units"], added)
            path = t.url + f"/compare?from=s:{baseline.id}&to=s:{newest.id}"
            diff = client.get(path).json["diff"]
            self.assertEqual(sum(x["count"] for x in diff["added"]), added)
            self.assertEqual(sum(x["count"] for x in diff["reappeared"]), 1 - added)

    def test_compacted_progress_needs_the_same_first_seen_in_final_item_and_history(self):
        self.seed(["1", "2", "3"])
        early = self.first.scanned_at - timedelta(seconds=1)
        for key in ("1", "2"):
            db.session.get(TargetAssetHistory, (self.t.target.id, key)).first_seen_at = early
        next(item for item in self.first.items if item.asset_key == "1").first_seen_at = early
        db.session.add(TargetAssetHistory(target_id=self.t.target.id, asset_key="not-in-inventory",
                                          first_seen_at=early, last_seen_at=self.first.scanned_at))
        original = self.shared()
        self.migrate()
        self.assertEqual(set(self.archived()), {"1", "3"})
        self.assertEqual(self.archived()["1"][:4], original["1"])
        self.assertEqual(self.shared(), {key: original[key] for key in ("2", "not-in-inventory")})

    def test_earlier_scheduled_identity_is_retained_even_if_a_timestamp_is_wrong(self):
        db.session.add(Subscription(user=self.t.second, target=self.t.target,
                                    created_at=fixtures.NOW - timedelta(hours=40)))
        self.t.scheduled(-39, ["1", "2"], "R2")
        self.seed(["1", "2", "3"])
        db.session.get(TargetAssetHistory, (self.t.target.id, "2")).first_seen_at = self.first.scanned_at
        next(item for item in self.first.items if item.asset_key == "2").first_seen_at = self.first.scanned_at
        original = self.shared()
        self.migrate()
        self.assertEqual(self.shared(), {key: original[key] for key in ("1", "2")})
        self.assertEqual(set(self.archived()), {"3"})

    def test_simultaneous_scheduled_snapshot_prevents_attribution(self):
        self.seed(["1"])
        row = snapshot(self.t.target, self.first.scanned_at, 2, 3)
        self.assertIsNotNone(row.scheduled_slot)
        original = self.shared()
        self.migrate()
        self.assertFalse(self.has_archive())
        self.assertEqual(self.shared(), original)

    def test_overlapping_job_prevents_attribution_even_without_its_snapshot(self):
        self.seed(["1"])
        db.session.add(ScanJob(target_id=self.t.target.id, steamid=self.t.target.steamid,
                               kind="manual", status="completed", started_at=self.job.started_at,
                               finished_at=self.job.finished_at))
        original = self.shared()
        self.migrate()
        self.assertFalse(self.has_archive())
        self.assertEqual(self.shared(), original)

    def test_different_target_is_independent_and_archive_follows_target_deletion(self):
        self.seed(["1"])
        other = SteamTarget(steamid="76561198000000002")
        db.session.add(other)
        db.session.flush()
        db.session.add(ScanJob(target_id=other.id, steamid=other.steamid, kind="daily", status="completed",
                               started_at=self.job.started_at, finished_at=self.job.finished_at))
        stamp = self.first.scanned_at
        db.session.add(TargetAssetHistory(target_id=other.id, asset_key="1", first_seen_at=stamp, last_seen_at=stamp))
        self.migrate()
        self.assertEqual(set(self.archived()), {"1"})
        db.session.delete(self.t.target)
        db.session.commit()
        self.assertEqual(self.archived(), {})
        self.assertEqual(TargetAssetHistory.query.one().target_id, other.id)

    def test_retry_and_downgrade_preserve_exact_origin_and_later_observations(self):
        self.seed(["1", "2"])
        old = self.shared()
        self.migrate()
        archive = self.archived()
        self.migrate()
        self.assertEqual(self.archived(), archive)
        self.migrate("downgrade")
        self.assertFalse(self.has_archive())
        self.assertEqual(self.shared(), old)
        self.migrate()
        self.assertEqual(self.archived(), archive)
        self.t.scheduled(-32, ["2"])
        latest = self.shared()["2"]
        self.assertNotEqual(old["2"], latest)
        self.migrate("downgrade")
        self.assertEqual(self.shared(), {"1": old["1"], "2": latest})
        self.assertEqual(self.archived(), {"2": archive["2"]})
        self.migrate()
        self.assertEqual(self.shared(), {"2": latest})
        self.assertEqual(self.archived(), archive)

    def test_failed_archive_verification_rolls_back_even_previously_matched_rows(self):
        self.seed(["1", "2"])
        original = self.shared()
        connection = db.session.connection()
        self.archive.create(connection)
        connection.exec_driver_sql(
            "CREATE TRIGGER corrupt_test AFTER INSERT ON legacy_initial_asset_history "
            "WHEN (SELECT count(*) FROM legacy_initial_asset_history) = 2 "
            "BEGIN UPDATE legacy_initial_asset_history SET job_id = -1 WHERE asset_key=NEW.asset_key; END"
        )
        with self.assertRaisesRegex(RuntimeError, "回读不一致"):
            self.migrate()
        db.session.rollback()
        self.assertEqual(self.shared(), original)
        self.assertEqual(self.archived(), {})

    def test_changed_source_cannot_be_moved_under_a_stale_timestamp(self):
        self.seed(["1"])
        original = self.shared()
        connection = db.session.connection()
        self.archive.create(connection)
        connection.exec_driver_sql(
            "CREATE TRIGGER update_test AFTER INSERT ON legacy_initial_asset_history "
            "BEGIN UPDATE target_asset_history SET last_seen_at='2026-12-26 12:00:00.000000' "
            "WHERE target_id=NEW.target_id AND asset_key=NEW.asset_key; END"
        )
        with self.assertRaisesRegex(RuntimeError, "原记录已变化"):
            self.migrate()
        db.session.rollback()
        self.assertEqual(self.shared(), original)
        self.assertEqual(self.archived(), {})

    def test_empty_upgrade_adds_no_archive_table(self):
        self.migrate()
        self.assertFalse(self.has_archive())
