"""同一仓库、不同订阅的首扫与固定轮端到端回归。所有上游请求只用本地夹具。"""
import gzip
import importlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from cs2_inventory.analysis.archive import unpack
from cs2_inventory.database import db
from cs2_inventory.models import (
    DailyObservation,
    ScanBatch,
    ScanJob,
    Snapshot,
    SteamTarget,
    Subscription,
    SubscriptionScan,
    TargetAssetHistory,
    User,
    beijing_iso,
)
from cs2_inventory.reporting_backfill import backfill
from cs2_inventory.services import (
    add_monitor,
    delete_monitor,
    delete_user_account,
    prune_expired,
    store_snapshot,
    target_public,
)
from cs2_inventory.unified import unify_inventory
from cs2_inventory.worker import process_job, recover_interrupted_jobs
from tests import test_api_inventory as fixtures
from tests import test_inventory_timeline as history
from tests.test_api_inventory import ordinary, protected
from tests.test_inventory_timeline import asset

NOW = datetime(2026, 12, 26, 14, tzinfo=timezone.utc)  # 北京时间 22:00
FEED = "/api/dashboard/protected-additions"


class SubscriptionScanTests(unittest.TestCase):
    tearDown = fixtures.ApiInventoryTests.tearDown
    query = fixtures.ApiInventoryTests.query
    client = fixtures.ApiInventoryTests.client
    extra = history.TimelineTests.extra

    def setUp(self):
        fixtures.ApiInventoryTests.setUp(self)
        Subscription.query.delete()
        self.second = User(username="second", role="user", account_kind="internal", password_hash="fixture")
        db.session.add(self.second)
        db.session.commit()
        self.a, self.b, self.owner = (self.client(u) for u in (self.user, self.second, self.admin))
        self.url = f"/api/monitors/{self.target.id}"
        for mod in ("protected_feed", "analysis.access", "entitlements", "dashboard", "dashboard_overview"):
            self.enterContext(patch(f"cs2_inventory.{mod}.utcnow", return_value=NOW))

    def subscribe(self, user, hour):
        _, job, _ = add_monitor(user, self.target.steamid)
        self.assertIsNotNone(job)
        sub = Subscription.query.filter_by(user_id=user.id, target_id=self.target.id).one()
        sub.created_at = NOW + timedelta(hours=hour, minutes=-1)
        job.created_at = sub.created_at + timedelta(milliseconds=1)
        db.session.commit()
        return job

    def scan(self, job, hour, keys, *, progress=False, only=None):
        stamp = NOW + timedelta(hours=hour)
        job.started_at, job.status = stamp - timedelta(seconds=2), "running"
        db.session.commit()
        steps = []
        first, second = sum((protected(key) for key in keys), []), ordinary(())
        if only == "protected":
            second = fixtures.engine.SteamQueryError("HTTP 451")
        elif only == "other":
            first, second = fixtures.engine.SteamQueryError("HTTP 451"), ordinary(keys)
        result, _ = self.query(first=first, second=second, round_id=job.id, on_progress=steps.append)

        def run(*args, **kwargs):
            if progress:
                kwargs["on_progress"](steps[0])
            return result
        with patch("cs2_inventory.worker.run_api_inventory_query", side_effect=run), \
             patch("cs2_inventory.worker.utcnow", return_value=stamp + timedelta(seconds=1)), \
             patch("cs2_inventory.services.utcnow", return_value=stamp), \
             patch("cs2_inventory.worker.fetch_persona_name", return_value="测试"):
            process_job(job.id)
        self.assertEqual(job.status, "completed", job.error)
        return Snapshot.query.order_by(Snapshot.id.desc()).first()

    def scheduled(self, hour, keys, slot="R3", *, only=None):
        day = beijing_iso(NOW + timedelta(hours=hour))[:10]
        batch = ScanBatch(kind="daily", slot_key=f"{day}-{slot}")
        db.session.add(batch)
        db.session.flush()
        job = ScanJob(target_id=self.target.id, steamid=self.target.steamid,
                      kind="daily" if slot == "R2" else "daily_light", batch_id=batch.id)
        db.session.add(job)
        db.session.flush()
        return self.scan(job, hour, keys, only=only)

    def restore_links(self):
        migration = importlib.import_module("migrations.versions.20261227_14_subscription_scans")
        SubscriptionScan.query.delete()
        db.session.commit()
        migration._backfill(db.session.connection())
        db.session.expire_all()

    def test_post_poll_sources_and_revision_are_personal(self):
        csrf = self.a.get("/api/bootstrap").json["csrf_token"]
        args = dict(json={"steamid": self.target.steamid}, headers={"X-CSRF-Token": csrf})
        response = self.a.post("/api/monitors", **args)
        self.assertEqual(response.status_code, 201)
        data = response.json
        self.assertFalse(data["created_target"])
        self.assertTrue(data["monitor"]["updating"])
        job_id = data["job_id"]
        self.assertIsNotNone(job_id)
        self.assertEqual(data["monitor"]["initial_job_id"], job_id)
        self.assertEqual(self.a.get(f"/api/jobs/{job_id}").json["status"], "queued")
        self.assertIsNone(self.a.post("/api/monitors", **args).json["job_id"])
        self.assertEqual(ScanJob.query.count(), 1)
        before = self.a.get(self.url + "/revision").json["revision"]
        first = self.scan(db.session.get(ScanJob, job_id), -12, ["100", "101"], progress=True)
        status = self.a.get(f"/api/jobs/{job_id}")
        self.assertIn("no-store", status.headers["Cache-Control"])
        self.assertEqual(status.json["result"], {"target_id": self.target.id, "snapshot_id": first.id})
        self.assertNotIn("diagnostics", status.get_data(as_text=True))
        self.assertNotIn("protected_signal", status.get_data(as_text=True))
        monitor = self.a.get("/api/monitors").json
        self.assertEqual(monitor["latest_scan_at"], beijing_iso(first.scanned_at))
        self.assertEqual(monitor["items"][0]["latest"]["id"], first.id)
        self.assertFalse(monitor["items"][0]["updating"])
        detail = self.a.get(self.url).json
        self.assertNotEqual(detail["revision"], before)
        self.assertEqual(detail["revision"], self.a.get(self.url + "/revision").json["revision"])
        self.assertEqual([r["id"] for r in detail["history"]], [first.id])
        self.assertEqual(detail["timeline"][0]["scan_source"], "initial")
        self.assertEqual(detail["inventory_sections"]["protected"]["total_items"], 2)
        self.assertEqual(self.a.get(self.url + f"/snapshots/{first.id}").json["snapshot"]["scan_source"], "initial")
        self.assertEqual(self.a.get(self.url + f"/snapshots/{first.id - 1}").status_code, 404)
        self.assertEqual(self.owner.get(self.url + f"/snapshots/{first.id - 1}").status_code, 200)
        self.assertEqual(self.b.get(f"/api/jobs/{job_id}").status_code, 404)
        self.assertEqual(self.client(self.other_admin).get(f"/api/jobs/{job_id}").status_code, 404)

    def test_two_subscribers_keep_separate_baselines_through_extra_scans_and_fixed_rounds(self):
        first_job = self.subscribe(self.user, -12)
        initial = self.scan(first_job, -12, ["100", "101"])
        before = self.a.get(self.url).json["revision"]
        feed_before = self.a.get(FEED).json
        self.assertIsNone(feed_before["summary"]["added_units"])
        self.assertEqual(feed_before["summary"]["baseline_accounts"], 1)
        self.assertEqual(self.a.get("/api/analysis/warehouses").json["rows"][0]["locked"], 2)
        self.assertEqual(self.a.get("/api/monitors?include_protected_summary=1").json["protected_summary"]["items"], 2)
        self.assertIsNone(self.a.get("/api/analysis/matrix").json["today_total"])
        self.assertEqual(self.a.get("/api/dashboard").json["summary"]["observed"], 1)
        today = self.a.get("/api/dashboard/overview").json["trend"][-1]
        self.assertEqual((today["observed_accounts"], today["compared_accounts"]), (1, 0))
        self.assertIsNone(today["increase"])
        self.assertEqual(DailyObservation.query.count(), 0)
        self.assertEqual(backfill()["assets"], 0)
        self.assertEqual(TargetAssetHistory.query.count(), 0)
        next_job = self.subscribe(self.second, -11)
        self.assertNotEqual(first_job.id, next_job.id)
        self.assertFalse(self.a.get(self.url).json["monitor"]["updating"])
        self.assertIsNone(self.b.get(self.url).json["snapshot"])
        self.assertEqual(self.b.get("/api/monitors?warehouse_filter=protected").json["total"], 0)
        self.assertEqual(self.b.get("/api/dashboard").json["summary"]["observed"], 0)
        self.assertEqual(self.b.get("/api/dashboard/overview").json["trend"][-1]["observed_accounts"], 0)
        second = self.scan(next_job, -11, ["100"])
        extra = self.extra(NOW - timedelta(hours=10), asset("103", "加扫", 3, True))
        db.session.commit()
        self.assertEqual(self.a.get(FEED).json, feed_before)
        self.assertEqual(self.a.get(self.url).json["revision"], before)
        self.assertEqual(self.b.get(self.url).json["snapshot"]["id"], second.id)
        self.assertEqual(self.b.get("/api/monitors?warehouse_filter=protected").json["protected_summary"]["items"], 1)
        self.assertEqual(self.owner.get(self.url).json["snapshot"]["id"], f"a:{extra.id}")
        self.assertEqual(self.a.get(self.url + f"/snapshots/{second.id}").status_code, 404)
        self.assertEqual(self.b.get(self.url + f"/snapshots/{initial.id}").status_code, 404)
        self.assertEqual(self.b.get(self.url + f"/snapshots/a:{extra.id}").status_code, 404)
        self.assertEqual(self.b.get(self.url + f"/compare?from={initial.id}&to={second.id}").status_code, 404)
        self.assertEqual(self.b.get("/api/analysis/warehouses").json["rows"][0]["locked"], 1)
        self.assertIsNone(self.b.get(FEED).json["summary"]["added_units"])
        self.assertIsNone(self.b.get(FEED + "?slot=14").json["updated_at"])
        current = self.scheduled(-8, ["100", "101", "102"])
        for client, base, delta in ((self.a, initial, 1), (self.b, second, 2)):
            detail = client.get(self.url).json
            self.assertEqual([r["id"] for r in detail["timeline"]], [current.id, base.id])
            self.assertEqual(detail["timeline"][0]["scan_source"], "scheduled")
            self.assertEqual(detail["snapshot"]["id"], current.id)
            compare = client.get(self.url + f"/compare?from=s:{base.id}&to=s:{current.id}").json
            self.assertEqual(sum(r["count"] for r in compare["diff"]["added"]), delta)
            for path in ("", "?slot=14", "?date=recent"):
                report = client.get(FEED + path).json
                self.assertEqual(report["summary"]["added_units"], delta)
                self.assertEqual(report["targets"][0]["baseline_at"], beijing_iso(base.scanned_at))
            self.assertEqual(client.get("/api/analysis/matrix").json["today_total"], delta)
        self.scheduled(-1, ["100", "101", "102", "103"], slot="R5")
        for client in (self.a, self.b):
            data = client.get(FEED).json
            self.assertEqual(data["summary"]["added_units"], 1)
            self.assertEqual(data["targets"][0]["baseline_at"], beijing_iso(current.scanned_at))
        current_id = current.id
        with patch("cs2_inventory.services.utcnow", return_value=NOW + timedelta(days=3)):
            prune_expired()
        # 次日以后按天压缩快照，不丢失两个订阅者各自的首扫与首轮增量。
        self.assertIsNone(db.session.get(Snapshot, current_id))
        for client, base, delta in ((self.a, initial, 1), (self.b, second, 2)):
            self.assertEqual(client.get(self.url + f"/snapshots/{base.id}").status_code, 200)
            self.assertEqual(client.get(FEED + "?slot=14").json["summary"]["added_units"], delta)
            self.assertEqual(client.get("/api/analysis/matrix").json["today_total"], delta + 1)

    def test_interrupted_progress_is_not_published_before_retry_settles(self):
        job = self.subscribe(self.user, -12)
        job.status = "running"
        steps = []
        self.query(round_id=job.id, on_progress=steps.append)
        with patch("cs2_inventory.services.utcnow", return_value=NOW - timedelta(hours=12)):
            progress = store_snapshot(self.target, unify_inventory(steps[0]))
        db.session.commit()
        self.assertEqual(self.a.get(self.url).json["history"], [])
        self.assertEqual(self.a.get(self.url + f"/snapshots/{progress.id}").status_code, 404)
        self.assertEqual(recover_interrupted_jobs(), 1)
        self.assertEqual(job.status, "queued")
        self.assertEqual(self.a.get(self.url).json["monitor"]["initial_job_id"], job.id)
        row = self.scan(job, -11, ["111"])
        self.assertEqual([r["id"] for r in self.a.get(self.url).json["history"]], [row.id])
        self.assertEqual(SubscriptionScan.query.one().snapshot_id, row.id)

    def test_deleted_account_cancels_queued_work_without_harming_other_subscribers(self):
        first = self.scan(self.subscribe(self.user, -12), -12, ["100"])
        pending = self.subscribe(self.second, -11)
        pending_id = pending.id
        self.assertEqual(delete_user_account(self.second), 0)
        self.assertEqual(db.session.get(ScanJob, pending_id).status, "cancelled")
        with patch("cs2_inventory.worker.run_api_inventory_query") as upstream:
            process_job(pending_id)
            upstream.assert_not_called()
        self.assertEqual(self.target.scan_status, "ready")
        self.assertEqual(self.a.get(self.url).json["snapshot"]["id"], first.id)

    def test_partial_final_publishes_only_the_trusted_protected_partition(self):
        job = self.subscribe(self.user, -12)
        result, _ = self.query(first=protected("100"), second=fixtures.engine.SteamQueryError("HTTP 451"),
                               round_id=job.id)
        with patch("cs2_inventory.worker.run_api_inventory_query", return_value=result), \
             patch("cs2_inventory.services.utcnow", return_value=NOW - timedelta(hours=12)), \
             patch("cs2_inventory.worker.fetch_persona_name", return_value="测试"):
            process_job(job.id)
        self.assertEqual(job.status, "completed")
        detail = self.a.get(self.url).json
        self.assertEqual(detail["inventory_sections"]["protected"]["total_items"], 1)
        self.assertIsNone(detail["inventory_sections"]["other"]["total_items"])
        self.assertIsNone(detail["total_items"])
        self.assertEqual(detail["history"][0]["scan_source"], "initial")
        self.assertEqual(detail["timeline"], [])
        self.scheduled(-8, ["100", "101"])
        self.assertIsNone(self.a.get(FEED).json["summary"]["added_units"])

    def test_concurrent_new_subscriptions_and_rejoin_never_share_a_job(self):
        a = self.subscribe(self.user, -12)
        b = self.subscribe(self.second, -12)
        self.assertNotEqual(a.id, b.id)
        self.assertFalse(delete_monitor(self.user, self.target))
        replacement = self.subscribe(self.user, -11)
        self.assertNotIn(replacement.id, (a.id, b.id))
        self.assertEqual(self.a.get(f"/api/jobs/{a.id}").status_code, 404)
        with patch("cs2_inventory.worker.run_api_inventory_query") as provider:
            process_job(a.id)
            provider.assert_not_called()
        self.assertEqual(a.status, "cancelled")
        self.scan(b, -11, ["100"])
        self.assertIsNone(self.a.get(self.url).json["snapshot"])
        row = self.scan(replacement, -10, ["101"])
        self.assertFalse(delete_monitor(self.user, self.target))
        self.subscribe(self.user, -9)
        self.assertEqual(self.a.get(self.url + f"/snapshots/{row.id}").status_code, 404)
        self.assertEqual(self.owner.get(self.url + f"/snapshots/{row.id}").status_code, 200)

    def test_grace_excludes_later_rounds_and_preserves_initial_snapshot(self):
        job = self.subscribe(self.user, -12)
        first = self.scan(job, -12, ["100"])
        self.subscribe(self.second, -10)
        self.user.account_kind, self.user.plan = "customer", "monthly"
        self.user.activation_expires_at = NOW - timedelta(hours=9)
        db.session.commit()
        self.scheduled(-8, ["100", "101"])
        with patch("cs2_inventory.services.utcnow", return_value=NOW + timedelta(days=3)):
            prune_expired()
        self.assertEqual(self.a.get(self.url).json["snapshot"]["id"], first.id)
        self.assertEqual(self.a.get("/api/analysis/warehouses").json["rows"][0]["locked"], 1)
        self.assertIsNone(self.a.get(FEED).json["summary"]["added_units"])
        self.user.activation_expires_at = NOW - timedelta(days=8)
        db.session.commit()
        self.assertEqual(self.a.get(self.url).status_code, 404)
        self.assertEqual(self.a.get(f"/api/jobs/{job.id}").status_code, 404)

    def test_failure_only_updates_owner_and_does_not_leak_provider_error(self):
        job = self.subscribe(self.user, -12)
        before = self.a.get(self.url + "/revision").json["revision"]
        with patch("cs2_inventory.worker.run_api_inventory_query", side_effect=RuntimeError("raw upstream URL")):
            process_job(job.id)
        self.assertEqual(self.a.get(f"/api/jobs/{job.id}").json["status"], "failed")
        self.assertNotIn("upstream", self.a.get(f"/api/jobs/{job.id}").get_data(as_text=True))
        detail = self.a.get(self.url).json
        self.assertNotEqual(detail["revision"], before)
        self.assertFalse(detail["monitor"]["updating"])
        self.assertEqual(detail["monitor"]["initial_scan_status"], "failed")
        self.assertEqual(detail["monitor"]["inventory_notice"], "failed")
        self.assertIsNone(detail["snapshot"])

    def test_attention_and_errors_follow_only_the_viewers_latest_visible_result(self):
        url = "/api/monitors?warehouse_filter=attention"

        def attention():
            return tuple(client.get(url).json["total"] for client in (self.a, self.b))

        good = self.scan(self.subscribe(self.user, -12), -12, ["100"])
        other = self.subscribe(self.second, -11)
        self.assertEqual(attention(), (0, 0))
        other.status, other.finished_at = "failed", NOW - timedelta(hours=11)
        other.error = "steamwebapi: HTTP 403: {\"error\": \"PRIVATE\"}"
        self.target.scan_status, self.target.last_error = "private", "另一位用户的错误"
        db.session.commit()
        self.assertEqual(attention(), (0, 1))
        failed = self.b.get(url).json["items"][0]
        self.assertEqual(failed["inventory_notice"], "private")
        self.assertNotIn("inventory_notice", self.a.get(self.url).json["monitor"])
        self.assertNotIn("scan_status", failed)
        self.assertNotIn("steamwebapi", str(failed))
        mine = target_public(self.target, user=self.user)
        self.assertEqual((mine["scan_status"], mine["last_error"]), ("ready", None))
        self.assertEqual(mine["last_scan_at"], beijing_iso(good.scanned_at))
        self.assertEqual(self.owner.get("/api/admin/targets?warehouse_filter=attention").json["total"], 1)

        # 另一个人的成功或失败都不能改写我的失败原因。
        self.target.scan_status, self.target.last_error = "ready", None
        db.session.commit()
        self.assertEqual(attention(), (0, 1))
        card = target_public(self.target, user=self.second)
        self.assertEqual((card["scan_status"], card["last_error"]), ("private", "已私密"))
        other.status = "cancelled"
        db.session.commit()
        self.assertEqual(attention(), (0, 1))
        self.assertEqual(self.b.get(url).json["items"][0]["initial_scan_status"], "cancelled")

        shared = self.scheduled(-9, ["101"])
        self.assertEqual(attention(), (0, 0))
        self.assertNotIn("initial_scan_status", self.b.get(self.url).json["monitor"])
        self.assertNotIn("inventory_notice", self.b.get(self.url).json["monitor"])
        shared.coverage = "partial"
        db.session.commit()
        self.assertEqual(attention(), (1, 1))
        for viewer in (self.user, self.second):
            self.assertEqual(target_public(self.target, user=viewer)["scan_status"], "partial")

    def test_visible_scheduled_failure_survives_another_subscribers_later_initial_success(self):
        self.scan(self.subscribe(self.user, -12), -12, ["100"])
        batch = ScanBatch(kind="daily", slot_key="2026-12-26-R3")
        db.session.add(batch)
        db.session.flush()
        failed = NOW - timedelta(hours=10)
        db.session.add(ScanJob(target_id=self.target.id, steamid=self.target.steamid, kind="daily_light",
                               status="failed", batch_id=batch.id, finished_at=failed, error="raw supplier detail"))
        db.session.commit()
        self.scan(self.subscribe(self.second, -8), -8, ["102"])
        url = "/api/monitors?warehouse_filter=attention"
        self.assertEqual(self.a.get(url).json["total"], 1)
        self.assertEqual(self.b.get(url).json["total"], 0)
        card = target_public(self.target, user=self.user)
        self.assertEqual((card["scan_status"], card["last_error"]), ("failed", "扫描失败"))
        self.assertEqual(card["last_scan_at"], beijing_iso(failed))
        for visible in (self.a.get(url).json["items"][0], self.a.get(self.url).json["monitor"]):
            self.assertEqual(visible["inventory_notice"], "failed")
            self.assertNotIn("scan_status", visible)
            self.assertNotIn("supplier", str(visible))
        self.assertNotIn("inventory_notice", self.b.get(self.url).json["monitor"])
        self.assertEqual(card["total_items"], 1)
        self.assertEqual(target_public(self.target, user=self.second)["scan_status"], "ready")

    def test_legacy_backfill_matches_active_subscription_job_and_final_only(self):
        migration = importlib.import_module("migrations.versions.20261227_14_subscription_scans")
        job = self.subscribe(self.user, -12)
        first = self.scan(job, -12, ["100"], progress=True)
        stale = self.subscribe(self.second, -11)
        self.scan(stale, -11, ["101"])
        current = self.scheduled(-8, ["100", "101"])
        second = Subscription.query.filter_by(user_id=self.second.id).one()
        second.created_at = NOW - timedelta(hours=9)
        SubscriptionScan.query.delete()
        db.session.commit()
        for _ in range(2):
            migration._backfill(db.session.connection())
        db.session.expire_all()
        self.assertEqual(SubscriptionScan.query.count(), 1)
        self.assertEqual(SubscriptionScan.query.one().snapshot_id, first.id)
        self.assertEqual([r["id"] for r in self.a.get(self.url).json["history"]], [current.id, first.id])
        self.assertEqual([r["id"] for r in self.b.get(self.url).json["history"]], [current.id])
        self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 1)

    def test_migration_does_not_reuse_initial_baseline_after_daily_compaction(self):
        first = self.scan(self.subscribe(self.user, -48), -48, ["1"])
        removed = self.scheduled(-39, ["1", "2"], "R2").id
        close = self.scheduled(-25, ["1", "2", "3"], "R5")
        SubscriptionScan.query.delete()
        db.session.commit()
        with patch("cs2_inventory.services.utcnow", return_value=NOW + timedelta(days=2)):
            prune_expired()
        self.assertIsNone(db.session.get(Snapshot, removed))
        self.assertEqual(ScanJob.query.filter_by(status="completed").count(), 3)
        self.restore_links()
        self.assertEqual(self.a.get(self.url + f"/snapshots/{first.id}").status_code, 200)
        self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 1)
        self.scheduled(-15, ["1", "2", "3", "4"], "R2")
        data = self.a.get(FEED).json
        self.assertEqual(data["targets"][0]["baseline_at"], beijing_iso(close.scanned_at))
        self.assertEqual(data["summary"]["added_units"], 1)
        self.assertEqual(self.a.get("/api/analysis/matrix").json["today_total"], 1)
        report = unpack(SubscriptionScan.query.one().report)
        self.assertNotIn("signal", report)
        self.assertNotIn("event", report)

    def test_migration_checks_each_subscribers_own_adjacent_round(self):
        first = self.scan(self.subscribe(self.user, -24), -24, ["1"])
        morning = self.scheduled(-15, ["1", "2"], "R2")
        morning_time = beijing_iso(morning.scanned_at)
        second = self.scan(self.subscribe(self.second, -13), -13, ["1", "2", "3"])
        self.scheduled(-8, ["1", "2", "3", "4"])
        db.session.delete(morning)
        self.restore_links()
        for client, own, hidden, baseline, added in (
            (self.a, first, second, morning_time, 2),
            (self.b, second, first, beijing_iso(second.scanned_at), 1),
        ):
            self.assertEqual(client.get(self.url + f"/snapshots/{own.id}").status_code, 200)
            self.assertEqual(client.get(self.url + f"/snapshots/{hidden.id}").status_code, 404)
            data = client.get(FEED).json
            self.assertEqual(data["targets"][0]["baseline_at"], baseline)
            self.assertEqual(data["summary"]["added_units"], added)
            self.assertEqual(client.get("/api/analysis/matrix").json["today_total"], added)

    def test_migration_does_not_replay_a_new_subscribers_round_into_an_existing_link(self):
        self.scan(self.subscribe(self.user, -24), -24, ["1"])
        existing = SubscriptionScan.query.one()
        original = existing.report
        second = self.subscribe(self.second, -13)
        self.scan(second, -13, ["1", "2"])
        self.scheduled(-8, ["1", "2", "3"])
        existing.report = original
        SubscriptionScan.query.filter_by(job_id=second.id).delete()
        db.session.commit()
        migration = importlib.import_module("migrations.versions.20261227_14_subscription_scans")
        migration._backfill(db.session.connection())
        db.session.expire_all()
        self.assertEqual(existing.report, original)
        self.assertEqual(self.b.get(FEED).json["summary"]["added_units"], 1)

    def test_migration_restores_distinct_first_protected_and_first_complete_rounds(self):
        self.scan(self.subscribe(self.user, -12), -12, ["1"])
        partial = self.scheduled(-8, ["1", "2"], only="protected")
        full = self.scheduled(-1, ["1", "2", "3"], "R5")
        self.restore_links()
        report = unpack(SubscriptionScan.query.one().report)
        self.assertEqual(report["signal_slot"], partial.scheduled_slot)
        self.assertEqual(report["event_slot"], full.scheduled_slot)
        self.assertEqual(self.a.get(FEED + "?slot=14").json["summary"]["added_units"], 1)
        self.assertEqual(self.a.get("/api/analysis/matrix").json["today_total"], 2)

    def test_migration_skips_a_verified_other_only_round(self):
        self.scan(self.subscribe(self.user, -12), -12, ["1"])
        self.scheduled(-8, ["1", "2"], only="other")
        full = self.scheduled(-1, ["1", "2", "3"], "R5")
        self.restore_links()
        report = unpack(SubscriptionScan.query.one().report)
        self.assertEqual(report["signal_slot"], full.scheduled_slot)
        self.assertEqual(report["event_slot"], full.scheduled_slot)
        self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 2)
        self.assertEqual(self.a.get("/api/analysis/matrix").json["today_total"], 2)

    def test_migration_keeps_first_comparison_pending_when_no_successor_has_run(self):
        first = self.scan(self.subscribe(self.user, -12), -12, ["1"])
        self.restore_links()
        self.scheduled(-8, ["1", "2"])
        data = self.a.get(FEED).json
        self.assertEqual(data["targets"][0]["baseline_at"], beijing_iso(first.scanned_at))
        self.assertEqual(data["summary"]["added_units"], 1)
        self.assertEqual(self.a.get("/api/analysis/matrix").json["today_total"], 1)

    def test_migration_does_not_skip_a_round_with_missing_quality_or_item_rows(self):
        self.scan(self.subscribe(self.user, -24), -24, ["1"])
        morning = self.scheduled(-15, ["1", "2"], "R2")
        self.scheduled(-8, ["1", "2", "3"])
        original = morning.payload_gzip
        quality = json.loads(gzip.decompress(original))["quality"]
        for missing in ("quality", "items"):
            with self.subTest(missing=missing):
                if missing == "quality":
                    remaining = {"final": True, "scan_round": quality["scan_round"]}
                    morning.payload_gzip = gzip.compress(json.dumps({"quality": remaining}).encode())
                else:
                    morning.payload_gzip = original
                    db.session.delete(morning.items[-1])
                self.restore_links()
                report = unpack(SubscriptionScan.query.one().report)
                self.assertNotIn("signal", report)
                self.assertNotIn("event", report)
                self.assertEqual(self.a.get(FEED).json["summary"]["added_units"], 1)
                self.assertEqual(self.a.get("/api/analysis/matrix").json["today_total"], 1)

    def test_migration_keeps_owned_first_snapshot_when_its_item_rows_are_incomplete(self):
        first = self.scan(self.subscribe(self.user, -12), -12, ["1"])
        self.scheduled(-8, ["1", "2"])
        db.session.delete(first.items[0])
        self.restore_links()
        self.assertEqual(SubscriptionScan.query.one().snapshot_id, first.id)
        self.assertEqual(self.a.get(self.url + f"/snapshots/{first.id}").status_code, 200)
        self.assertIsNone(self.a.get(FEED).json["summary"]["added_units"])

    def test_foreign_key_cleanup_never_authorizes_reused_snapshot_id(self):
        job = self.subscribe(self.user, -12)
        first = self.scan(job, -12, ["100"])
        snapshot_id = first.id
        db.session.delete(first)
        db.session.commit()
        self.assertIsNone(SubscriptionScan.query.one().snapshot_id)
        data, _ = self.query(round_id="unassigned")
        unrelated = store_snapshot(self.target, unify_inventory(data))
        db.session.commit()
        self.assertEqual(unrelated.id, snapshot_id)
        self.assertEqual(self.a.get(self.url + f"/snapshots/{snapshot_id}").status_code, 404)

    def test_late_success_and_failure_cannot_overwrite_recreated_target_with_reused_ids(self):
        owner = self.user.id
        original = self.subscribe(self.user, -12)
        job_id, target_id = original.id, original.target_id
        result, _ = self.query(round_id=job_id)
        for fail in (False, True):
            def replace(*args, **kwargs):
                with self.app.app_context():
                    member = db.session.get(User, owner)
                    self.assertTrue(delete_monitor(member, db.session.get(SteamTarget, target_id)))
                    target, new_job, _ = add_monitor(member, f"7656119800000123{int(fail)}")
                    self.assertEqual((target.id, new_job.id), (target_id, job_id))
                if fail:
                    raise RuntimeError("旧请求失败")
                return result

            with patch("cs2_inventory.worker.run_api_inventory_query", side_effect=replace), \
                 patch("cs2_inventory.worker.fetch_persona_name", return_value="旧账号"):
                process_job(job_id)
            db.session.expire_all()
            replacement = db.session.get(ScanJob, job_id)
            self.assertEqual(replacement.status, "queued")
            self.assertEqual(replacement.steamid, f"7656119800000123{int(fail)}")
            self.assertEqual(Snapshot.query.count(), 0)
            self.assertIsNone(SubscriptionScan.query.one().snapshot_id)
