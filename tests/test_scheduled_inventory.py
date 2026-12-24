"""仓库可见性以任务归属为准，延迟完成和手填快照链接不会改变权限。"""
import gzip
import importlib
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from cs2_inventory.analysis.archive import pack, unpack
from cs2_inventory.analysis.models import AnalysisCursor, AnalysisDay
from cs2_inventory.database import db
from cs2_inventory.inventory_access import scheduled_jobs, valid_slot
from cs2_inventory.models import ScanBatch, ScanJob, Snapshot
from cs2_inventory.services import store_snapshot
from cs2_inventory.unified import unify_inventory
from tests import test_api_inventory as fixtures


class ScheduledInventoryTests(unittest.TestCase):
    setUp = fixtures.ApiInventoryTests.setUp
    tearDown = fixtures.ApiInventoryTests.tearDown
    query = fixtures.ApiInventoryTests.query
    client = fixtures.ApiInventoryTests.client

    def job(self, kind="daily", slot="2026-12-24-R2", batch_kind="daily"):
        batch = ScanBatch(kind=batch_kind, slot_key=slot)
        db.session.add(batch)
        db.session.flush()
        job = ScanJob(target_id=self.target.id, steamid=self.target.steamid,
                      kind=kind, batch_id=batch.id, status="completed")
        db.session.add(job)
        db.session.flush()
        return job

    def observation(self, job, final=True):
        result, _ = self.query()
        data = unify_inventory(result)
        data["_quality"].update(scan_round=str(job.id), final=final)
        row = store_snapshot(self.target, data)
        db.session.commit()
        return row

    def test_revision_and_snapshot_links_follow_the_same_visibility_rule(self):
        base = f"/api/monitors/{self.target.id}"
        admin, member = self.client(self.admin), self.client(self.user)

        def revision(client):
            return client.get(base+"/revision").get_json()["revision"]

        first_job = self.job("initial", None)
        first_job.requested_by = self.user.id
        initial = self.observation(first_job)
        self.assertEqual(member.get(f"/api/jobs/{first_job.id}").status_code, 404)
        self.assertEqual(admin.get(f"/api/jobs/{first_job.id}").status_code, 200)
        regular = self.job()
        progress = self.observation(regular, final=False)
        self.assertEqual(revision(member), "0")
        self.assertEqual(member.get(base).get_json()["history"], [])
        self.assertEqual(admin.get(base).get_json()["revision"], revision(admin))
        for row in [initial, progress]:
            self.assertEqual(member.get(f"{base}/snapshots/{row.id}").status_code, 404)
            self.assertEqual(admin.get(f"{base}/snapshots/{row.id}").status_code, 200)
        published = self.observation(regular)
        before = revision(member)
        self.assertEqual(str(published.id), before)
        hidden = self.observation(self.job("initial", None))
        self.assertEqual(revision(member), before)
        self.assertEqual(admin.get(base).get_json()["snapshot"]["id"], hidden.id)
        self.assertEqual(member.get(base).get_json()["snapshot"]["id"], published.id)
        self.assertEqual(member.get(base+f"/compare?from={published.id}&to={hidden.id}").status_code, 404)
        retry = self.observation(regular)
        self.assertEqual([row["id"] for row in member.get(base).get_json()["history"]], [retry.id])
        self.assertEqual(len(admin.get(base).get_json()["history"]), 5)

    def test_only_official_job_batch_pairs_are_published(self):
        accepted = [self.job(), self.job("daily_light", "2026-12-24-R3"),
                    self.job("daily_light", "2026-12-24-R5")]
        denied = [self.job("daily_light", "2026-12-23-R2"), self.job("daily", "2026-02-30-R2"),
                  self.job("daily", "2026-12-22-R2", "manual"), self.job("initial", "2026-12-21-R2")]
        self.assertEqual({j.id for j in scheduled_jobs(ScanJob.query)}, {j.id for j in accepted})
        for job in accepted+denied:
            batch = db.session.get(ScanBatch, job.batch_id)
            self.assertEqual(bool(valid_slot(job.kind, batch.kind, batch.slot_key)), job in accepted)
            self.assertEqual(bool(self.observation(job).scheduled_slot), job in accepted)
        foreign = self.job("daily", "2026-12-20-R2")
        foreign.steamid = "76561198000001234"
        self.assertIsNone(self.observation(foreign).scheduled_slot)

    def test_legacy_migration_preserves_admin_events_and_resets_private_baseline(self):
        migration = importlib.import_module("migrations.versions.20261224_13_scheduled_slot")
        first = self.observation(self.job("initial", None))
        with patch("cs2_inventory.services.utcnow", return_value=first.scanned_at + timedelta(seconds=5)):
            last = self.observation(self.job())
        tid = self.target.id
        before = first.scanned_at.replace(tzinfo=None).isoformat()
        after = last.scanned_at.replace(tzinfo=None).isoformat()
        events = [[before, None], [after, {"fixture": ["test", 1, 0, 0, 0]}]]
        AnalysisDay.query.delete()
        AnalysisCursor.query.filter_by(stream="private").delete()
        db.session.add(AnalysisDay(target_id=tid, day="2026-12-24", private=False, scanned_at=last.scanned_at,
                                   events=pack(events), holdings=pack({}), compared=True))
        last.scheduled_slot = None
        bad = Snapshot(target_id=tid, scanned_at=last.scanned_at+timedelta(minutes=1), total_items=0, item_types=0,
                       coverage="complete", payload_gzip=gzip.compress(json.dumps({}).encode()))
        db.session.add(bad)
        db.session.flush()
        conn = db.session.connection()
        migration._scope_analysis(conn, *migration._backfill(conn))
        db.session.expire_all()
        self.assertIsNone(first.scheduled_slot)
        self.assertIsNone(bad.scheduled_slot)
        self.assertEqual(last.scheduled_slot, "2026-12-24-R2")
        self.assertEqual(unpack(AnalysisDay.query.filter_by(private=False).one().events), [[after, None]])
        self.assertEqual(unpack(AnalysisDay.query.filter_by(private=True).one().events), events)
        self.assertEqual(db.session.get(AnalysisCursor, (tid, "private")).scanned_at,
                         db.session.get(AnalysisCursor, (tid, "public")).scanned_at)

    def test_migration_rebuilds_scheduled_close_when_last_observation_was_private(self):
        migration = importlib.import_module("migrations.versions.20261224_13_scheduled_slot")
        regular = self.job()
        first = self.observation(regular)
        with patch("cs2_inventory.services.utcnow", return_value=first.scanned_at + timedelta(seconds=5)):
            repeat = self.observation(regular)
        with patch("cs2_inventory.services.utcnow", return_value=first.scanned_at + timedelta(seconds=10)):
            hidden = self.observation(self.job("initial", None))
        times = [row.scanned_at.replace(tzinfo=None).isoformat() for row in (first, repeat, hidden)]
        tid = self.target.id
        AnalysisDay.query.delete()
        events = [[times[0], None], [times[1], {}], [times[2], {"private": ["test", 1, 0, 0, 0]}]]
        db.session.add(AnalysisDay(target_id=tid, day="2026-12-24", private=False, scanned_at=hidden.scanned_at,
                                   events=pack(events), holdings=pack({"private": ["test", 1, 1]}), compared=True))
        db.session.flush()
        conn = db.session.connection()
        migration._scope_analysis(conn, *migration._backfill(conn))
        db.session.expire_all()
        public = AnalysisDay.query.filter_by(private=False).one()
        self.assertEqual(public.scanned_at, repeat.scanned_at)
        self.assertEqual(unpack(public.events), [[times[1], None]])
        self.assertNotIn("private", unpack(public.holdings))
        self.assertEqual(unpack(AnalysisDay.query.filter_by(private=True).one().events), events)
