"""Private scheduler, API and worker tests. No live inventory requests."""
from __future__ import annotations

import io
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

from cs2_inventory import inventory_engine, worker
from cs2_inventory.analysis import archive_private_snapshot
from cs2_inventory.analysis.models import AnalysisCursor, AnalysisDay
from cs2_inventory.app import create_app
from cs2_inventory.cli import enqueue_daily
from cs2_inventory.database import db
from cs2_inventory.extra_scans import AdminScanPlan, AdminScanRun, enqueue_extra_scans
from cs2_inventory.models import (
    DailyObservation,
    ItemNameLocalization,
    LocalizationJob,
    QuotaUsage,
    ScanBatch,
    ScanJob,
    Snapshot,
    SnapshotItem,
    SteamTarget,
    Subscription,
    SystemState,
    TargetAssetHistory,
    User,
)
from cs2_inventory.services import quota_status
from tests.session_fixture import sign_in_fixture

URL = "/api/admin/scan-plans"
START = datetime(2026, 12, 22, 0, 0, 30, tzinfo=timezone.utc)  # Beijing 08:00:30
DUE = START + timedelta(minutes=15)


def result(steamid, requests=3):
    return {
        "steamid": steamid, "quality": {"source_policy": "api_preferred_v2", "comparable": True},
        "coverage": {"status": "complete"}, "sources": {"test": {"provider_requests": requests}},
        "_api_assets": [{"name": "加扫专用", "asset_key": "111", "amount": 2,
                         "raw_name": "private", "name_localized": True, "classid": "52", "instanceid": "0",
                         "is_trade_protected": True, "observation": "live", "api_contexts": ["protected"]}],
    }


class AdminScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / "observations.json"
        self.cache.write_bytes(b"{}")
        self.app = create_app({
            "TESTING": True, "STATE_DIR": Path(temp.name), "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "STEAMWEBAPI_KEY": "dummy", "OBSERVATION_CACHE": str(self.cache),
            "INVENTORY_CREDITS_PER_REQUEST": 3, "REQUESTS_PER_SCAN": 2,
        })
        self.enterContext(self.app.app_context())
        self.addCleanup(db.engine.dispose)
        self.addCleanup(db.session.remove)
        self.client = self.app.test_client()
        self.admin = User.query.filter_by(username="cs2inventory_admin").one()
        self.user = User.query.filter_by(username="cs2inventory_user").one()
        self.target = SteamTarget(steamid="76561198000000001", persona_name="原名", scan_status="ready",
                                  last_scan_at=START, last_success_at=START, last_error="原状态")
        self.other = SteamTarget(steamid="76561198000000002")
        for target in (self.target, self.other):
            db.session.add(Subscription(user=self.user, target=target))
        db.session.commit()
        self.tid, self.oid = self.target.id, self.other.id
        self.headers = self.login(self.admin)
        self.clock = self.enterContext(mock.patch("cs2_inventory.admin_scans.utcnow", return_value=START))
        self.enterContext(mock.patch.object(worker, "utcnow", return_value=DUE))
        self.enterContext(mock.patch("cs2_inventory.extra_scans.utcnow", return_value=DUE))
        self.archive = self.enterContext(mock.patch(
            "cs2_inventory.analysis.archive_private_snapshot", wraps=archive_private_snapshot))
        self.enterContext(mock.patch.object(inventory_engine, "steam_urlopen", side_effect=AssertionError("network")))

    def login(self, user):
        sign_in_fixture(self.client, user)
        token = self.client.get("/api/bootstrap").get_json()["csrf_token"]
        return {"X-CSRF-Token": token}

    def save(self, *, preview=False, **changes):
        body = dict(target_ids=[self.tid], mode="interval", interval_minutes=15)
        body.update(changes)
        return self.client.post(URL + ("/estimate" if preview else ""), json=body, headers=self.headers)

    def plan(self):
        return self.client.get(f"{URL}?target_ids={self.tid}").get_json()["plans"][0]

    def run_now(self):
        return self.client.post(f"{URL}/{self.tid}/run-now", headers=self.headers, json={})

    def queue(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 1)
        work = worker.claim_next_work()
        self.assertEqual(work[0], "extra_scan")
        self.assertIsNone(worker.claim_next_work())
        return work

    def test_capability_csrf_and_cache(self):
        self.assertEqual(self.client.post(URL, json={}).status_code, 400)
        self.assertEqual(self.client.post(f"{URL}/{self.tid}/run-now", json={}).status_code, 400)
        self.assertEqual(self.client.post(f"{URL}/999/run-now", json={}, headers=self.headers).status_code, 404)
        self.assertIn("no-store", self.client.get(URL).headers["Cache-Control"])
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(URL).status_code, 401)
        self.assertEqual(anonymous.post(f"{URL}/{self.tid}/run-now", json={}).status_code, 401)
        for role in ("user", "admin"):
            self.user.role = role
            db.session.commit()
            self.headers = self.login(self.user)
            self.assertEqual(self.run_now().status_code, 403)
            self.assertEqual(self.save().status_code, 403)
            self.assertEqual(self.save(preview=True).status_code, 403)
            for suffix in ("", f"/{self.tid}/results", f"/{self.tid}/results/1"):
                self.assertEqual(self.client.get(URL + suffix).status_code, 403)
        self.assertEqual(AdminScanPlan.query.count(), 0)
        self.assertEqual(AdminScanRun.query.count(), 0)

    def test_run_now_is_independent_private_and_idempotent(self):
        self.clock.return_value = DUE
        before = db.session.execute(db.select(SteamTarget.__table__)).all()
        self.assertEqual(self.run_now().get_json(), {"ok": True})
        self.assertEqual(self.run_now().get_json(), {"ok": True})
        self.assertEqual(self.plan()["mode"], "default")
        self.assertEqual(self.plan()["latest"]["status"], "queued")
        self.assertEqual(AdminScanRun.query.one().manual_by, self.admin.id)
        work = worker.claim_next_work()
        self.assertEqual(work[0], "extra_scan")
        self.assertEqual(self.run_now().status_code, 200)
        with mock.patch.object(worker, "run_api_inventory_query", return_value=result(self.target.steamid)) as query:
            worker._process_work(*work)
            query.assert_called_once()
        self.assertEqual(self.run_now().status_code, 200)
        self.assertEqual(self.plan()["latest_success"]["total_items"], 2)
        self.assertEqual(AdminScanRun.query.count(), 1)
        self.assertEqual(AdminScanPlan.query.count() + ScanJob.query.count() + Snapshot.query.count(), 0)
        self.assertEqual(db.session.execute(db.select(SteamTarget.__table__)).all(), before)
        self.assertTrue(AnalysisDay.query.one().private)
        self.assertEqual(QuotaUsage.query.one().credits, 9)
        self.assertIsNone(worker.claim_next_work())

    def test_fixed_schedule_checks_midnight_and_estimate(self):
        for times in (["00:00", "23:59"], ["12:00", "12:01"], ["17:14", "17:00"]):
            for preview in (False, True):
                result = self.save(mode="fixed", times=times, preview=preview)
                self.assertEqual(result.status_code, 400)
        self.assertEqual(AdminScanPlan.query.count(), 0)

    def test_run_now_and_timer_share_slot_without_changing_plan(self):
        self.save()
        self.clock.return_value = DUE
        self.run_now()
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 0)
        self.assertEqual(self.plan()["next_scan_at"], "2026-12-22T08:30:00+08:00")
        self.save(mode="default")
        self.assertEqual(AdminScanRun.query.one().status, "queued")
        with mock.patch.object(worker, "run_api_inventory_query", return_value=result(self.target.steamid)):
            worker._process_work(*worker.claim_next_work())
        self.assertEqual(self.plan()["latest"]["status"], "success")
        self.assertIsNone(self.plan()["next_scan_at"])

    def test_run_now_rechecks_operator_permission(self):
        self.clock.return_value = DUE
        self.run_now()
        self.admin.is_active = False
        db.session.commit()
        with mock.patch.object(worker, "run_api_inventory_query") as query:
            worker._process_work(*worker.claim_next_work())
            query.assert_not_called()
        self.assertEqual(AdminScanRun.query.one().status, "skipped")
        self.assertEqual(QuotaUsage.query.count(), 0)

    def test_legacy_manual_progress_and_failure_never_publish_to_target(self):
        before = db.session.execute(db.select(SteamTarget.__table__)).all()

        def fetch(steamid, *, on_progress, **kwargs):
            on_progress(result(steamid, 1))
            self.assertEqual(Snapshot.query.count(), 0)
            return result(steamid)

        for callback in (fetch, RuntimeError("provider failure")):
            job = ScanJob(steamid=self.target.steamid, target_id=self.tid, requested_by=self.admin.id,
                          kind="manual", status="running")
            db.session.add(job)
            db.session.commit()
            self.assertEqual(worker.recover_interrupted_jobs(), 1)
            work = worker.claim_next_work()
            with mock.patch.object(worker, "run_api_inventory_query", side_effect=callback):
                worker._process_work(*work)
            self.assertEqual(job.status, "completed" if callback is fetch else "failed")
            self.assertEqual(db.session.execute(db.select(SteamTarget.__table__)).all(), before)
            self.assertEqual(Snapshot.query.count() + DailyObservation.query.count(), 0)
        self.headers = self.login(self.user)
        self.assertEqual(self.client.get(f"/api/jobs/{job.id}").status_code, 404)

    def test_defaults_invalid_inputs_and_atomic_batch(self):
        self.assertEqual(self.plan()["mode"], "default")
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 0)
        for changes in (dict(interval_minutes=14), dict(interval_minutes=1441), dict(interval_minutes=True),
                        dict(interval_minutes=15.2), dict(mode="fixed", times=["24:00"]), dict(mode="invalid"),
                        dict(mode="fixed", times=[]), dict(duration_minutes=-1), dict(target_ids=[]),
                        dict(target_ids=[False]), dict(target_ids=list(range(1, 502)))):
            with self.subTest(changes=changes):
                self.assertEqual(self.save(**changes).status_code, 400)
        self.assertEqual(self.save(target_ids=[self.tid, 999]).status_code, 404)
        self.assertEqual(AdminScanPlan.query.count(), 0)
        self.assertEqual(self.save(interval_minutes=1440).get_json()["estimated_extra_24h"], 1)

    def test_preview_batch_and_fixed_slots_exclude_base_rounds(self):
        changes = dict(target_ids=[self.tid, self.oid, self.tid], mode="fixed",
                       times=["07:00", "08:15", "21:00", "14:00", "00:05", "08:15"])
        preview = self.save(preview=True, **changes).get_json()
        self.assertEqual(AdminScanPlan.query.count(), 0)
        response = self.save(**changes).get_json()
        self.assertEqual(response, preview)
        self.assertEqual(response["base_times"], ["07:00", "14:00", "21:00"])
        self.assertEqual(response["estimated_extra_24h"], 4)
        self.assertEqual(response["estimated_credits_24h"], 24)
        self.assertEqual(response["plans"][0]["times"], ["00:05", "08:15"])
        self.assertEqual(response["plans"][0]["next_scan_at"], "2026-12-22T08:15:00+08:00")
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 2)
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 0)
        self.assertEqual(self.save(mode="default").status_code, 200)
        self.assertEqual(self.plan()["latest"]["status"], "skipped")
        self.assertIsNone(self.plan()["next_scan_at"])
        self.assertEqual(AdminScanRun.query.filter_by(status="queued").one().target_id, self.oid)
        self.assertEqual(ScanBatch.query.count() + ScanJob.query.count(), 0)

    def test_interval_estimate_dedup_and_expiry(self):
        self.assertEqual(self.save().get_json()["estimated_extra_24h"], 93)
        self.assertEqual(self.save(duration_minutes=60).get_json()["estimated_extra_24h"], 4)
        self.assertEqual(enqueue_extra_scans(now=START + timedelta(minutes=16))["queued"], 0)
        self.assertEqual(enqueue_extra_scans(now=START + timedelta(minutes=30))["queued"], 1)
        self.assertEqual(enqueue_extra_scans(now=START + timedelta(minutes=45))["queued"], 0)
        self.clock.return_value = START + timedelta(minutes=60)
        self.assertEqual(self.plan()["mode"], "default")
        self.assertEqual(self.plan()["estimated_extra_24h"], 0)
        self.assertEqual(enqueue_extra_scans(now=START + timedelta(minutes=75))["queued"], 0)
        self.assertEqual(AdminScanRun.query.count(), 1)

    def test_base_batches_unaffected_even_when_interval_coincides(self):
        self.save()
        for hour in (14, 21, 31):
            now = START + timedelta(hours=hour - 8)
            self.assertEqual(enqueue_extra_scans(now=now)["queued"], 0)
            self.assertEqual(enqueue_daily(now=now)["jobs"], 2)
        self.assertEqual(ScanBatch.query.count(), 3)
        self.assertEqual(ScanJob.query.count(), 6)
        self.assertEqual(AdminScanRun.query.count(), 0)

    def test_success_is_private_and_cumulative_progress_is_billed_once(self):
        def public_rows():
            return {table.__tablename__: db.session.execute(db.select(table.__table__)).all() for table in (
                SteamTarget, Subscription, ScanBatch, ScanJob, Snapshot, SnapshotItem, DailyObservation,
                SystemState, TargetAssetHistory, ItemNameLocalization, LocalizationJob,
            )}

        before = public_rows()

        def fetch(steamid, *, on_progress, **kwargs):
            self.assertEqual(steamid, self.target.steamid)
            on_progress(result(steamid, 1))
            on_progress(result(steamid, 1))
            return result(steamid)

        work = self.queue()
        with mock.patch.object(worker, "run_api_inventory_query", side_effect=fetch) as query:
            worker._process_work(*work)
            worker._process_work(*work)
            query.assert_called_once()
        self.assertEqual(public_rows(), before)
        self.assertEqual(self.cache.read_bytes(), b"{}")
        self.assertEqual(sum(row.credits for row in QuotaUsage.query.filter_by(source="admin_extra")), 9)
        self.assertEqual(quota_status()["billing_used"], 9)
        run = self.plan()["latest_success"]
        self.assertEqual(run["credits"], 9)
        self.assertEqual(run["total_items"], 2)
        self.assertEqual(self.client.get(f"{URL}/{self.tid}/results").get_json()["results"], [run])
        detail = self.client.get(f"{URL}/{self.tid}/results/{run['id']}").get_json()
        self.assertEqual(detail["items"][0]["asset_key"], "111")
        self.archive.assert_called_once_with(self.tid, DUE, detail["items"], complete=True)
        self.assertEqual(self.client.get(f"{URL}/{self.oid}/results/{run['id']}").status_code, 404)
        self.assertEqual(enqueue_extra_scans(now=DUE + timedelta(days=7, minutes=1))["pruned"], 0)
        self.assertEqual(enqueue_extra_scans(now=DUE + timedelta(days=9, minutes=1))["pruned"], 1)
        self.assertIsNone(self.plan()["latest_success"])
        self.assertTrue(AnalysisDay.query.one().private)
        self.assertEqual(AnalysisCursor.query.one().stream, "private")
        self.assertEqual(sum(row.credits for row in QuotaUsage.query.all()), 9)

    def test_archive_failure_rolls_back_snapshot_but_keeps_usage(self):
        work = self.queue()

        def fail_after_write(*args, **kwargs):
            archive_private_snapshot(*args, **kwargs)
            db.session.flush()
            raise RuntimeError("archive failed")

        self.archive.side_effect = fail_after_write
        with mock.patch.object(worker, "run_api_inventory_query", return_value=result(self.target.steamid)):
            worker._process_work(*work)
        self.assertEqual(self.plan()["latest"]["status"], "failed")
        self.assertEqual(QuotaUsage.query.one().credits, 9)
        self.assertEqual(AnalysisDay.query.count() + AnalysisCursor.query.count(), 0)
        self.assertIsNone(AdminScanRun.query.one().payload_gzip)

    def test_expired_before_worker_claim_does_not_spend_credits(self):
        self.save(duration_minutes=16)
        self.assertEqual(enqueue_extra_scans(now=DUE)["queued"], 1)
        with mock.patch.object(worker, "utcnow", return_value=DUE + timedelta(minutes=1)), \
                mock.patch.object(worker, "run_api_inventory_query") as query:
            worker._process_work(*worker.claim_next_work())
            query.assert_not_called()
        self.assertEqual(self.plan()["latest"]["status"], "skipped")
        self.assertEqual(QuotaUsage.query.count(), 0)

    def test_real_engine_throttle_bills_attempts_not_callbacks(self):
        work = self.queue()

        def empty(*args, **kwargs):
            raise HTTPError("local", 410, "", {}, io.BytesIO(b'{"error":"NO_ITEMS"}'))

        with mock.patch.object(worker.RATE_LIMITER, "acquire") as limiter, \
                mock.patch.object(inventory_engine, "steam_urlopen", side_effect=empty):
            worker._process_work(*work)
            self.assertEqual(limiter.call_count, 2)
            inventory_engine.REQUEST_THROTTLE()  # Unrelated jobs must not enter the private ledger.
        self.assertEqual(self.plan()["latest"]["credits"], 6)
        self.assertEqual(self.plan()["latest"]["status"], "success")
        self.assertEqual(sum(row.credits for row in QuotaUsage.query.all()), 6)

    def test_partial_failed_and_interrupted_ledger(self):
        work = self.queue()
        partial = result(self.target.steamid, 0)
        partial["quality"]["comparable"] = False
        partial["coverage"]["status"] = "partial"
        with mock.patch.object(worker, "run_api_inventory_query", return_value=partial):
            worker._process_work(*work)
        self.assertEqual(self.plan()["latest"]["status"], "failed")
        self.assertIsNone(self.plan()["latest_success"])
        self.assertEqual(QuotaUsage.query.count(), 0)
        self.assertEqual(enqueue_extra_scans(now=DUE + timedelta(minutes=15))["queued"], 1)
        with mock.patch.object(worker, "utcnow", return_value=DUE + timedelta(minutes=15)), \
                mock.patch.object(worker.RATE_LIMITER, "acquire"), \
                mock.patch.object(inventory_engine, "steam_urlopen", side_effect=RuntimeError("secret URL")):
            worker._process_work(*worker.claim_next_work())
        self.assertNotIn("secret", self.plan()["latest"]["error"])
        self.assertEqual(QuotaUsage.query.one().credits, 3)
        self.archive.assert_not_called()
        self.assertEqual(enqueue_extra_scans(now=DUE + timedelta(minutes=30))["queued"], 1)
        self.assertIsNotNone(worker.claim_next_work())
        self.assertEqual(worker.recover_interrupted_jobs(), 1)
        self.assertIsNone(worker.claim_next_work())

    def test_worker_rechecks_permissions_and_cascades_deleted_target(self):
        work = self.queue()
        self.admin.is_active = False
        db.session.commit()
        with mock.patch.object(worker, "run_api_inventory_query") as query:
            worker._process_work(*work)
            query.assert_not_called()
        self.assertEqual(AdminScanRun.query.one().status, "skipped")
        db.session.delete(self.target)
        db.session.commit()
        self.assertEqual(AdminScanRun.query.count() + AdminScanPlan.query.count(), 0)

    def test_inflight_public_job_wins(self):
        work = self.queue()
        db.session.add(ScanJob(target_id=self.tid, steamid=self.target.steamid, status="running"))
        db.session.commit()
        with mock.patch.object(worker, "run_api_inventory_query") as query:
            worker._process_work(*work)
            query.assert_not_called()
        self.assertEqual(self.plan()["latest"]["status"], "skipped")
        self.assertEqual(QuotaUsage.query.count(), 0)
