"""分轮明细、回退和轮询必须使用相同的定时任务范围。"""

import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from cs2_inventory.database import db
from cs2_inventory.models import ScanBatch, ScanJob, Snapshot, beijing_iso
from cs2_inventory.protected_feed import scan_signal
from cs2_inventory.services import store_snapshot
from cs2_inventory.unified import unify_inventory
from tests import test_protected_feed as fixtures
from tests.test_api_inventory import ordinary, protected

NOW = fixtures.NOW


class ProtectedFeedAccessTests(unittest.TestCase):
    setUp = fixtures.ProtectedFeedTests.setUp
    tearDown = fixtures.ProtectedFeedTests.tearDown
    query = fixtures.ProtectedFeedTests.query
    client = fixtures.ProtectedFeedTests.client
    get = fixtures.ProtectedFeedTests.get
    revision = fixtures.ProtectedFeedTests.revision
    scheduled_job = fixtures.ProtectedFeedTests.scheduled_job
    snapshot = fixtures.ProtectedFeedTests.snapshot
    job = fixtures.ProtectedFeedTests.job

    def nonstandard(self, hour, *, kind="initial", slot=None, batch_kind="daily", signal=True):
        batch_id = None
        if slot:
            batch = ScanBatch(slot_key="2026-11-19-" + slot, kind=batch_kind)
            db.session.add(batch)
            db.session.flush()
            batch_id = batch.id
        stamp = NOW + timedelta(hours=hour)
        job = ScanJob(
            target_id=self.target.id, steamid=self.target.steamid, kind=kind,
            status="completed", batch_id=batch_id, finished_at=stamp,
        )
        db.session.add(job)
        db.session.flush()
        result, _ = self.query(first=protected("100") + protected("101"), second=ordinary(()))
        result["quality"]["scan_round"] = str(job.id)
        with patch("cs2_inventory.services.utcnow", return_value=stamp):
            row = store_snapshot(self.target, unify_inventory(result))
        if signal:
            job.result_json = json.dumps({"protected_signal": scan_signal(row, result["quality"])})
        db.session.commit()
        return row

    def test_off_schedule_scans_never_change_the_subscriber_revision_or_latest(self):
        self.job(-15, "R2", protected("100"))
        before = self.get("?date=recent")
        admin_revision = self.revision(self.admin)
        self.nonstandard(-12)
        self.nonstandard(-10, kind="daily_light", slot="R4")
        self.nonstandard(-8, kind="daily", slot="R3")
        self.nonstandard(-5, kind="daily_light")
        self.nonstandard(-1, kind="daily_light", slot="R5", batch_kind="manual")
        self.assertEqual(self.revision(), before["revision"])
        self.assertEqual(self.get("?date=recent"), before)
        self.assertEqual(self.get()["updated_at"], before["updated_at"])
        for slot in ("14", "21"):
            self.assertEqual(self.get("?slot=" + slot)["summary"]["observed_accounts"], 0)
        self.assertNotEqual(self.revision(self.admin), admin_revision)
        self.assertEqual(self.get(user=self.admin)["updated_at"], "2026-11-19T21:00:00+08:00")

    def test_historical_snapshot_fallback_ignores_hidden_current_and_baseline(self):
        self.snapshot(-15, protected("100"))
        self.nonstandard(-11, signal=False)
        self.snapshot(-8, protected("100") + protected("101"))
        self.nonstandard(-1, kind="daily_light", slot="R4", signal=False)
        for args in ("", "?date=recent", "?date=2026-11-19"):
            data = self.get(args)
            self.assertEqual(data["updated_at"], "2026-11-19T14:00:00+08:00")
            self.assertEqual(data["targets"][0]["baseline_at"], "2026-11-19T07:00:00+08:00")
            self.assertEqual(data["summary"]["added_units"], 1)

    def test_precomputed_signal_uses_previous_fixed_round_even_after_pruning(self):
        self.snapshot(-15, protected("100"))
        self.nonstandard(-11)
        self.job(-8, "R3", protected("100") + protected("101"))
        for row in Snapshot.query.all():
            db.session.delete(row)
        db.session.commit()
        for args in ("?slot=14", "?date=recent"):
            data = self.get(args)
            self.assertEqual(data["summary"]["added_units"], 1)
            self.assertEqual(data["targets"][0]["baseline_at"], "2026-11-19T07:00:00+08:00")

    def test_first_scheduled_observation_cannot_reveal_a_legacy_initial_baseline(self):
        hidden = self.nonstandard(-18)
        self.job(-15, "R2", protected("103"))
        current = ScanJob.query.filter_by(kind="daily").one()
        previous = json.loads(current.result_json)["protected_signal"]
        self.assertIsNone(previous["baseline_at"])
        previous.pop("scheduled_baseline", None)
        previous.update(
            baseline_at=beijing_iso(hidden.scanned_at),
            items=[{"key": "hidden", "name": "不应公开", "count": 5}],
        )
        current.result_json = json.dumps({"protected_signal": previous})
        db.session.commit()
        for args in ("", "?slot=07", "?date=recent"):
            data = self.get(args)
            self.assertIsNone(data["targets"][0]["baseline_at"])
            self.assertIsNone(data["summary"]["added_units"])
            self.assertEqual(data["items"], [])
        self.assertEqual(self.get("?slot=07", user=self.admin)["summary"]["added_units"], 5)

    def test_legacy_fixed_round_baseline_is_preserved_from_snapshots_or_summaries(self):
        self.snapshot(-15, protected("100"))
        self.job(-8, "R3", protected("103"))
        current = ScanJob.query.filter_by(kind="daily_light").one()
        payload = json.loads(current.result_json)
        payload["protected_signal"].pop("scheduled_baseline", None)
        current.result_json = json.dumps(payload)
        db.session.commit()
        self.assertEqual(self.get("?slot=14")["summary"]["added_units"], 1)
        earlier = ScanJob.query.filter_by(kind="daily").one()
        earlier.result_json = json.dumps({"protected_signal": {
            "scanned_at": "2026-11-19T07:00:00+08:00", "baseline_at": None, "items": [],
        }})
        for row in Snapshot.query.all():
            db.session.delete(row)
        db.session.commit()
        self.assertEqual(self.get("?slot=14")["summary"]["added_units"], 1)
