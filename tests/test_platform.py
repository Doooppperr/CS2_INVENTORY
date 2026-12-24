from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from bs4 import BeautifulSoup
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from cs2_inventory.app import bootstrap_data, create_app
from cs2_inventory.cli import enqueue_daily, scheduled_slot_key
from cs2_inventory.database import db
from cs2_inventory.localization import repair_retained_snapshots
from cs2_inventory.models import (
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
    User,
    beijing_iso,
    utcnow,
)
from cs2_inventory.services import (
    add_monitor,
    prune_expired,
    quota_allows_scan,
    quota_status,
    snapshot_diff,
    snapshot_public,
    store_snapshot,
)
from cs2_inventory.unified import unify_inventory
from cs2_inventory.worker import (
    estimate_inventory_credits,
    finish_batch,
    process_job,
    profile_refresh_due,
    recover_interrupted_jobs,
)


class PlatformTests(unittest.TestCase):
    def test_beijing_timestamp_serialization(self):
        expected = "2026-08-14T18:00:00+08:00"
        self.assertEqual(beijing_iso(datetime(2026, 8, 14, 10, 0, 0)), expected)
        self.assertEqual(
            beijing_iso(datetime(2026, 8, 14, 10, 0, 0, tzinfo=timezone.utc)),
            expected,
        )

    def test_profile_refresh_accepts_sqlite_naive_datetime(self):
        self.assertFalse(profile_refresh_due(datetime.now(), days=7))
        self.assertTrue(profile_refresh_due(datetime.now() - timedelta(days=8), days=7))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.app = create_app({
            "TESTING": True,
            "STATE_DIR": root,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{(root / 'test.db').as_posix()}",
            "SECRET_KEY": "test-secret",
            "PASSWORD_VAULT_KEY": "test-password-vault-key",
            "SESSION_COOKIE_PATH": "/",
            "STEAMWEBAPI_KEY": "test-key",
            "OBSERVATION_CACHE": str(root / "observations.json"),
        })
        self.client = self.app.test_client()
        with self.app.app_context():
            test_hash = generate_password_hash("platform-test-password")
            User.query.filter(User.username.in_(["cs2inventory_admin", "cs2inventory_user"])).update(
                {User.password_hash: test_hash}, synchronize_session=False
            )
            db.session.commit()
            self.bootstrap_target_count = SteamTarget.query.count()
            self.bootstrap_marker = db.session.get(SystemState, "bootstrap_seed_version").value
            user = User.query.filter_by(username="cs2inventory_user").one()
            for steamid in ("76561198441561382", "76561199771254049", "76561198413577373"):
                add_monitor(user, steamid)

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.session.remove()
            db.engine.dispose()
        self.temp.cleanup()

    def csrf(self):
        return self.client.get("/api/bootstrap").get_json()["csrf_token"]

    def login(self, username="cs2inventory_user", password="platform-test-password"):
        response = self.client.post("/api/auth/login", json={"username": username, "password": password}, headers={"X-CSRF-Token": self.csrf()})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["csrf_token"]

    def test_bootstrap_accounts_are_hashed_without_seeded_monitors(self):
        with self.app.app_context():
            admin = User.query.filter_by(username="cs2inventory_admin").one()
            user = User.query.filter_by(username="cs2inventory_user").one()
            self.assertEqual(admin.role, "admin")
            self.assertTrue(admin.password_hash.startswith("scrypt:"))
            self.assertTrue(user.password_hash.startswith("scrypt:"))
            self.assertEqual(self.bootstrap_target_count, 0)
            self.assertEqual(self.bootstrap_marker, "1")

    def test_deleted_seed_target_and_account_are_not_recreated_on_bootstrap(self):
        token = self.login("cs2inventory_admin")
        with self.app.app_context():
            target = SteamTarget.query.filter_by(steamid="76561199771254049").one()
            user = User.query.filter_by(username="cs2inventory_user").one()
            target_id, user_id = target.id, user.id
        response = self.client.delete(f"/api/admin/targets/{target_id}", headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200, response.get_json())
        response = self.client.delete(f"/api/admin/users/{user_id}", headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200, response.get_json())
        with self.app.app_context():
            bootstrap_data()
            self.assertIsNone(User.query.filter_by(username="cs2inventory_user").first())
            self.assertIsNone(SteamTarget.query.filter_by(steamid="76561199771254049").first())

    def test_admin_user_delete_preserves_shared_target_and_removes_exclusive_target(self):
        with self.app.app_context():
            victim = User(
                username="victim", password_hash="hash", role="user",
                account_kind="internal", plan="permanent",
            )
            db.session.add(victim)
            db.session.commit()
            shared = SteamTarget.query.filter_by(steamid="76561198441561382").one()
            db.session.add(Subscription(user_id=victim.id, target_id=shared.id))
            db.session.commit()
            exclusive, _job, _created = add_monitor(victim, "76561199000000123")
            victim_id, shared_id, exclusive_id = victim.id, shared.id, exclusive.id
        token = self.login("cs2inventory_admin")
        response = self.client.delete(f"/api/admin/users/{victim_id}", headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["deleted_targets"], 1)
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, victim_id))
            self.assertIsNotNone(db.session.get(SteamTarget, shared_id))
            self.assertIsNone(db.session.get(SteamTarget, exclusive_id))

    def test_admin_cannot_delete_current_account_or_soft_disable_users(self):
        token = self.login("cs2inventory_admin")
        with self.app.app_context():
            admin_id = User.query.filter_by(username="cs2inventory_admin").one().id
            user_id = User.query.filter_by(username="cs2inventory_user").one().id
        response = self.client.delete(f"/api/admin/users/{admin_id}", headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 400, response.get_json())
        response = self.client.patch(
            f"/api/admin/users/{user_id}",
            json={"is_active": False},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 400, response.get_json())

    def test_public_registration_is_forbidden(self):
        token = self.csrf()
        response = self.client.post("/api/auth/register", json={"username": "new_user", "password": "long-pass-123"}, headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json(), {"error": "账号仅由管理员创建"})
        with self.app.app_context():
            self.assertIsNone(User.query.filter_by(username="new_user").first())

    def test_shared_target_is_deduplicated(self):
        with self.app.app_context():
            second = User(
                username="second", password_hash="hash", role="user",
                account_kind="internal", plan="permanent",
            )
            db.session.add(second)
            db.session.commit()
            target, job, created = add_monitor(second, "76561198441561382")
            self.assertFalse(created)
            self.assertIsNotNone(job)
            self.assertEqual(SteamTarget.query.filter_by(steamid=target.steamid).count(), 1)
            self.assertEqual(Subscription.query.filter_by(target_id=target.id).count(), 2)

    def test_monitor_api_is_paginated_at_twenty(self):
        self.login()
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            for index in range(18):
                add_monitor(user, f"7656119{1000000000 + index:010d}")
        response = self.client.get("/api/monitors?page=1")
        data = response.get_json()
        self.assertEqual(data["per_page"], 20)
        self.assertEqual(len(data["items"]), 20)
        self.assertEqual(data["pages"], 2)
        overflow = self.client.get("/api/monitors?page=999").get_json()
        self.assertEqual(overflow["page"], 2)
        self.assertEqual(len(overflow["items"]), 1)

    def test_admin_pagination_is_clamped_to_last_page(self):
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            for index in range(18):
                add_monitor(user, f"7656119{4000000000 + index:010d}")
            for index in range(19):
                db.session.add(User(
                    username=f"page_user_{index}", password_hash="hash", role="user",
                    account_kind="internal", plan="permanent",
                ))
            db.session.commit()
        self.login("cs2inventory_admin")
        targets = self.client.get("/api/admin/targets?page=999").get_json()
        users = self.client.get("/api/admin/users?page=999").get_json()
        self.assertEqual(targets["page"], 2)
        self.assertEqual(len(targets["items"]), 1)
        self.assertEqual(users["page"], 2)
        self.assertEqual(len(users["items"]), 1)

    def test_monitor_summary_uses_latest_scan_across_all_pages(self):
        self.login()
        expected = datetime(2026, 8, 15, 1, 30, tzinfo=timezone.utc)
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            for index in range(18):
                target, _job, _created = add_monitor(user, f"7656119{3000000000 + index:010d}")
            db.session.add(Snapshot(target=target, scanned_at=expected, coverage="complete",
                                    scheduled_slot="2026-08-15-R2", total_items=0, item_types=0,
                                    payload_gzip=b""))
            target.last_success_at = expected + timedelta(hours=1)
            target.last_scan_at = expected + timedelta(hours=1)
            db.session.commit()
        data = self.client.get("/api/monitors?page=1").get_json()
        self.assertEqual(data["latest_scan_at"], "2026-08-15T09:30:00+08:00")

    def test_platform_reference_count_can_be_exceeded(self):
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            for index in range(78):
                add_monitor(user, f"7656119{2000000000 + index:010d}")
            self.assertEqual(SteamTarget.query.count(), 81)
            trigger = db.session.execute(text(
                "SELECT name FROM sqlite_master WHERE type='trigger' AND name='trg_steam_target_capacity'"
            )).first()
            self.assertIsNone(trigger)

        token = self.login("cs2inventory_admin")
        status = self.client.get("/api/admin/status", headers={"X-CSRF-Token": token}).get_json()
        self.assertEqual(status["targets"], 81)
        self.assertEqual(status["target_limit"], 100)
        self.assertFalse(status["target_limit_enforced"])

    def test_daily_budget_is_observability_only(self):
        with self.app.app_context():
            db.session.add(QuotaUsage(endpoint="inventory", credits=120001, source="test"))
            db.session.commit()
            status = quota_status()
            self.assertEqual(status["daily_used"], 120001)
            self.assertEqual(status["daily_budget"], 5000)
            self.assertFalse(status["daily_budget_enforced"])
            self.assertFalse(status["billing_budget_enforced"])
            self.assertEqual(status["billing_remaining"], 29999)
            self.assertEqual(status["warning_level"], "warning")
            self.assertTrue(quota_allows_scan())
            db.session.add(QuotaUsage(endpoint="inventory", credits=15000, source="test"))
            db.session.commit()
            status = quota_status()
            self.assertEqual(status["billing_remaining"], 14999)
            self.assertEqual(status["warning_level"], "critical")
            self.assertTrue(quota_allows_scan())

    def test_inventory_credit_estimate_counts_only_provider_attempts(self):
        with self.app.app_context():
            result = {
                "sources": {
                    "steam_public_contextid2": {"requests": 1},
                    "steamwebapi:parse=0:mode=0": {"requests": 1, "provider_requests": 2},
                    "steamwebapi:parse=0:mode=2": {"requests": 3, "provider_requests": 4},
                }
            }
            self.assertEqual(estimate_inventory_credits(result), 18)

    def test_maintenance_blocks_user_but_admin_can_add(self):
        user_token = self.login()
        with self.app.app_context():
            from cs2_inventory.services import state_set
            state_set("maintenance", "1")
            db.session.commit()
        response = self.client.post("/api/monitors", json={"steamid": "76561199000000001"}, headers={"X-CSRF-Token": user_token})
        self.assertEqual(response.status_code, 423)
        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": user_token})
        admin_token = self.login("cs2inventory_admin")
        response = self.client.post("/api/monitors", json={"steamid": "76561199000000001"}, headers={"X-CSRF-Token": admin_token})
        self.assertEqual(response.status_code, 201)

    def test_unified_inventory_includes_all_groups_and_deduplicates_assetid(self):
        result = {
            "steamid": "76561198441561382",
            "protected_live": [{"name": "Item A", "count": 2, "assetids": ["1", "5"], "sources": ["a"]}],
            "protected_observed": [{"name": "Item D", "count": 1, "assetids": ["6"], "sources": ["cache"]}],
            "public_missing_live": [{"name": "Item A", "count": 1, "assetids": ["1"], "sources": ["b"]}, {"name": "Item B", "count": 1, "assetids": ["2"]}],
            "public": [{"name": "Item C", "count": 2, "assetids": ["3", "4"]}],
            "coverage": {"status": "complete"},
            "elapsed_ms": 10,
        }
        unified = unify_inventory(result)
        self.assertEqual(unified["total_items"], 6)
        self.assertEqual(unified["item_types"], 4)
        self.assertEqual({row["name"]: row["count"] for row in unified["items"]}, {"Item A": 2, "Item B": 1, "Item C": 2, "Item D": 1})
        protection = {row["asset_key"]: row["is_trade_protected"] for row in unified["_assets"]}
        self.assertTrue(protection["5"])
        self.assertFalse(protection["1"])
        self.assertFalse(protection["6"])
        self.assertNotIn("protected", json.dumps({key: value for key, value in unified.items() if not key.startswith("_")}))

    def test_snapshot_diff_and_thirty_day_prune(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            first = store_snapshot(target, {"total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [], "_assets": [{"asset_key": "1", "name": "A", "amount": 1, "sources": []}]})
            db.session.commit()
            second = store_snapshot(target, {"total_items": 2, "item_types": 2, "coverage": "ok", "elapsed_ms": 1, "errors": [], "_assets": [{"asset_key": "1", "name": "A", "amount": 1, "sources": []}, {"asset_key": "2", "name": "B", "amount": 1, "sources": []}]})
            db.session.commit()
            self.assertEqual(snapshot_diff(second, first)["added"], [{"name": "B", "count": 1}])
            first.scanned_at = utcnow() - timedelta(days=9)
            db.session.commit()
            self.assertEqual(prune_expired()['snapshots'], 0)
            first.scanned_at = utcnow() - timedelta(days=31)
            db.session.commit()
            result = prune_expired()
            self.assertEqual(result["snapshots"], 1)
            self.assertIsNone(db.session.get(Snapshot, first.id))

    def test_prune_keeps_recent_48h_and_one_per_beiing_day(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            # 固定北京正午，避免相对小时夹具随执行时刻跨自然日。
            now = datetime(2026, 10, 14, 4, tzinfo=timezone.utc)
            rows = []
            # 北京自然日 D-4：三张（保留最后一张）
            for hour in (93, 92, 91):
                snap = store_snapshot(target, {"total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [], "_assets": [{"asset_key": f"d4-{hour}", "name": "A", "amount": 1, "sources": []}]})
                snap.scanned_at = now - timedelta(hours=hour)
                rows.append(snap)
            # D-3：两张（保留最后一张）
            for hour in (72, 70):
                snap = store_snapshot(target, {"total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [], "_assets": [{"asset_key": f"d3-{hour}", "name": "A", "amount": 1, "sources": []}]})
                snap.scanned_at = now - timedelta(hours=hour)
                rows.append(snap)
            # 48 小时内：两张（全部保留）
            for hour in (47, 30):
                snap = store_snapshot(target, {"total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [], "_assets": [{"asset_key": f"recent-{hour}", "name": "A", "amount": 1, "sources": []}]})
                snap.scanned_at = now - timedelta(hours=hour)
                rows.append(snap)
            db.session.commit()
            expected_ids = {rows[index].id for index in (2, 4, 5, 6)}
            with mock.patch("cs2_inventory.services.utcnow", return_value=now):
                result = prune_expired()
            # D-4 删 2 张 + D-3 删 1 张 = 3 张
            self.assertEqual(result["snapshots"], 3)
            survivors = {row.id for row in Snapshot.query.filter_by(target_id=target.id).all()}
            self.assertEqual(survivors, expected_ids)

    def test_worker_batch_group_claims_light_jobs_and_stores_snapshots(self):
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            targets = [row.target for row in user.subscriptions][:3]
            batch = ScanBatch(kind="daily", slot_key=f"{utcnow().date().isoformat()}-R1", status="running", total_jobs=3)
            db.session.add(batch)
            db.session.flush()
            job_ids = []
            for target in targets:
                job = ScanJob(target_id=target.id, steamid=target.steamid, batch_id=batch.id, kind="daily_light")
                db.session.add(job)
                target.scan_status = "queued"
                db.session.flush()
                job_ids.append(job.id)
            db.session.commit()

            fake_result = {
                "steamid": "any",
                "public": [{"name": "Light Item", "count": 1, "assetids": ["0"], "sources": ["steamwebapi:parse=1:mode=1"]}],
                "protected_live": [
                    {"name": "Protected Item", "count": 1, "assetids": ["7"], "sources": ["steamwebapi:parse=1:mode=1"]},
                ],
                "coverage": {"status": "partial"}, "elapsed_ms": 5, "errors": [],
                "sources": {"steamwebapi:parse=1:mode=1": {"provider_requests": 1}},
            }
            from cs2_inventory.worker import claim_batch_group, process_batch_group
            with mock.patch("cs2_inventory.worker.run_api_inventory_query", return_value=fake_result) as light:
                claimed = claim_batch_group()
                self.assertEqual(claimed, job_ids)
                process_batch_group(claimed)
                self.assertEqual(light.call_count, 3)
                for call in light.call_args_list:
                    self.assertIn("on_progress", call.kwargs)
            db.session.expire_all()
            for job_id in job_ids:
                job = db.session.get(ScanJob, job_id)
                self.assertEqual(job.status, "completed")
                snapshot = Snapshot.query.filter_by(target_id=job.target_id).first()
                self.assertIsNotNone(snapshot)
            protected_rows = SnapshotItem.query.filter_by(is_trade_protected=True).all()
            self.assertEqual(len(protected_rows), 3)
            self.assertEqual(QuotaUsage.query.filter_by(source="daily_light").count(), 3)
            for usage in QuotaUsage.query.filter_by(source="daily_light").all():
                self.assertEqual(usage.credits, 3)
            self.assertEqual(db.session.get(ScanBatch, batch.id).status, "completed")

    def test_worker_batch_group_failure_fails_jobs_without_snapshots(self):
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            targets = [row.target for row in user.subscriptions][:2]
            batch = ScanBatch(kind="daily", slot_key=f"{utcnow().date().isoformat()}-R3", status="running", total_jobs=2)
            db.session.add(batch)
            db.session.flush()
            job_ids = []
            for target in targets:
                job = ScanJob(target_id=target.id, steamid=target.steamid, batch_id=batch.id, kind="daily_light")
                db.session.add(job)
                db.session.flush()
                job_ids.append(job.id)
            db.session.commit()
            from cs2_inventory.worker import claim_batch_group, process_batch_group
            with mock.patch("cs2_inventory.worker.run_api_inventory_query", side_effect=RuntimeError("network down")):
                claimed = claim_batch_group()
                self.assertEqual(claimed, job_ids)
                process_batch_group(claimed)
            db.session.expire_all()
            for job_id in job_ids:
                job = db.session.get(ScanJob, job_id)
                self.assertEqual(job.status, "failed")
                self.assertIn("network down", job.error)
                self.assertIsNone(Snapshot.query.filter_by(target_id=job.target_id).first())
            self.assertEqual(db.session.get(ScanBatch, batch.id).status, "completed_with_errors")

    def test_batch_group_first_failure_does_not_block_remaining_jobs(self):
        """单个目标扫描失败只影响该任务，其余任务照常完成并写入快照。"""
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            targets = [row.target for row in user.subscriptions][:2]
            batch = ScanBatch(kind="daily", slot_key=f"{utcnow().date().isoformat()}-R4", status="running", total_jobs=2)
            db.session.add(batch)
            db.session.flush()
            job_ids = []
            for target in targets:
                job = ScanJob(target_id=target.id, steamid=target.steamid, batch_id=batch.id, kind="daily_light")
                db.session.add(job)
                db.session.flush()
                job_ids.append(job.id)
            db.session.commit()
            fake_result = {
                "steamid": "any",
                "public": [{"name": "Solo Item", "count": 1, "assetids": ["9"], "sources": ["steamwebapi:parse=1:mode=1"]}],
                "coverage": {"status": "partial"}, "elapsed_ms": 5, "errors": [],
                "sources": {"steamwebapi:parse=1:mode=1": {"provider_requests": 1}},
            }
            from cs2_inventory.worker import claim_batch_group, process_batch_group

            def flaky(steamid, *args, **kwargs):
                if steamid == targets[0].steamid:
                    raise RuntimeError("single inventory timeout")
                return fake_result

            with mock.patch("cs2_inventory.worker.run_api_inventory_query", side_effect=flaky):
                claimed = claim_batch_group()
                self.assertEqual(claimed, job_ids)
                process_batch_group(claimed)
            db.session.expire_all()
            first_job, second_job = (db.session.get(ScanJob, job_id) for job_id in job_ids)
            self.assertEqual(first_job.status, "failed")
            self.assertIn("single inventory timeout", first_job.error)
            self.assertEqual(second_job.status, "completed")
            self.assertIsNotNone(Snapshot.query.filter_by(target_id=second_job.target_id).first())
            self.assertIsNone(Snapshot.query.filter_by(target_id=first_job.target_id).first())
            self.assertEqual(db.session.get(ScanBatch, batch.id).status, "completed_with_errors")

    def test_same_asset_language_change_is_canonicalized_and_not_reported(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            first = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [],
                "_assets": [{
                    "asset_key": "stable-asset", "name": "AK-47 | 抽象派（崭新出厂）",
                    "raw_name": "AK-47 | Abstract (Factory New)", "name_localized": True,
                    "classid": "100", "instanceid": "0", "amount": 1, "sources": [],
                }],
            })
            db.session.commit()
            second = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [],
                "_assets": [{
                    "asset_key": "stable-asset", "name": "AK-47 | Abstract (Factory New)",
                    "raw_name": "AK-47 | Abstract (Factory New)", "name_localized": False,
                    "classid": "100", "instanceid": "0", "amount": 1, "sources": [],
                }],
            })
            db.session.commit()
            self.assertEqual(second.items[0].name, "AK-47 | 抽象派（崭新出厂）")
            self.assertTrue(second.items[0].name_localized)
            self.assertEqual(snapshot_diff(second, first)["added"], [])
            self.assertEqual(snapshot_diff(second, first)["removed"], [])
            self.assertEqual(snapshot_diff(second, first)["changed"], [])

    def test_repair_retained_snapshots_dry_run_and_apply_preserve_inventory_identity(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            localized = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [],
                "_assets": [{
                    "asset_key": "repair-asset", "name": "格洛克 18 型 | 渐变之色（崭新出厂）",
                    "raw_name": "Glock-18 | Fade (Factory New)", "name_localized": True,
                    "classid": "200", "instanceid": "0", "amount": 1, "sources": [],
                }],
            })
            db.session.commit()
            broken = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [],
                "_assets": [{
                    "asset_key": "repair-asset-2", "name": "Glock-18 | Fade (Factory New)",
                    "raw_name": "Glock-18 | Fade (Factory New)", "name_localized": False,
                    "classid": "200", "instanceid": "0", "amount": 1, "sources": [],
                }],
            })
            db.session.commit()
            broken.items[0].name = "Glock-18 | Fade (Factory New)"
            broken.items[0].name_localized = False
            ItemNameLocalization.query.delete()
            db.session.commit()
            broken_id = broken.id
            asset_key = broken.items[0].asset_key
            first_seen = broken.items[0].first_seen_at
            dry = repair_retained_snapshots(dry_run=True, cache_path=self.app.config["OBSERVATION_CACHE"])
            self.assertGreaterEqual(dry["changed_items"], 1)
            self.assertEqual(db.session.get(Snapshot, broken_id).items[0].name, "Glock-18 | Fade (Factory New)")
            applied = repair_retained_snapshots(dry_run=False, cache_path=self.app.config["OBSERVATION_CACHE"])
            fixed = db.session.get(Snapshot, broken_id).items[0]
            self.assertGreaterEqual(applied["changed_items"], 1)
            self.assertEqual(fixed.name, localized.items[0].name)
            self.assertEqual(fixed.asset_key, asset_key)
            self.assertEqual(fixed.first_seen_at, first_seen)

    def test_unresolved_snapshot_queues_lightweight_retry_at_fifteen_minutes(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            before = utcnow()
            snapshot = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1, "errors": [],
                "_assets": [{
                    "asset_key": "unresolved", "name": "Brand New Item", "raw_name": "Brand New Item",
                    "name_localized": False, "classid": "300", "instanceid": "0", "amount": 1, "sources": [],
                }],
            })
            db.session.commit()
            job = LocalizationJob.query.filter_by(snapshot_id=snapshot.id).one()
            due = job.next_attempt_at.replace(tzinfo=timezone.utc) if job.next_attempt_at.tzinfo is None else job.next_attempt_at
            self.assertGreaterEqual(due, before + timedelta(minutes=14, seconds=55))
            self.assertEqual(job.unresolved_count, 1)
            self.assertEqual(ItemNameLocalization.query.filter_by(source_name="Brand New Item").count(), 0)

    def test_user_changed_password_is_visible_to_admin_but_not_stored_plaintext(self):
        token = self.login()
        response = self.client.post(
            "/api/auth/password",
            json={"old_password": "platform-test-password", "new_password": "visible-new-password"},
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.get_json())
        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": token})
        self.login("cs2inventory_admin")
        response = self.client.get("/api/admin/users")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        row = next(item for item in response.get_json()["items"] if item["username"] == "cs2inventory_user")
        self.assertEqual(row["password"], "visible-new-password")
        self.assertTrue(row["password_available"])
        self.assertIsNotNone(row["password_changed_at"])
        with self.app.app_context():
            user = User.query.filter_by(username="cs2inventory_user").one()
            self.assertNotEqual(user.password_ciphertext, "visible-new-password")
            self.assertNotIn("visible-new-password", user.password_hash)

    def test_compare_endpoint_supports_latest_to_one_three_and_seven_day_baselines(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            morning = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_quality": {"source_policy":"api_only_v1", "comparable": True}, "_assets": [{"asset_key": "old", "name": "Old", "amount": 1, "sources": []}],
            })
            morning.scheduled_slot = "2026-08-30-R2"
            morning.scanned_at = datetime(2026, 8, 29, 23, 31)
            evening = store_snapshot(target, {
                "total_items": 1, "item_types": 1, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_quality": {"source_policy":"api_only_v1", "comparable": True}, "_assets": [{"asset_key": "old", "name": "Old", "amount": 1, "sources": []}],
            })
            evening.scheduled_slot = "2026-08-30-R3"
            evening.scanned_at = datetime(2026, 8, 30, 12, 1)
            db.session.commit()
            current = store_snapshot(target, {
                "total_items": 2, "item_types": 2, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_quality": {"source_policy":"api_only_v1", "comparable": True}, "_assets": [
                    {"asset_key": "old", "name": "Old", "amount": 1, "sources": []},
                    {"asset_key": "new", "name": "New", "amount": 1, "sources": []},
                ],
            })
            current.scheduled_slot = "2026-09-06-R2"
            current.scanned_at = datetime(2026, 9, 5, 23, 31)
            db.session.commit()
            target_id, evening_id, current_id = target.id, evening.id, current.id
        self.login()
        response = self.client.get(f"/api/monitors/{target_id}/compare?days=7")
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["current"]["id"], current_id)
        self.assertEqual(response.get_json()["baseline"]["id"], evening_id)
        self.assertEqual(response.get_json()["requested_baseline_date"], "2026-08-30")
        self.assertEqual(response.get_json()["baseline_selection"], "beijing_calendar_day_latest")
        self.assertEqual(response.get_json()["diff"]["added"], [{"name": "New", "count": 1}])
        missing = self.client.get(f"/api/monitors/{target_id}/compare?days=1").get_json()
        self.assertEqual(missing["requested_baseline_date"], "2026-09-05")
        self.assertIsNone(missing["baseline"])
        self.assertIsNone(missing["diff"])
        custom = self.client.get(f"/api/monitors/{target_id}/compare?days=2")
        self.assertEqual(custom.status_code, 200)
        self.assertEqual(custom.json["requested_baseline_date"], "2026-09-04")
        self.assertIsNone(custom.json["baseline"])
        for bad in (0, -1, 31, "abc"):
            self.assertEqual(self.client.get(f"/api/monitors/{target_id}/compare?days={bad}").status_code, 400)

    def test_item_groups_are_sorted_by_newest_constituent_without_exposing_time(self):
        with self.app.app_context():
            target = SteamTarget.query.first()
            first = store_snapshot(target, {
                "total_items": 5, "item_types": 2, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_assets": [
                    {"asset_key": f"abstract-{index}", "name": "抽象派", "amount": 1, "sources": []}
                    for index in range(4)
                ] + [
                    {"asset_key": "beta", "name": "先前物品", "amount": 1, "sources": []},
                ],
            })
            old_time = utcnow() - timedelta(days=3)
            for item in first.items:
                item.first_seen_at = old_time
            db.session.commit()
            latest = store_snapshot(target, {
                "total_items": 7, "item_types": 3, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_assets": [
                    *[
                        {"asset_key": f"abstract-{index}", "name": "抽象派", "amount": 1, "sources": []}
                        for index in range(4)
                    ],
                    {"asset_key": "abstract-protected", "name": "抽象派", "amount": 1, "sources": [], "is_trade_protected": True},
                    {"asset_key": "normal-new", "name": "普通新物品", "amount": 1, "sources": []},
                    {"asset_key": "beta", "name": "先前物品", "amount": 1, "sources": []},
                ],
            })
            db.session.commit()
            public = snapshot_public(latest)
            self.assertEqual(public["items"][0], {"name": "抽象派", "count": 1, "is_trade_protected": True})
            self.assertEqual(public["items"][1], {"name": "普通新物品", "count": 1, "is_trade_protected": False})
            self.assertIn({"name": "抽象派", "count": 4, "is_trade_protected": False}, public["items"])
            self.assertEqual(sum(row["count"] for row in public["items"] if row["name"] == "抽象派"), 5)
            self.assertEqual(public["item_types"], 3)
            self.assertNotIn("first_seen", json.dumps(public, ensure_ascii=False))
            self.assertEqual(SnapshotItem.query.filter_by(snapshot_id=latest.id).count(), 7)

            released = store_snapshot(target, {
                "total_items": 7, "item_types": 3, "coverage": "ok", "elapsed_ms": 1,
                "errors": [], "_assets": [
                    *[
                        {"asset_key": f"abstract-{index}", "name": "抽象派", "amount": 1, "sources": []}
                        for index in range(4)
                    ],
                    {"asset_key": "abstract-protected", "name": "抽象派", "amount": 1, "sources": []},
                    {"asset_key": "normal-new", "name": "普通新物品", "amount": 1, "sources": []},
                    {"asset_key": "beta", "name": "先前物品", "amount": 1, "sources": []},
                ],
            })
            db.session.commit()
            released_public = snapshot_public(released)
            abstract_rows = [row for row in released_public["items"] if row["name"] == "抽象派"]
            self.assertEqual(abstract_rows, [{"name": "抽象派", "count": 5, "is_trade_protected": False}])

    def test_daily_batch_sets_maintenance_and_queues_all_targets(self):
        with self.app.app_context():
            # 早间单独建日报基线；午间和晚间分别入队。
            morning_time = datetime(2026, 9, 5, 23, tzinfo=timezone.utc)
            morning = enqueue_daily(now=morning_time)
            duplicate = enqueue_daily(now=morning_time + timedelta(minutes=5))
            midday = enqueue_daily(now=morning_time + timedelta(hours=7))
            evening = enqueue_daily(now=morning_time + timedelta(hours=14))
            self.assertEqual(morning["jobs"], 3)
            self.assertEqual(duplicate["batch_id"], morning["batch_id"])
            self.assertTrue(duplicate["existing"])
            self.assertEqual(ScanBatch.query.count(), 3)
            self.assertEqual(ScanJob.query.filter(ScanJob.batch_id.is_not(None)).count(), 9)

            from cs2_inventory.services import maintenance_active
            for batch, kind in ((morning, "daily"), (midday, "daily_light"), (evening, "daily_light")):
                self.assertTrue(maintenance_active())
                jobs = ScanJob.query.filter_by(batch_id=batch["batch_id"]).all()
                self.assertEqual([job.kind for job in jobs], [kind] * 3)
                for job in jobs:
                    job.status = "completed"
                db.session.commit()
                finish_batch(batch["batch_id"])
            self.assertFalse(maintenance_active())

    def test_scheduled_slot_key_maps_three_rounds_without_cross_day_catchup(self):
        midnight = datetime(2026, 9, 6, 16, tzinfo=timezone.utc)  # 北京 9 月 7 日 00:00
        for hour, minute, slot in [
            (0, 0, None), (6, 59, None),
            (7, 0, "R2"), (13, 59, "R2"),
            (14, 0, "R3"), (20, 59, "R3"),
            (21, 0, "R5"), (23, 59, "R5"), (24, 0, None),
        ]:
            with self.subTest(hour=hour, minute=minute):
                moment = midnight + timedelta(hours=hour, minutes=minute)
                self.assertEqual(scheduled_slot_key(moment), f"2026-09-07-{slot}" if slot else None)

    def test_deep_round_slot_enqueues_daily_kind_jobs(self):
        with self.app.app_context():
            deep_time = datetime(2026, 9, 7, 0, 30, tzinfo=timezone.utc)  # 北京 08:30 → R2
            result = enqueue_daily(now=deep_time)
            self.assertTrue(result["slot_key"].endswith("-R2"))
            batch = db.session.get(ScanBatch, result["batch_id"])
            kinds = {job.kind for job in ScanJob.query.filter_by(batch_id=batch.id)}
            self.assertEqual(kinds, {"daily"})

    def test_worker_stores_only_explicit_live_protection_for_public_display(self):
        fake = {
            "steamid": "76561198441561382",
            "protected_live": [{"name": "Hidden item", "count": 1, "assetids": ["p1"], "sources": ["internal"]}],
            "public": [{"name": "Visible item", "count": 1, "assetids": ["v1"], "sources": ["public"]}],
            "coverage": {"status": "complete"}, "elapsed_ms": 12, "errors": [],
            "sources": {"inventory": {"requests": 7}},
        }
        with self.app.app_context():
            job = ScanJob.query.order_by(ScanJob.id).first()
            with mock.patch("cs2_inventory.worker.run_api_inventory_query", return_value=fake) as query, mock.patch("cs2_inventory.worker.fetch_persona_name", return_value="Steam User"):
                process_job(job.id)
            self.assertEqual(query.call_args.kwargs["language"], "schinese")
            db.session.expire_all()
            job = db.session.get(ScanJob, job.id)
            self.assertEqual(job.status, "completed")
            snapshot = Snapshot.query.filter_by(target_id=job.target_id).one()
            public = snapshot_public(snapshot)
            self.assertEqual(public["total_items"], 2)
            self.assertTrue(public["scanned_at"].endswith("+08:00"))
            self.assertEqual({row["name"] for row in public["items"]}, {"Hidden item", "Visible item"})
            self.assertEqual(public["items"][0], {"name": "Hidden item", "count": 1, "is_trade_protected": True})
            self.assertFalse(next(row for row in public["items"] if row["name"] == "Visible item")["is_trade_protected"])

    def test_worker_recovers_interrupted_jobs(self):
        with self.app.app_context():
            job = ScanJob.query.order_by(ScanJob.id).first()
            job.status = "running"
            db.session.commit()
            self.assertEqual(recover_interrupted_jobs(), 1)
            self.assertEqual(db.session.get(ScanJob, job.id).status, "queued")

    def test_user_interface_has_only_unified_inventory(self):
        html = (Path(__file__).parents[1] / "src" / "cs2_inventory" / "templates" / "index.html").read_text(encoding="utf-8")
        html += (Path(__file__).parents[1] / "src/cs2_inventory/static/inventory.js").read_text(encoding="utf-8")
        self.assertNotIn("公开可见", html)
        self.assertNotIn("库存总量", html)
        self.assertIn("itemSearch", html)
        self.assertIn("protected-item", html)
        self.assertIn("只看交易保护", html)
        self.assertIn('id="comparisonPicker"', html)
        self.assertIn("InventoryComparison.mount", html)
        self.assertIn("compare?", html)
        self.assertIn("库存数量没有变化", html)
        overview = (Path(__file__).parents[1] / "src/cs2_inventory/static/admin-overview.js").read_text(encoding="utf-8")
        self.assertIn("q.billing_remaining", overview)
        self.assertIn("q.warning_level", overview)
        self.assertNotIn("latest_detected_at", html)
        self.assertIn("timeZone:'Asia/Shanghai'", html)
        self.assertIn('id="adminOverviewPage"', html)
        self.assertIn('id="adminUsersPage"', html)
        self.assertIn('id="adminTargetsPage"', html)
        self.assertIn("?source=monitors&page=${state.page}", html)
        self.assertIn("next.set('target_page',String(state.adminTargetPage))", html)
        self.assertIn("method:'DELETE'", html)
        self.assertNotIn("user-toggle", html)

    def test_landing_and_workspace_share_text_brand_without_demo_inventory(self):
        landing = self.client.get("/")
        self.assertEqual(landing.status_code, 200)
        page = BeautifulSoup(landing.get_data(as_text=True), "html.parser")
        self.assertIsNone(page.select_one(".pixel-emblem, .pixel-svg, .inventory-preview, #previewTitle, .preview-items"))
        self.assertNotIn("数据示例", page.get_text())
        self.assertNotIn("查看快照", page.get_text())

        app = self.client.get("/app")
        self.assertEqual(app.status_code, 200)
        workspace = BeautifulSoup(app.get_data(as_text=True), "html.parser")
        brand = workspace.select_one("#workspaceNavigation .workspace-brand")
        self.assertIsNotNone(brand)
        self.assertIsNone(brand.select_one(".pixel-emblem, .app-brand-mark"))
        self.assertEqual(brand.get_text(strip=True), "0CD")
        self.assertEqual(page.select_one("main h1").get_text(strip=True), brand.get_text(strip=True))

    def test_admin_can_open_any_target_snapshot_from_global_list(self):
        with self.app.app_context():
            admin = User.query.filter_by(username="cs2inventory_admin").one()
            target = SteamTarget.query.filter_by(steamid="76561198441561382").one()
            self.assertIsNone(Subscription.query.filter_by(user_id=admin.id, target_id=target.id).first())
            snapshot = store_snapshot(target, {
                "total_items": 1,
                "item_types": 1,
                "coverage": "ok",
                "elapsed_ms": 1,
                "errors": [],
                "_quality": {"source_policy":"api_only_v1", "comparable": True},
                "_assets": [{"asset_key": "admin-view", "name": "测试物品", "amount": 1, "sources": []}],
            })
            db.session.commit()
            target_id, snapshot_id = target.id, snapshot.id

        self.login("cs2inventory_admin")
        detail = self.client.get(f"/api/monitors/{target_id}")
        self.assertEqual(detail.status_code, 200, detail.get_json())
        self.assertEqual(
            detail.get_json()["snapshot"]["items"],
            [{"name": "测试物品", "count": 1, "is_trade_protected": False}],
        )
        history = self.client.get(f"/api/monitors/{target_id}/snapshots/{snapshot_id}")
        self.assertEqual(history.status_code, 200, history.get_json())

        html = (Path(__file__).parents[1] / "src" / "cs2_inventory" / "templates" / "index.html").read_text(encoding="utf-8")
        html += (Path(__file__).parents[1] / "src/cs2_inventory/static/inventory.js").read_text(encoding="utf-8")
        self.assertIn('class="outline-primary target-open"', html)
        self.assertIn("source=admin", html)
        self.assertEqual(self.client.get(f"/monitors/{target_id}").status_code, 200)

    def test_health_and_ready(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/ready").status_code, 200)


if __name__ == "__main__":
    unittest.main()
