"""逐轮归档、四种分析、隐私边界和历史回填回归。"""
import sqlite3
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from cs2_inventory.analysis import (
    archive_private_snapshot,
    archive_snapshot,
    backfill_analysis,
    import_history,
)
from cs2_inventory.analysis.models import AnalysisCursor, AnalysisDay
from cs2_inventory.database import db
from cs2_inventory.models import (
    ScanBatch,
    ScanJob,
    Snapshot,
    SteamTarget,
    Subscription,
    User,
)
from cs2_inventory.services import store_snapshot
from cs2_inventory.warehouse import WarehouseMark
from tests import test_dashboard as fixtures
from tests.session_fixture import sign_in_fixture


class AnalysisTests(unittest.TestCase):
    tearDown = fixtures.DashboardTests.tearDown
    add_target = fixtures.DashboardTests.add_target
    asset = fixtures.DashboardTests.asset
    snapshot = fixtures.DashboardTests.snapshot

    def setUp(self):
        fixtures.DashboardTests.setUp(self)
        self.market = self.asset("a")["market_name"]

    def save(self, items, hours=0, target=None, **kwargs):
        row = self.snapshot(items, self.today + timedelta(hours=hours), target=target, **kwargs)
        archive_snapshot(row)
        db.session.commit()
        return row

    def get(self, view, status=200, **params):
        path = "/api/analysis/" + view
        response = self.client.get(path, query_string={"date": self.day, **params})
        self.assertEqual(response.status_code, status, response.get_data(as_text=True)[:350])
        self.assertIn("no-store", response.headers["Cache-Control"])
        return response.json

    def locked(self, key, amount=1, **kw):
        return self.asset(key, is_trade_protected=True, amount=amount, **kw)

    def save_round(self, amount, hours, job=None):
        payload = {
            "_quality": {"comparable": True, "final": True, "scan_round": str(job.id) if job else ""},
            "_assets": [self.locked("a", amount)], "total_items": amount, "item_types": 1,
            "coverage": "complete", "elapsed_ms": 1,
        }
        with patch("cs2_inventory.services.utcnow", return_value=self.today + timedelta(hours=hours)):
            row = store_snapshot(self.target, payload)
        db.session.commit()
        return row

    def clear_analysis(self):
        db.session.query(AnalysisDay).delete()
        db.session.query(AnalysisCursor).delete()
        db.session.commit()

    def test_first_scan_and_unscheduled_scans_only_affect_admin_baselines(self):
        initial = ScanJob(target_id=self.target.id, steamid=self.target.steamid, kind="initial")
        db.session.add_all([initial, Subscription(user_id=self.admin.id, target_id=self.target.id)])
        db.session.commit()
        self.save_round(3, -1, initial)
        self.assertIsNone(self.get("warehouses")["rows"][0]["holding"])
        self.assertEqual(self.get("matrix")["observed"][0], 0)
        self.save([self.locked("a")])
        self.assertIsNone(self.get("matrix", direction="remove")["today_total"])
        self.save_round(8, 1)
        self.save([self.locked("a", 2)], 6)
        self.save_round(7, 7)

        for mode in ("live", "backfill"):
            with self.subTest(mode=mode):
                if mode == "backfill":
                    self.clear_analysis()
                    self.assertEqual(backfill_analysis()["archived"], 5)
                    self.assertEqual(backfill_analysis()["archived"], 0)
                sign_in_fixture(self.client, self.user)
                self.assertEqual(self.get("holdings")["rows"][0]["holding"], 2)
                self.assertEqual(self.get("matrix")["today_total"], 1)
                self.assertEqual(self.get("matrix", direction="remove")["today_total"], 0)
                sign_in_fixture(self.client, self.admin)
                for scope in ({"scope": "all"}, {"scope": "mine"}, {"user_id": self.user.id}):
                    self.assertEqual(self.get("holdings", **scope)["rows"][0]["holding"], 7)
                    self.assertEqual(self.get("matrix", **scope)["today_total"], 12)
                    self.assertEqual(self.get("matrix", direction="remove", **scope)["today_total"], 8)

    def test_legacy_backup_only_publishes_rounds_with_matching_job_and_batch(self):
        batch = ScanBatch(kind="daily", slot_key=f"{self.day}-R2")
        db.session.add(batch)
        db.session.flush()
        other = self.add_target("76561198000000002", subscribe=False)
        for hour, (kind, target, steamid) in enumerate([
            ("initial", self.target, self.target.steamid),
            ("daily", self.target, self.target.steamid),
            ("daily", self.target, other.steamid),
            ("daily", other, self.target.steamid),
            ("manual", self.target, self.target.steamid),
        ]):
            job = ScanJob(kind=kind, target_id=target.id, steamid=steamid, batch_id=batch.id)
            db.session.add(job)
            db.session.commit()
            self.save_round(hour + 1, hour, job)
        backup = Path(self.temp.name) / "legacy.db"
        with closing(sqlite3.connect(backup)) as dst:
            db.session.connection().connection.driver_connection.backup(dst)
            dst.execute("ALTER TABLE snapshots RENAME COLUMN scheduled_slot TO ignored")
        self.clear_analysis()
        self.assertEqual(import_history(backup)["archived"], 5)
        self.assertEqual(import_history(backup)["duplicates"], 5)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 2)
        self.assertIsNone(self.get("matrix")["today_total"])
        sign_in_fixture(self.client, self.admin)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 5)
        self.assertEqual(self.get("matrix")["today_total"], 4)

        # 本库后续固定轮须分别接在备份的普通和管理员基线上。
        afternoon = ScanBatch(kind="daily", slot_key=f"{self.day}-R3")
        db.session.add(afternoon)
        db.session.flush()
        next_job = ScanJob(kind="daily_light", target_id=self.target.id, steamid=self.target.steamid,
                           batch_id=afternoon.id)
        db.session.add(next_job)
        db.session.commit()
        self.save_round(6, 5, next_job)
        self.assertEqual(self.get("matrix")["today_total"], 5)
        sign_in_fixture(self.client, self.user)
        self.assertEqual(self.get("matrix")["today_total"], 4)
        sign_in_fixture(self.client, self.admin)

        # 更早备份可能没有任务关联字段。保留所有可校验资产，仅允许管理员查看。
        with closing(sqlite3.connect(backup)) as dst:
            dst.execute("ALTER TABLE scan_jobs RENAME TO ignored_jobs")
        self.clear_analysis()
        self.assertEqual(import_history(backup)["archived"], 5)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 5)
        sign_in_fixture(self.client, self.user)
        self.assertEqual(self.get("holdings")["total"], 0)

    def test_directions_and_same_day_intra_rounds(self):
        self.save(["old", self.locked("unlock", 2)], -24)
        self.save([self.locked("new", 3), self.asset("unlock", amount=2), "plain"])
        self.save([self.locked("new", 5), self.asset("unlock", amount=2), "plain"], 6)
        matrix = self.get("matrix", q="AK47 红线", days=8)
        self.assertEqual(matrix["today_total"], 5)
        self.assertEqual(matrix["rows"][0]["cells"][:2],
                         [{"count": 5, "people": 1}, {"count": None, "people": 0}])
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 1)
        self.assertEqual(self.get("matrix", q="久经 不存在")["total"], 0)
        self.assertEqual(self.get("holdings", locked_only=1)["rows"][0]["net"], 5)
        item = self.get("item", item_key=self.market)
        self.assertEqual(item["summary"], {"add": 5, "remove": 1, "unlocked_add": 1,
                                           "released": 2, "net": 5, "participants": 1})
        self.assertEqual(item["item"]["locked"], 5)
        self.assertEqual(item["top"][0]["holding"], 8)
        self.assertEqual(item["top"][0]["label"], "我的备注")
        warehouse = self.get("warehouse", target_id=self.target.id)
        self.assertEqual(warehouse["warehouse"]["holding"], 8)
        self.assertEqual(warehouse["active"][0]["add"], 5)
        self.assertEqual(warehouse["calendar"][0]["items"][0]["released"], 2)
        self.assertIsNone(warehouse["calendar"][1]["remove"])
        self.assertEqual(self.get("warehouses", q="我的备注")["rows"][0]["net"], 5)
        for mode in ("day", "holding", "add", "remove"):
            result = self.get("detail", mode=mode, day=self.day, item_key=self.market)
            self.assertEqual(result["rows"][0]["add"], 5)
            self.assertEqual(result["rows"][0]["remove"], 1)

    def test_incomplete_language_and_missing_baselines(self):
        self.save([self.locked("old")], -72)
        self.save([self.asset("old", name="renamed"), "a"])
        self.save([], 6, status="partial")
        self.assertIsNone(self.get("matrix")["today_total"])
        self.save(["old", "a"], 13)
        self.assertEqual(self.get("matrix")["today_total"], 0)
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 0)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 2)
        self.assertEqual(self.get("warehouses")["rows"][0]["net"], 0)

    def test_changed_language_and_unlock_are_not_removals(self):
        self.save([self.locked("a")])
        self.save([self.asset("a", name="AK-47 | Redline")], 6)
        self.assertEqual(self.get("matrix")["total"], 0)
        self.assertEqual(self.get("matrix", direction="remove")["total"], 0)
        result = self.get("item", item_key=self.market)["summary"]
        self.assertEqual((result["released"], result["net"]), (1, 0))

    def test_permissions_dates_and_deduplication(self):
        other = self.add_target("76561198000000002", subscribe=False)
        db.session.add_all([Subscription(user_id=self.admin.id, target_id=other.id, remark="隐藏仓库"),
                            Subscription(user_id=self.admin.id, target_id=self.target.id, remark="站长备注")])
        db.session.commit()
        for t in (self.target, other):
            self.save([], -24, target=t)
            self.save([self.locked("a")], target=t)
        self.get("matrix", scope="all", status=403)
        self.get("matrix", user_id=self.admin.id, status=403)
        self.get("warehouse", target_id=other.id, status=404)
        self.assertNotIn("站长备注", str(self.get("holdings")))
        self.assertEqual(self.get("warehouses", q="站长备注")["total"], 0)
        self.assertEqual(self.get("warehouses", q="测试账号")["total"], 1)
        sign_in_fixture(self.client, self.admin)
        result = self.get("matrix", scope="all")
        self.assertEqual(result["rows"][0]["cells"][0], {"count": 2, "people": 2})
        self.assertIn("站长备注", str(self.get("holdings")))
        self.assertEqual(self.get("warehouses", q="我的备注")["total"], 1)
        data = self.get("warehouses", user_id=self.user.id)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["rows"][0]["label"], "我的备注")
        self.get("warehouse", target_id=other.id, user_id=self.user.id, status=404)
        for args in ({"days": 0}, {"date": "2099-01-01"}, {"sort": "x"}, {"page": -2}, {"scope": "x"}):
            self.get("matrix", status=400, **args)
        self.get("item", item_key="missing", status=404)
        self.get("detail", item_key=self.market, mode="day", day="1900-01-01", status=400)
        with self.client.session_transaction() as session:
            session.clear()
        self.get("matrix", status=401)

    def test_extra_scan_not_visible_even_for_same_target(self):
        self.save([], -24)
        self.save([self.locked("public")])
        secret = self.locked("private", 3, market_name="secret", name="仅管理员")
        archive_private_snapshot(self.target.id, self.today + timedelta(hours=1),
                                 [self.locked("public"), secret], policy="legacy")
        db.session.commit()
        self.assertEqual(self.get("matrix")["today_total"], 1)
        self.get("item", item_key="secret", status=404)
        self.assertEqual(self.get("warehouses")["rows"][0]["holding"], 1)
        sign_in_fixture(self.client, self.admin)
        self.assertEqual(self.get("matrix")["today_total"], 4)
        self.assertEqual(self.get("item", item_key="secret")["item"]["holding"], 3)
        self.save([self.locked("public"), self.locked("third")], 6)
        self.assertEqual(self.get("matrix")["today_total"], 5)
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 3)
        sign_in_fixture(self.client, self.user)
        self.assertEqual(self.get("matrix")["today_total"], 2)
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 0)
        self.get("item", item_key="secret", status=404)

    def test_archives_survive_pruning_and_do_not_resurrect_deleted_targets(self):
        self.save([], -24)
        self.save([self.locked("first", 3)])
        self.assertEqual(backfill_analysis()["archived"], 0)
        backup = Path(self.temp.name) / "prior.db"
        with closing(sqlite3.connect(backup)) as dst:
            db.session.connection().connection.driver_connection.backup(dst)
        db.session.query(AnalysisDay).delete()
        db.session.query(AnalysisCursor).delete()
        db.session.query(Snapshot).delete()
        db.session.commit()
        self.assertEqual(import_history(backup)["archived"], 2)
        self.assertEqual(import_history(backup)["duplicates"], 2)
        self.assertEqual(self.get("matrix")["today_total"], 3)
        self.assertEqual(Snapshot.query.count(), 0)
        db.session.delete(self.target)
        db.session.commit()
        self.assertEqual(AnalysisDay.query.count(), 0)
        self.assertEqual(AnalysisCursor.query.count(), 0)
        self.assertGreaterEqual(import_history(backup)["unmatched"], 1)
        self.assertFalse(SteamTarget.query.filter_by(steamid="76561198000000001").first())

    def test_variant_switch_sort_and_pagination(self):
        self.save([], -24)
        other = self.locked("other", 12, classid="102", name="AK-47 | 红线 (略有磨损)",
                            raw_name="AK-47 | Redline (Minimal Wear)", market_name="AK-47 | Redline (Minimal Wear)")
        self.save([other, self.locked("first", 3)])
        rows = self.get("matrix", per_page=1, page=2, sort=self.day)
        self.assertEqual(rows["total"], 2)
        self.assertEqual(rows["rows"][0]["total"], 3)
        self.assertEqual(len(self.get("item", item_key=self.market)["variants"]), 2)
        self.assertEqual(self.get("holdings", q="Redline 略磨损")["total"], 0)
        self.assertEqual(self.get("holdings", q="Redline 略有")["total"], 1)

    def test_expired_and_non_super_admin(self):
        self.user.role = "admin"
        db.session.commit()
        sign_in_fixture(self.client, self.user)
        self.get("matrix", scope="all", status=403)
        self.user.role = "user"
        self.user.account_kind = "customer"
        self.user.plan = "monthly"
        self.user.activation_expires_at = self.today - timedelta(days=12)
        db.session.commit()
        sign_in_fixture(self.client, self.user)
        self.get("matrix", status=403)
        self.assertIsNotNone(db.session.get(User, self.user.id))

    def test_missing_inventory_is_distinct_from_complete_empty(self):
        self.assertIsNone(self.get("warehouses")["rows"][0]["holding"])
        self.assertIsNone(self.get("matrix")["today_total"])
        self.save([self.locked("first", 5)], -24)
        self.save([], status="partial")
        self.assertEqual(self.get("warehouses")["rows"][0]["holding"], 5)
        self.assertEqual(self.get("holdings")["observed"][0], 0)
        self.save([], 6)
        self.assertEqual(self.get("warehouses")["rows"][0]["holding"], 0)
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 5)
        self.assertEqual(self.get("holdings")["total"], 0)
        self.assertEqual(self.get("item", item_key=self.market)["item"]["holding"], 0)

    def test_grace_period_freezes_within_a_calendar_day(self):
        self.save([], -48)
        self.save([self.locked("first", 3)], -24)
        self.save_round(17, -23.5)
        self.save([self.locked("first", 5)], -18)
        self.user.account_kind = "customer"
        self.user.plan = "monthly"
        self.user.activation_expires_at = self.today - timedelta(hours=23)
        db.session.commit()
        sign_in_fixture(self.client, self.user)
        data = self.get("holdings")
        self.assertEqual(data["holding_warehouses"], 1)
        self.assertEqual(data["rows"][0]["holding"], 3)
        self.assertEqual(self.get("holdings", days=1)["rows"][0]["holding"], 3)
        self.assertEqual(self.get("matrix")["rows"][0]["total"], 3)
        sign_in_fixture(self.client, self.admin)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 5)

    def test_unrelated_warehouse_cannot_supply_a_missing_item_baseline(self):
        # A 在两天内均可比，B 只有一张快照且是 X 的唯一持有人。
        for hour in (-48, -24, 0):
            self.save([], hour)
        other = self.add_target("76561198000000002")
        self.save([self.locked("x", 2)], 0, target=other)
        positions = self.get("holdings")
        self.assertEqual(positions["compared"][:2], [1, 1])
        self.assertEqual(positions["rows"][0]["holding"], 2)
        self.assertIsNone(positions["rows"][0]["net"])
        self.assertIsNone(self.get("matrix", q="红线")["today_total"])
        profile = self.get("item", item_key=self.market)
        self.assertIsNone(profile["summary"]["net"])
        self.assertIsNone(profile["calendar"][0]["remove"])
        for mode in ("holding", "day", "add", "remove"):
            detail = self.get("detail", item_key=self.market, mode=mode, day=self.day)
            self.assertIsNone(detail["summary"]["add"])

        # B 同日第二次未变化时才有真正的零；B 清仓后保留其历史贡献。
        self.save([self.locked("x", 2)], 6, target=other)
        self.assertEqual(self.get("holdings")["rows"][0]["net"], 0)
        self.assertEqual(self.get("matrix", q="红线")["today_total"], 0)
        self.save([], 13, target=other)
        row = self.get("matrix", direction="remove")["rows"][0]
        self.assertEqual(row["cells"][0]["count"], 2)
        self.assertIsNone(row["cells"][1]["count"])
        self.assertEqual(self.get("item", item_key=self.market)["summary"]["net"], -2)

    def test_own_marks_only_and_no_data_for_unsubscribed_scope(self):
        self.save([], -24)
        self.save([self.locked("first")])
        db.session.add(WarehouseMark(user_id=self.user.id, target_id=self.target.id, kind="tag", label="重点"))
        db.session.commit()
        self.assertEqual(self.get("matrix", tag="重点")["today_total"], 1)
        sign_in_fixture(self.client, self.admin)
        self.assertEqual(self.get("matrix", tag="重点")["total"], 0)
        self.assertEqual(self.get("matrix", scope="mine")["target_count"], 0)
        self.get("item", scope="mine", item_key=self.market, status=404)
        db.session.add(WarehouseMark(user_id=self.admin.id, target_id=self.target.id, kind="tag", label="重要"))
        db.session.commit()
        self.assertEqual(self.get("matrix", user_id=self.user.id, tag="重要")["today_total"], 1)

    def test_backfill_compressed_aggregates_survive_source_removal(self):
        self.save([], -24)
        self.save([self.locked("a", 5)])
        self.save([self.locked("a", 3)], 6)
        db.session.query(AnalysisDay).delete()
        db.session.query(AnalysisCursor).delete()
        db.session.commit()
        self.assertEqual(backfill_analysis()["archived"], 3)
        self.assertEqual(backfill_analysis()["archived"], 0)
        db.session.query(Snapshot).delete()
        db.session.commit()
        self.assertEqual(self.get("matrix")["today_total"], 5)
        self.assertEqual(self.get("matrix", direction="remove")["today_total"], 2)
        self.assertEqual(self.get("holdings")["rows"][0]["holding"], 3)
