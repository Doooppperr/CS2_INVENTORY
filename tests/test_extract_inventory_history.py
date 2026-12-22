from __future__ import annotations

import gzip
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
import zlib
from contextlib import closing, redirect_stdout
from pathlib import Path

from scripts import extract_inventory_history as archive

STEAM = "76561198000000001"
CREATED = "2026-01-01 00:00:00"
SCAN = "2026-01-04 01:02:03"
SECRET = "SECRET_NEVER_EXPORT"
SCHEMA = """
CREATE TABLE steam_targets (id INTEGER PRIMARY KEY, steamid TEXT UNIQUE, created_at TEXT, persona_name TEXT);
CREATE TABLE users (id INTEGER PRIMARY KEY, is_active, role, account_kind, plan, activation_expires_at, password_hash);
CREATE TABLE subscriptions (target_id, user_id, remark);
CREATE TABLE snapshots (id INTEGER PRIMARY KEY, target_id, scanned_at, total_items, coverage, errors_json, payload_gzip);
CREATE TABLE snapshot_items (snapshot_id, asset_key, name, amount, is_trade_protected, evidence_json, first_seen_at);
CREATE TABLE daily_observations (target_id, day, scanned_at, status, assets_json, report_json);
CREATE TABLE target_asset_history (target_id, asset_key, first_seen_at, last_seen_at);
CREATE TABLE credentials (api_key);
"""


def execute(path, sql, *values):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql, values)


def make_db(path, *, target=1, steamid=STEAM, created=CREATED):
    path.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO steam_targets VALUES (?,?,?,?)", (target, steamid, created, SECRET))
        db.execute("INSERT INTO users VALUES (1,1,'user','customer','permanent',NULL,?)", (SECRET,))
        db.execute("INSERT INTO subscriptions VALUES (?,1,?)", (target, SECRET))
        db.execute("INSERT INTO credentials VALUES (?)", (SECRET,))
    return path


def add_snapshot(path, *, target=1, sid=1, scanned=SCAN, amount=2, full=True,
                 protected_at=None, key="123", observation="live", policy="api_preferred_v2"):
    context = {"complete": True, "returned_assets": amount}
    if protected_at:
        context["scanned_at"] = protected_at
    quality = {"source_policy": policy, "comparable": full, "scan_round": "2",
               "api_contexts": {"protected": context, "other": {"complete": full}}}
    payload = gzip.compress(json.dumps({"quality": quality, "errors": [SECRET]}).encode())
    execute(path, "INSERT INTO snapshots VALUES (?,?,?,?,?,?,?)", sid, target, scanned, amount + int(full),
            "complete" if full else "degraded", "[]" if full else json.dumps([SECRET]), payload)
    for section, asset_key, count in [("protected", key, amount)] + ([("other", "987", 1)] if full else []):
        evidence = {"api_contexts": [section], "observation": observation, "sources": [SECRET],
                    "market_name": "AK-47 | Test", "item_type": "Rifle", "private_data": SECRET}
        execute(path, "INSERT INTO snapshot_items VALUES (?,?,?,?,?,?,?)",
                sid, asset_key, "步枪", count, int(section == "protected"), json.dumps(evidence), CREATED)


def add_daily(path, target=1):
    assets = [{"id": "123", "amount": 2, "observation": "live", "name": "步枪", "extra": SECRET}]
    change = {"verified": True, "key": "Test", "name": "步枪", "before": 1, "after": 2, "delta": 1,
              "increase": 1, "decrease": 0, "first_seen": 1, "reappeared": 0, "reason": SECRET}
    report = {"quality": {"comparable": True, "source_policy": "api_only_v1", "raw": SECRET},
              "comparable": True, "baseline_at": "2026-01-03T09:00:00+08:00", "baseline_status": "ready",
              "changes": [change, {"verified": False, "key": SECRET}]}
    execute(path, "INSERT INTO daily_observations VALUES (?,?,?,?,?,?)", target, "2026-01-04",
            SCAN, "ready", json.dumps(assets), json.dumps(report))


def add_range(path, first, last, target=1):
    execute(path, "INSERT INTO target_asset_history VALUES (?,?,?,?)", target, "123", first, last)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "state #1"
        self.current = make_db(self.root / archive.DB_NAME)
        self.out = Path(tmp.name) / "results.sqlite"

    def backup(self, number=1, **kwargs):
        return make_db(self.root / f"pre-deploy-{number:040x}" / archive.DB_NAME, **kwargs)

    def run_archive(self):
        def fingerprints():
            return {p: (hashlib.sha256(p.read_bytes()).digest(), p.stat().st_mtime_ns)
                    for p in self.root.rglob("*") if p.is_file()}

        before = fingerprints()
        report = archive.extract(self.root, self.out)
        self.assertEqual(before, fingerprints())
        self.assertEqual(archive.verify(self.out, report["sha256"]), report)
        self.assertNotIn(SECRET, json.dumps(report))
        self.assertNotIn(SECRET.encode(), self.out.read_bytes())
        return report

    def query(self, sql):
        with closing(sqlite3.connect(self.out)) as db:
            return list(db.execute(sql))

    def test_business_keys_daily_projection_and_compaction(self):
        add_snapshot(self.current, sid=200)
        add_range(self.current, "2026-01-02", SCAN)
        old = self.backup(target=9)
        repair = make_db(self.root / "completeness-fix-20261020" / "before-probe.db")
        for path, target in ((old, 9), (repair, 1)):
            add_snapshot(path, sid=1, target=target, scanned="2026-01-04T09:02:03+08:00")
            add_snapshot(path, sid=200, target=target, scanned="2026-01-03 12:00:00")
            add_daily(path, target=target)
        add_range(old, CREATED, SCAN, target=9)
        add_range(repair, "2026-01-03", "2026-01-05")
        result = self.run_archive()
        self.assertTrue(result["cleanup_allowed"])
        self.assertEqual(result["totals"], {"targets": 1, "snapshots": 1, "daily_observations": 1, "target_asset_history": 1})
        self.assertEqual([s["counts"]["snapshots_duplicate_current"] for s in result["sources"][1:]], [1, 1])
        self.assertEqual(result["sources"][2]["counts"]["snapshots_duplicate_backup"], 1)
        self.assertEqual(self.query("SELECT steamid,substr(first_seen_at,1,10),substr(last_seen_at,1,10) FROM target_asset_history"),
                         [(STEAM, "2026-01-01", "2026-01-05")])
        self.assertEqual(self.query("SELECT total_items,protected_items,scope FROM snapshots"), [(3, 2, "inventory")])
        items, assets, changes = [json.loads(zlib.decompress(blob)) for blob in self.query(
            "SELECT items_zlib, assets_zlib, changes_zlib FROM snapshots CROSS JOIN daily_observations")[0]]
        self.assertNotIn(SECRET, json.dumps([items, assets, changes]))
        self.assertEqual([x["is_trade_protected"] for x in items], [True, False])
        self.assertEqual([x["delta"] for x in changes], [1])

    def test_progress_final_and_independent_protected_round(self):
        first, second = self.backup(), self.backup(2)
        add_snapshot(first, full=False, protected_at=SCAN)
        add_snapshot(second, scanned="2026-01-04 01:03:00", protected_at=SCAN)
        add_snapshot(second, sid=3, full=False, scanned="2026-01-05 01:00:00")
        result = self.run_archive()
        self.assertTrue(result["cleanup_allowed"])
        self.assertEqual(self.query("SELECT scope,total_items,protected_items FROM snapshots ORDER BY observed_at"),
                         [("inventory", 3, 2), ("protected", None, 2)])
        self.assertEqual(result["sources"][2]["counts"]["snapshots_upgraded"], 1)

    def test_current_duplicates_leave_empty_archive_with_complete_audit(self):
        old = self.backup()
        for path in (self.current, old):
            add_daily(path)
            add_range(path, CREATED, SCAN)
            add_snapshot(path)
        result = self.run_archive()
        self.assertTrue(result["cleanup_allowed"])
        self.assertFalse(any(result["totals"].values()))
        self.assertEqual(result["sources"][1]["counts"]["history_covered_by_current"], 1)

    def test_deleted_recreated_inactive_expired_and_grace(self):
        old = self.backup()
        for n in range(2, 8):
            steamid = str(int(STEAM) + n)
            for path in (self.current, old):
                created = "2026-01-02" if n == 2 and path == self.current else CREATED
                execute(path, "INSERT INTO steam_targets VALUES (?,?,?,NULL)", n, steamid, created)
                execute(path, "INSERT INTO users VALUES (?,?, 'user','customer',?,?,NULL)", n, int(n != 3),
                        "monthly" if n in {4, 5, 7} else "permanent", "2099-01-01" if n == 7 else "2001-01-01")
                if path == old or n != 6:
                    execute(path, "INSERT INTO subscriptions VALUES (?,?,NULL)", n, n)
            add_snapshot(old, target=n, sid=n)
        execute(self.current, "UPDATE users SET activation_expires_at=datetime('now','-1 day') WHERE id=5")
        result = self.run_archive()
        self.assertEqual(result["sources"][1]["counts"]["recreated_targets"], 1)
        self.assertEqual(self.query("SELECT steamid FROM targets"), [(str(int(STEAM) + 7),)])
        self.assertTrue(result["cleanup_allowed"])

    def test_failed_cached_synthetic_conflicting_and_wrong_total(self):
        old = self.backup()
        add_snapshot(self.current)
        add_snapshot(old, amount=4)
        add_snapshot(old, sid=2, observation="cached")
        add_snapshot(old, sid=3, key="synthetic:x")
        add_snapshot(old, sid=4)
        execute(old, "UPDATE snapshots SET total_items=9 WHERE id=4")
        add_snapshot(old, sid=5)
        execute(old, "UPDATE snapshots SET coverage='private' WHERE id=5")
        add_daily(old)
        execute(old, "UPDATE daily_observations SET status='partial'")
        result = self.run_archive()
        self.assertFalse(result["cleanup_allowed"])
        self.assertFalse(any(result["totals"].values()))
        counts = result["sources"][1]["counts"]
        self.assertEqual((counts["snapshots_conflicts"], counts["snapshots_invalid"], counts["snapshots_unverified"]), (1, 3, 1))

    def test_old_schema_partial_results_missing_empty_and_corrupt_sources(self):
        old = self.backup()
        add_daily(old)
        execute(old, "ALTER TABLE snapshot_items DROP COLUMN is_trade_protected")
        execute(old, "DROP TABLE target_asset_history")
        self.backup(2)
        self.backup(3).write_bytes(b"")
        self.backup(4).write_bytes(b"broken")
        (self.root / ("pre-deploy-" + "a"*40)).mkdir()
        report = self.run_archive()
        self.assertEqual(report["totals"]["daily_observations"], 1)
        self.assertEqual(len(report["blocked_sources"]), 5)
        self.assertFalse(report["cleanup_allowed"])
        self.assertIn("missing_table:target_asset_history", report["sources"][1]["issues"])
        self.assertIn("missing_columns:snapshot_items.is_trade_protected", report["sources"][1]["issues"])

    def test_sidecars_and_no_clobber(self):
        old = self.backup()
        Path(str(old) + "-wal").write_bytes(b"not checkpointed")
        result = self.run_archive()
        self.assertFalse(result["cleanup_allowed"])
        self.assertIn("unmerged_sidecar", result["sources"][1]["issues"])
        for output in (old, self.out, self.current, old.parent / "new.db", Path(str(self.current) + "-shm")):
            with self.assertRaises(archive.Invalid):
                archive.extract(self.root, output)
        Path(str(self.current) + "-journal").write_bytes(b"pending")
        with self.assertRaises(archive.Invalid):
            archive.extract(self.root, self.out.with_suffix(".new"))
        self.assertFalse(self.out.with_suffix(".new").exists())

    def test_cli_no_sources_and_wrong_digest(self):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(archive.main(["--root", str(self.root), "--output", str(self.out)]), 2)
            self.assertEqual(archive.main(["--verify", str(self.out), "--sha256", "0"*64]), 1)
        first, second = map(json.loads, stdout.getvalue().splitlines())
        self.assertIn("no_sources", first["issues"])
        self.assertFalse(second["verified"])
        self.assertFalse(second["cleanup_allowed"])

    def test_broken_current_identity_never_publishes(self):
        execute(self.current, "ALTER TABLE steam_targets DROP COLUMN created_at")
        with self.assertRaises(archive.Invalid):
            archive.extract(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_conflicting_backups_are_quarantined_even_if_a_third_agrees(self):
        for number, amount in enumerate((2, 7, 2), 1):
            add_snapshot(self.backup(number), amount=amount)
        report = self.run_archive()
        self.assertFalse(report["cleanup_allowed"])
        self.assertEqual(report["totals"]["snapshots"], 0)
        self.assertEqual(len(report["blocked_sources"]), 3)

    def test_missing_expected_source_blocks_an_otherwise_valid_archive(self):
        add_snapshot(self.backup())
        report = archive.extract(self.root, self.out, expected_sources=2)
        self.assertEqual(report["totals"]["snapshots"], 1)
        self.assertIn("unexpected_source_count", report["sources"][0]["issues"])
        self.assertFalse(archive.verify(self.out)["cleanup_allowed"])

    def test_blob_recheck_valid_sqlite_with_bad_business_totals(self):
        add_snapshot(self.backup())
        self.run_archive()
        execute(self.out, "UPDATE snapshots SET protected_items=0")
        with self.assertRaisesRegex(archive.Invalid, "snapshot_totals"):
            archive.verify(self.out)

    def test_legacy_quality_and_empty_protected_round(self):
        old = self.backup()
        add_snapshot(old, policy="legacy")
        add_snapshot(old, sid=2, scanned="2026-01-05", amount=0, full=False)
        execute(old, "DELETE FROM snapshot_items WHERE snapshot_id=2")
        result = self.run_archive()
        self.assertTrue(result["cleanup_allowed"])
        self.assertEqual(self.query("SELECT source_policy,total_items,protected_items FROM snapshots ORDER BY observed_at"),
                         [("legacy", 3, 2), ("api_preferred_v2", None, 0)])

    def test_gzip_wal_header_both_repairs_and_maintenance_exclusion(self):
        old = self.backup()
        add_snapshot(old)
        Path(str(old) + "-wal").write_bytes(b"")
        Path(str(old) + "-shm").write_bytes(b"\0" * 32768)
        for number in (2, 3):
            plain = self.backup(number)
            add_daily(plain)
            if number == 2:
                execute(plain, "PRAGMA journal_mode=WAL")
                self.assertEqual(plain.read_bytes()[18:20], b"\x02\x02")
            zipped = plain.parent / archive.GZIP_NAME
            zipped.write_bytes(gzip.compress(plain.read_bytes()))
            Path(str(zipped) + ".meta.json").write_text(json.dumps({"secret": SECRET}))
            plain.unlink()
        for name, filename in archive.REPAIRS.items():
            add_range(make_db(self.root / name / filename), CREATED, SCAN)
        other = self.root / "maintenance-20261021"
        other.mkdir()
        (other / "OLD_VERSIONS.tar.gz").write_bytes(b"ignored")
        (other / archive.DB_NAME).write_bytes(b"ignored")
        result = self.run_archive()
        self.assertTrue(result["cleanup_allowed"], result)
        self.assertEqual(len(result["sources"]), 6)
        self.assertEqual(sum(s["filename"] == archive.GZIP_NAME for s in result["sources"]), 2)
        self.assertEqual(result["totals"]["daily_observations"], 1)
        self.assertEqual(result["totals"]["target_asset_history"], 1)

    def test_corrupt_gzip_crc_and_truncated_gzip_block_cleanup(self):
        for number in (1, 2):
            old = self.backup(number)
            blob = bytearray(gzip.compress(old.read_bytes()))
            blob[-8] ^= 1
            (old.parent / archive.GZIP_NAME).write_bytes(blob if number == 1 else b"bad")
            old.unlink()
        report = self.run_archive()
        self.assertEqual(len(report["blocked_sources"]), 2)
        self.assertFalse(report["cleanup_allowed"])
