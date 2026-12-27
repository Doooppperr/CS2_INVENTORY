"""用带来源证据的合成快照验证只读、同轮比对和有后续观测才计入分母。"""

from __future__ import annotations

import gzip
import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from cs2_inventory.research.retained import retained_summary


class RetainedCoverageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "sample #1.sqlite3"
        self.stamp = datetime(2026, 12, 15, 8, tzinfo=timezone.utc)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE snapshots (id INTEGER PRIMARY KEY, target_id TEXT, payload_gzip BLOB, scheduled_slot TEXT);
                CREATE TABLE snapshot_items (snapshot_id INTEGER, asset_key TEXT, amount INTEGER, evidence_json TEXT);
            """)

    def add(
        self,
        *,
        day=0,
        target="target-private",
        public=None,
        protected=None,
        gap=1,
        other_source="steam_public",
        changed=None,
        regular=True,
        offset=10,
    ):
        public, protected = public or {}, protected or {}
        with closing(sqlite3.connect(self.path)) as db:
            sid = db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] + 1
            now = self.stamp + timedelta(days=day)
            base = {
                "complete": True,
                "page_complete": True,
                "displayable": True,
                "private": False,
                "scan_round": f"round-{sid}",
                "scanned_at": now.isoformat(),
            }
            contexts = {
                "protected": dict(
                    base, origin="steamwebapi", returned_assets=sum(protected.values())
                ),
                "other": dict(
                    base,
                    origin=other_source,
                    returned_assets=sum(public.values()),
                    declared_total=sum(public.values()) + gap,
                    scanned_at=(now + timedelta(seconds=offset)).isoformat(),
                ),
            }
            for kind, updates in (changed or {}).items():
                contexts[kind].update(updates)
            blob = gzip.compress(
                json.dumps({"quality": {"api_contexts": contexts}}).encode()
            )
            db.execute(
                "INSERT INTO snapshots VALUES (?,?,?,?)",
                (sid, target, blob, f"s-{sid}" if regular else None),
            )
            for asset, number in (protected | public).items():
                origins = [
                    name
                    for name, group in [("protected", protected), ("other", public)]
                    if asset in group
                ]
                db.execute(
                    "INSERT INTO snapshot_items VALUES (?,?,?,?)",
                    (sid, asset, number, json.dumps({"api_contexts": origins})),
                )
            db.commit()

    def test_only_complete_paired_regular_rounds_with_verified_membership(self):
        self.add(
            public={"visible-hidden": 2, "both-hidden": 1},
            protected={"protected-hidden": 3, "both-hidden": 1},
            gap=4,
        )
        self.add(public={"zero-hidden": 1})
        self.add(changed={"other": {"page_complete": False}})
        self.add(changed={"other": {"private": True}})
        self.add(changed={"other": {"scan_round": "different"}})
        self.add(changed={"protected": {"returned_assets": 10}})
        self.add(protected={"synthetic:abc": 1})
        self.add(regular=False, protected={"omitted": 1})
        self.add(other_source="steamwebapi")
        self.add(changed={"protected": {"complete": False}})
        before = self.path.read_bytes()
        result = retained_summary(self.path)
        self.assertEqual(
            result["snapshots"],
            {
                "selected": 7,
                "public_incomplete": 2,
                "round_mismatch": 1,
                "membership_mismatch": 2,
                "usable": 2,
                "provider_positive": 1,
                "provider_empty": 1,
                "public_declared": 2,
                "positive_count_gap": 2,
                "gap_equals_locked_units": 1,
            },
        )
        self.assertEqual(
            result["assets"],
            {
                "public_all": 3,
                "public_when_positive": 2,
                "protected": 2,
                "shared_ids": 1,
            },
        )
        self.assertEqual(result["unique_target_asset_pairs"], 2)
        self.assertEqual(result["positive_time_gap_median_seconds"], 10)
        self.assertIsNone(result["independent_recall"])
        self.assertEqual(before, self.path.read_bytes())
        output = json.dumps(result)
        for token in ("target-private", "hidden", "round-", "omitted", "synthetic:abc"):
            self.assertNotIn(token, output)

    def test_only_distinct_target_assets_with_earlier_or_later_windows(self):
        self.add(day=-1, public={"prior": 1})
        self.add(day=1, protected={"late": 1, "prior": 1})
        self.add(day=0, protected={"late": 1, "prior": 1})
        self.add(day=0, target="second", protected={"late": 1})
        self.add(day=9, target="third", public={"prior": 1})
        self.add(
            day=0,
            target="second",
            offset=100,
            public={"late": 1},
            other_source="steamwebapi",
        )
        self.add(day=8, public={"late": 1}, other_source="steamwebapi", offset=0)
        self.add(day=3, public={"late": 1}, other_source="steamwebapi", offset=0)
        self.add(day=8, public={"late": 1}, changed={"other": {"returned_assets": 2}})
        result = retained_summary(self.path)
        self.assertEqual(result["unique_target_asset_pairs"], 3)
        public = result["other_context_follow_up"]["steam_public"]
        self.assertEqual(public["earlier_eligible"], 2)
        self.assertEqual(public["seen_earlier"], 1)
        self.assertEqual(public["later_eligible"], 2)
        self.assertEqual(public["seen_later"], 0)
        self.assertEqual(public["at_least_7_days_eligible"], 0)
        self.assertEqual(public["excluded_windows"], 1)
        partner = result["other_context_follow_up"]["steamwebapi"]
        self.assertEqual(partner["later_eligible"], 2)
        self.assertEqual(partner["seen_later"], 1)
        self.assertEqual(partner["at_least_7_days_eligible"], 2)
        self.assertEqual(partner["seen_at_least_7_days_later"], 1)
        self.assertEqual(partner["median_days_to_first_later_match"], 3.0)
        self.assertEqual(partner["targets_with_later_match"], 1)

    def test_passive_badge_counts_exclude_old_or_incomplete_results(self):
        self.add(public={"old": 1})
        before = retained_summary(self.path)["public_badges"]
        self.assertIsNone(before["asset_observations"])
        self.assertIsNone(before["positive_snapshots"])
        counts = {"protected": 1, "listed": 1, "unprotected": 0, "unknown": 1}
        public = {"shield": 1, "market": 1, "no-flag": 1}
        self.add(public=public, changed={"other": {"public_badges": counts}})
        self.add(
            public=public,
            changed={"other": {"public_badges": counts, "page_complete": False}},
        )
        self.add(
            public=public,
            changed={"other": {"public_badges": counts}},
            other_source="steamwebapi",
        )
        self.assertEqual(
            retained_summary(self.path)["public_badges"],
            {
                "eligible_snapshots": 2,
                "evaluated_snapshots": 1,
                "positive_snapshots": 1,
                "asset_observations": counts,
            },
        )

    def test_empty_copy_cli_and_nonexistent_path(self):
        path = self.path.with_name("missing.db")
        with self.assertRaises(FileNotFoundError):
            retained_summary(path)
        self.assertFalse(path.exists())
        expected = retained_summary(self.path)
        self.assertIsNone(expected["positive_time_gap_median_seconds"])
        self.assertEqual(expected["snapshots"]["usable"], 0)
        script = (
            Path(__file__).resolve().parents[1] / "scripts" / "research_coverage.py"
        )
        readout = subprocess.check_output(
            [sys.executable, "-I", str(script), "--database", str(self.path)]
        )
        self.assertEqual(json.loads(readout), expected)
