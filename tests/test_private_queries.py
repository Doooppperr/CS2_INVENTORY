"""管理员主动查询不影响订阅者的公开状态、首扫以及黄锁动态。"""

import json
import unittest

from cs2_inventory.database import db
from cs2_inventory.models import ScanBatch, ScanJob, beijing_iso, utcnow
from cs2_inventory.protected_feed import protected_feed, scan_revision
from cs2_inventory.query_jobs import enqueue_queries
from cs2_inventory.services import add_monitor, queue_job
from tests import test_dashboard as fixtures


class PrivateQueryTests(unittest.TestCase):
    setUp = fixtures.DashboardTests.setUp
    tearDown = fixtures.DashboardTests.tearDown
    add_target = fixtures.DashboardTests.add_target

    def test_private_query_does_not_mark_shared_target_as_queued(self):
        self.target.scan_status = "ready"
        db.session.commit()
        entries = [(self.target.steamid, "私查")]
        first, = enqueue_queries(self.admin, entries)
        db.session.commit()
        second, = enqueue_queries(self.admin, entries)
        db.session.commit()
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.assertEqual(second["job_id"], first["job_id"])
        self.assertEqual(db.session.get(ScanJob, first["job_id"]).kind, "manual")
        self.assertEqual(self.target.scan_status, "ready")

    def test_subscription_during_private_query_queues_its_own_initial_scan(self):
        target = self.add_target("76561198000000002", subscribe=False)
        private, = enqueue_queries(self.admin, [(target.steamid, "")])
        db.session.commit()
        target, job, created = add_monitor(self.user, target.steamid)
        self.assertFalse(created)
        self.assertNotEqual(job.id, private["job_id"])
        self.assertEqual(job.kind, "initial")
        self.assertEqual(job.requested_by, self.user.id)
        self.assertEqual(target.scan_status, "queued")
        self.assertEqual(queue_job(target, kind="initial").id, job.id)

    def test_private_completion_does_not_change_revision_or_replace_public_signal(self):
        now = utcnow()
        signal = {"scanned_at": beijing_iso(now), "baseline_at": None, "items": []}
        revision = scan_revision(self.user, {})
        for kind in ("manual", "instant", "initial"):
            job = ScanJob(target_id=self.target.id, steamid=self.target.steamid, kind=kind,
                          requested_by=self.admin.id, status="completed", finished_at=now,
                          result_json=json.dumps({"protected_signal": signal}))
            db.session.add(job)
            db.session.commit()
            self.assertEqual(scan_revision(self.user, {}), revision)
            self.assertEqual(protected_feed(self.user, {})["summary"]["observed_accounts"], 0)
        batch = ScanBatch(kind="daily", slot_key=beijing_iso(now)[:10]+"-R2")
        db.session.add(batch)
        db.session.flush()
        public = queue_job(self.target, kind="daily", batch_id=batch.id)
        public.status = "completed"
        public.finished_at = now
        public.result_json = json.dumps({"protected_signal": signal})
        db.session.commit()
        self.assertNotEqual(scan_revision(self.user, {}), revision)
        self.assertEqual(protected_feed(self.user, {})["summary"]["observed_accounts"], 1)
