#!/usr/bin/env python3
"""Read quiescent SQLite sources, export only additional inventory observations.

No application imports (in particular no startup migrations or WAL pragmas).
See scripts/extract_inventory_history.md for the archive and exit-code contract.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zlib
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

DB_NAME = "cs2_inventory.db"
GZIP_NAME = DB_NAME + ".gz"
REPAIRS = {
    "completeness-fix-20261020": "before-probe.db",
    "scan-recovery-20261019": "before-scans.db",
}
DEPLOY = re.compile(r"pre-deploy-[0-9a-fA-F]{40}")
STEAM = re.compile(r"7656119[0-9]{10}")
POLICIES = {"api_only_v1", "api_preferred_v2"}
MAX_PAYLOAD = 64 << 20
MAX_GZIP_DB = 512 << 20
REQUIRED = {
    "steam_targets": "id steamid created_at",
    "subscriptions": "target_id",
    "snapshots": "id target_id scanned_at total_items coverage errors_json payload_gzip",
    "snapshot_items": "snapshot_id asset_key name amount is_trade_protected evidence_json",
    "daily_observations": "target_id day scanned_at status assets_json report_json",
    "target_asset_history": "target_id asset_key first_seen_at last_seen_at",
}
SCHEMA = """
PRAGMA foreign_keys=ON;
PRAGMA secure_delete=ON;
PRAGMA user_version=1;
CREATE TABLE sources (
    source_id INTEGER PRIMARY KEY, label TEXT NOT NULL, filename TEXT NOT NULL, size_bytes INTEGER,
    sha256 TEXT, counts_json TEXT NOT NULL, issues_json TEXT NOT NULL, UNIQUE(label,filename)
);
CREATE TABLE targets (
    steamid TEXT PRIMARY KEY, target_created_at TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE snapshots (
    steamid TEXT REFERENCES targets, observed_at TEXT, scanned_at TEXT NOT NULL,
    source_policy TEXT NOT NULL, scan_round TEXT, scope TEXT NOT NULL,
    total_items INTEGER, protected_items INTEGER NOT NULL, items_zlib BLOB NOT NULL,
    source_id INTEGER NOT NULL REFERENCES sources CHECK(source_id > 0),
    PRIMARY KEY(steamid, observed_at),
    CHECK((scope='inventory' AND total_items >= protected_items AND total_items IS NOT NULL)
          OR (scope='protected' AND total_items IS NULL))
) WITHOUT ROWID;
CREATE TABLE daily_observations (
    steamid TEXT REFERENCES targets, day TEXT, scanned_at TEXT NOT NULL, source_policy TEXT NOT NULL,
    total_items INTEGER NOT NULL, comparable INTEGER NOT NULL, baseline_at TEXT,
    assets_zlib BLOB NOT NULL, changes_zlib BLOB NOT NULL,
    source_id INTEGER NOT NULL REFERENCES sources CHECK(source_id > 0),
    PRIMARY KEY(steamid, day)
) WITHOUT ROWID;
CREATE TABLE target_asset_history (
    steamid TEXT REFERENCES targets, asset_key TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
    first_source_id INTEGER NOT NULL REFERENCES sources CHECK(first_source_id > 0),
    last_source_id INTEGER NOT NULL REFERENCES sources CHECK(last_source_id > 0),
    PRIMARY KEY(steamid, asset_key), CHECK(first_seen_at <= last_seen_at)
) WITHOUT ROWID;
"""


class Invalid(ValueError):
    """An input or output invariant failed. Only fixed reason codes reach reports."""


def require(ok, code="invalid_data"):
    if not ok:
        raise Invalid(code)


def timestamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="microseconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unpack(blob, *, gzip=False):
    decoder = zlib.decompressobj(31 if gzip else 15)
    data = decoder.decompress(blob, MAX_PAYLOAD + 1)
    require(decoder.eof and not decoder.unused_data and len(data) <= MAX_PAYLOAD, "bad_payload")
    return json.loads(data)


def file_hash(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def fingerprint(path):
    require(not path.is_symlink() and not path.parent.is_symlink(), "symlink")
    require(path.is_file(), "missing_file")
    for suffix in ("-wal", "-journal"):
        database = path.with_suffix("") if path.name == GZIP_NAME else path
        sidecar = Path(str(database) + suffix)
        require(not sidecar.is_symlink() and not (sidecar.exists() and sidecar.stat().st_size), "unmerged_sidecar")
    info = path.stat()
    require(info.st_size > 0, "empty_file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def compressed_source(path):
    """Inflate one gzip member in RAM only. Bound allocation before trusting ISIZE."""
    with path.open("rb") as raw:
        raw.seek(-4, os.SEEK_END)
        size = int.from_bytes(raw.read(4), "little")
        require(100 <= size <= MAX_GZIP_DB, "gzip_size")
        raw.seek(0)
        image = bytearray(size)
        with gzip.GzipFile(fileobj=raw, mode="rb") as stream:
            for offset in range(0, size, 1 << 20):
                block = memoryview(image)[offset:offset + (1 << 20)]
                require(stream.readinto(block) == len(block), "gzip_short_read")
            require(not stream.read(1), "gzip_extra_data")  # force the CRC check
    require(image[:16] == b"SQLite format 3\0", "gzip_not_sqlite")
    # SQLite deserialize cannot open a WAL-format image. The standalone backup
    # has no WAL (checked above); adjust only the transient in-memory header.
    if image[18:20] == b"\x02\x02":
        image[18:20] = b"\x01\x01"
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(image)
        return db
    except Exception:
        db.close()
        raise


def readonly(path):
    # mode=ro alone can create -wal/-shm or modify a reader mark in shared memory.
    db = (compressed_source(path) if path.name == GZIP_NAME else
          sqlite3.connect(path.absolute().as_uri() + "?mode=ro&immutable=1", uri=True))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    return db


def discover(root):
    """No recursive search, arbitrary siblings, metadata or maintenance archives."""
    paths = []
    for entry in sorted(root.iterdir()):
        if entry.name in REPAIRS:
            paths.append(entry / REPAIRS[entry.name])
        elif entry.name.startswith("pre-deploy-"):
            files = [entry / name for name in (DB_NAME, GZIP_NAME) if (entry / name).exists()]
            paths.extend(files or [entry / DB_NAME])
    return paths


@dataclass
class Source:
    number: int
    path: Path
    counts: Counter = field(default_factory=Counter)
    issues: set = field(default_factory=set)
    stamp: tuple | None = None
    sha256: str | None = None

    @property
    def label(self):
        return self.path.parent.name if self.number else "."

    def inspect_schema(self, db):
        require(db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok", "sqlite_quick_check")
        tables = {r[1] for r in db.execute("PRAGMA table_list") if r[0] == "main" and r[2] == "table"}
        needed = REQUIRED.copy()
        if not self.number:
            needed["users"] = "id is_active role account_kind plan activation_expires_at"
            needed["subscriptions"] += " user_id"
        columns = {}
        for table, fields in needed.items():
            if table not in tables:
                self.issues.add("missing_table:" + table)
                continue
            available = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
            missing = set(fields.split()) - available
            if missing:
                self.issues.add("missing_columns:" + table + "." + ",".join(sorted(missing)))
            else:
                columns[table] = available
        return columns


def current_targets(db, now):
    targets = {}
    # Read only access predicates, never names, passwords, API keys or subscription remarks.
    for row in db.execute("""
        SELECT t.steamid,t.created_at,u.role,u.account_kind,u.plan,u.activation_expires_at
        FROM steam_targets t JOIN subscriptions s ON s.target_id=t.id
        JOIN users u ON u.id=s.user_id WHERE u.is_active=1
    """):
        if (row["role"] == "admin" or row["account_kind"] == "internal" or row["plan"] == "permanent"
                or (row["activation_expires_at"] and timestamp(row["activation_expires_at"]) > now)):
            steamid, created = row["steamid"], timestamp(row["created_at"])
            require(STEAM.fullmatch(steamid) and targets.setdefault(steamid, created) == created, "ambiguous_target")
    return targets


def text_field(value, limit=512):
    require(isinstance(value, str) and len(value) <= limit and "\0" not in value)
    return value


def asset_key(value):
    require(text_field(value, 128).strip() and not value.startswith("synthetic:"), "unreliable_id")
    return value


def units(value):
    require(type(value) is int and 0 <= value < 2**63)
    return value


def asset(key, name, amount, market, kind, classid, instanceid):
    require(units(amount) > 0 and text_field(name).strip())
    return {"asset_key": asset_key(key), "name": name, "amount": amount,
            "market_name": text_field(market), "item_type": text_field(kind),
            "classid": text_field(classid, 64), "instanceid": text_field(instanceid, 64)}


def ordered(items):
    items.sort(key=lambda item: item["asset_key"])
    require(len({i["asset_key"] for i in items}) == len(items), "duplicate_asset")
    return items


def policy_of(quality):
    policy = quality.get("source_policy", "legacy")
    require(policy == "legacy" or policy in POLICIES, "unknown_policy")
    return policy


def snapshot(db, sql, row, created):
    if row["coverage"] in {"failed", "private"}:
        return None
    scanned = timestamp(row["scanned_at"])
    require(scanned >= created, "predates_target")
    payload = unpack(row["payload_gzip"], gzip=True)
    quality = payload.get("quality", {})
    policy = policy_of(quality)
    errors = json.loads(row["errors_json"])
    require(isinstance(errors, list))
    full = row["coverage"] in {"ok", "complete"} and quality.get("comparable", policy == "legacy" and not errors) is True
    observed, scan_round, protected_context = scanned, None, {}
    if policy in POLICIES:
        contexts = quality["api_contexts"]
        protected_context = contexts.get("protected", {})
        if protected_context.get("complete") is not True:
            require(not full, "contradictory_quality")
            return None
        require(not protected_context.get("errors") and not protected_context.get("private")
                and protected_context.get("origin", "steamwebapi") == "steamwebapi", "contradictory_quality")
        if full:
            other = contexts["other"]
            require(other.get("complete") is True and other.get("origin", "steamwebapi") == "steamwebapi"
                    and not other.get("errors") and not errors, "contradictory_quality")
        if protected_context.get("scanned_at"):
            observed = timestamp(protected_context["scanned_at"])
            require(observed >= created, "predates_target")
        value = str(quality.get("scan_round", ""))
        if re.fullmatch(r"[0-9]{1,20}", value):
            scan_round = value
    elif not full or errors:
        return None

    items = []
    total = locked = 0
    for item in db.execute(sql, (row["id"],)):
        amount = units(item["amount"])
        total += amount
        require(item["is_trade_protected"] in (0, 1))
        protected = bool(item["is_trade_protected"])
        if not full and not protected:
            continue
        evidence = json.loads(item["evidence_json"])
        require(evidence.get("observation") == "live", "non_live_asset")
        if policy in POLICIES:
            sections = evidence["api_contexts"]
            require(isinstance(sections, list) and ("protected" if protected else "other") in sections
                    and protected == ("protected" in sections), "inconsistent_section")
        result = asset(item["asset_key"], item["name"], amount,
                       evidence.get("market_name", ""), evidence.get("item_type", ""),
                       item["classid"], item["instanceid"])
        result["is_trade_protected"] = protected
        if item["first_seen_at"]:
            first = timestamp(item["first_seen_at"])
            require(created <= first <= scanned, "invalid_first_seen")
            result["first_seen_at"] = first
        items.append(result)
        if protected:
            locked += amount
    require(total == units(row["total_items"]), "item_count_mismatch")
    require(protected_context.get("returned_assets", locked) == locked, "protected_count_mismatch")
    return observed, scanned, policy, scan_round, "inventory" if full else "protected", total if full else None, locked, ordered(items)


def daily(row, created):
    if row["status"] != "ready":
        return None
    report = json.loads(row["report_json"])
    quality = report.get("quality", {})
    policy = policy_of(quality)
    require(quality.get("comparable", True) is True, "contradictory_quality")
    day = date.fromisoformat(row["day"]).isoformat()
    scanned = timestamp(row["scanned_at"])
    require(scanned >= created, "predates_target")
    assets = []
    for raw in json.loads(row["assets_json"]):
        require(raw["observation"] == "live", "non_live_asset")
        item = asset(raw["id"], raw["name"], raw["amount"], raw.get("market", ""), raw.get("kind", ""),
                     raw.get("classid", ""), raw.get("instanceid", "0"))
        if "first_seen" in raw:
            require(type(raw["first_seen"]) in (float, int))
            item["first_seen_at"] = datetime.fromtimestamp(raw["first_seen"], UTC).isoformat(timespec="microseconds")
            require(created <= item["first_seen_at"] <= scanned, "invalid_first_seen")
        assets.append(item)
    comparable = report.get("comparable") is True
    baseline, changes = None, []
    if comparable:
        baseline = timestamp(report["baseline_at"])
        require(created[:19] <= baseline[:19] and baseline < scanned and report.get("baseline_status", "ready") == "ready"
                and policy_of(report.get("baseline_quality") or {"source_policy": policy}) == policy, "invalid_baseline")
        for raw in report["changes"]:
            if raw.get("verified") is not True:
                continue
            change = {"key": text_field(raw["key"]), "name": text_field(raw["name"])}
            for field_name in ("before", "after", "first_seen", "reappeared", "increase", "decrease"):
                change[field_name] = units(raw[field_name])
            require(raw["delta"] == change["after"] - change["before"], "invalid_delta")
            change["delta"] = raw["delta"]
            changes.append(change)
        changes.sort(key=lambda item: item["key"])
    return day, scanned, policy, sum(a["amount"] for a in assets), int(comparable), baseline, ordered(assets), changes


def digest(items):
    return hashlib.sha256(encode(items)).digest()


# Invalid rows block cleanup for their source. Report codes only, never parser exceptions
# (e.g. an upstream error might include a token).
DATA_ERRORS = (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, EOFError, zlib.error)


class Collector:
    def __init__(self, out, sources):
        self.out = out
        self.sources = sources
        self.targets = {}
        self.seen = {}
        self.conflicts = set()
        self.live_history = {}

    def event(self, src, steamid, table, data):
        if data is None:
            src.counts[f"{table}_unverified"] += 1
            return
        src.counts[f"{table}_eligible"] += 1
        key = (table, steamid, data[0])
        if table == "snapshots":
            # A progress callback and its final result share the protected API observation.
            # Localized display names can change while asset identity and amounts stay the same.
            *fields, items = data
            facts = [(x["asset_key"], x["amount"], x["is_trade_protected"]) for x in items]
            base = digest((data[2], [x for x in facts if x[2]]))
            full = digest(facts) if data[4] == "inventory" else None
            blobs = [items]
        else:
            *fields, assets, changes = data
            base = digest((data[1:4], assets))
            full = digest((data[5], changes)) if data[4] else None
            blobs = [assets, changes]
        if key in self.seen:
            previous, other_base, other_full = self.seen[key]
            if key in self.conflicts or base != other_base or (full and other_full and full != other_full):
                src.counts[f"{table}_conflicts"] += 1
                src.issues.add("conflict:" + table)
                self.sources[previous].issues.add("conflict:" + table)
                # No winner by directory order. Later copies cannot revive an ambiguous event.
                self.conflicts.add(key)
                column = "observed_at" if table == "snapshots" else "day"
                self.out.execute(f"DELETE FROM {table} WHERE steamid=? AND {column}=?", (steamid, data[0]))
                return
            if not full or other_full:
                src.counts[f"{table}_duplicate_" + ("backup" if previous else "current")] += 1
                return
            src.counts[f"{table}_upgraded"] += 1
        self.seen[key] = src.number, base, full
        if src.number:
            values = [steamid, *fields, *(zlib.compress(encode(obj)) for obj in blobs), src.number]
            self.out.execute(f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' for _ in values)})", values)

    def history(self, src, steamid, created, row):
        key = asset_key(row["asset_key"])
        first, last = timestamp(row["first_seen_at"]), timestamp(row["last_seen_at"])
        require(created <= first <= last, "invalid_history_range")
        src.counts["history_eligible"] += 1
        if not src.number:
            self.live_history[steamid, key] = first, last
            return
        current = self.live_history.get((steamid, key))
        if current and current[0] <= first and last <= current[1]:
            src.counts["history_covered_by_current"] += 1
            return
        changed = self.out.execute("""
            INSERT INTO target_asset_history VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(steamid, asset_key) DO UPDATE SET
               first_seen_at=min(first_seen_at, excluded.first_seen_at),
               last_seen_at=max(last_seen_at, excluded.last_seen_at),
               first_source_id=iif(first_seen_at > excluded.first_seen_at, excluded.first_source_id, first_source_id),
               last_source_id=iif(last_seen_at < excluded.last_seen_at, excluded.last_source_id, last_source_id)
            WHERE first_seen_at > excluded.first_seen_at OR last_seen_at < excluded.last_seen_at
        """, (steamid, key, first, last, src.number, src.number)).rowcount
        src.counts["history_extended" if changed else "history_covered_by_backup"] += 1

    def consume(self, src, db, columns):
        matched = {}
        target_ids = set()
        for row in db.execute("""
            SELECT t.id,t.steamid,t.created_at,
                   EXISTS(SELECT 1 FROM subscriptions s WHERE s.target_id=t.id) AS subscribed
            FROM steam_targets t
        """):
            target_ids.add(row["id"])
            steamid = row["steamid"]
            if not row["subscribed"] or steamid not in self.targets:
                src.counts["out_of_scope_targets"] += 1
            elif timestamp(row["created_at"]) != self.targets[steamid]:
                src.counts["recreated_targets"] += 1
            else:
                matched[row["id"]] = steamid
        src.counts["matched_targets"] = len(matched)
        item_columns = columns.get("snapshot_items", set())
        if item_columns and "snapshots" in columns and db.execute("""
            SELECT 1 FROM snapshot_items i LEFT JOIN snapshots s ON i.snapshot_id=s.id
            WHERE s.id IS NULL LIMIT 1
        """).fetchone():
            src.issues.add("orphan_snapshot_items")
        optional = [name if name in item_columns else f"{default} AS {name}"
                    for name, default in [("classid", "''"), ("instanceid", "'0'"), ("first_seen_at", "NULL")]]
        item_sql = ("SELECT asset_key, name, amount, is_trade_protected, evidence_json, " + ",".join(optional)
                    + " FROM snapshot_items WHERE snapshot_id=?")
        for table in ("snapshots", "daily_observations", "target_asset_history"):
            if table not in columns or (table == "snapshots" and not item_columns):
                continue
            fields = ",".join(REQUIRED[table].split())
            for row in db.execute(f"SELECT {fields} FROM {table}"):
                src.counts[table + "_rows"] += 1
                steamid = matched.get(row["target_id"])
                if not steamid:
                    if row["target_id"] not in target_ids:
                        src.issues.add("orphan_target:" + table)
                    src.counts[table + "_out_of_scope"] += 1
                    continue
                created = self.targets[steamid]
                try:
                    if table == "snapshots":
                        self.event(src, steamid, table, snapshot(db, item_sql, row, created))
                    elif table == "daily_observations":
                        self.event(src, steamid, table, daily(row, created))
                    else:
                        self.history(src, steamid, created, row)
                except DATA_ERRORS as exc:
                    src.counts[table + "_invalid"] += 1
                    src.issues.add(f"{table}:" + (str(exc) if isinstance(exc, Invalid) else "invalid_data"))
        if src.number and not any(src.counts[k] for k in ("snapshots_eligible", "daily_observations_eligible", "history_eligible")):
            src.issues.add("no_eligible_records")

    def read(self, src, now):
        try:
            src.stamp = fingerprint(src.path)
            require(not src.number or src.stamp[:2] != self.sources[0].stamp[:2], "current_alias")
            src.sha256 = file_hash(src.path)
            with closing(readonly(src.path)) as db:
                columns = src.inspect_schema(db)
                if not src.number:
                    require(not src.issues, "incomplete_current_schema")
                    self.targets = current_targets(db, now)
                    require(self.targets, "no_active_targets")
                    self.out.executemany("INSERT INTO targets VALUES (?,?)", self.targets.items())
                if {"steam_targets", "subscriptions"} <= columns.keys():
                    self.consume(src, db, columns)
        except Invalid as exc:
            src.issues.add(str(exc))
        except (OSError, sqlite3.Error, *DATA_ERRORS) as exc:
            src.issues.add(type(exc).__name__)
        if not src.number:
            require(not src.issues, "current:" + "|".join(sorted(src.issues)))


def build(root, temp, expected_sources):
    paths = discover(root)
    sources = [Source(i, path) for i, path in enumerate([root / DB_NAME, *paths])]
    now = datetime.now(UTC).isoformat(timespec="microseconds")
    with closing(sqlite3.connect(temp)) as out, out:
        out.executescript(SCHEMA)
        out.executemany("INSERT INTO sources VALUES (?,?,?,NULL,NULL,'{}','[]')",
                        [(s.number, s.label, s.path.name) for s in sources])
        collector = Collector(out, sources)
        for src in sources:
            if src.number and src.path.parent.name.startswith("pre-deploy-") and not DEPLOY.fullmatch(src.label):
                src.issues.add("unexpected_deploy_name")
            collector.read(src, now)
        if expected_sources is not None and len(paths) != expected_sources:
            sources[0].issues.add("unexpected_source_count")
        # No target-only directory: a target must actually contribute additional evidence.
        out.execute("""DELETE FROM targets WHERE steamid NOT IN (
            SELECT steamid FROM snapshots UNION SELECT steamid FROM daily_observations
            UNION SELECT steamid FROM target_asset_history)""")
        require(discover(root) == paths, "source_list_changed")
        for src in sources:
            if src.stamp:
                require(fingerprint(src.path) == src.stamp, "source_changed")
            out.execute("UPDATE sources SET size_bytes=?,sha256=?,counts_json=?,issues_json=? WHERE source_id=?",
                        (src.stamp[2] if src.stamp else None, src.sha256, encode(src.counts).decode(),
                         encode(sorted(src.issues)).decode(), src.number))


def verify(path, expected=None):
    stamp = fingerprint(path)
    checksum = file_hash(path)
    require(not expected or checksum == expected, "archive_hash_mismatch")
    with closing(readonly(path)) as db:
        require(db.execute("PRAGMA user_version").fetchone()[0] == 1, "archive_version")
        require(db.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok", "archive_integrity")
        require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "archive_foreign_keys")
        sources = []
        for row in db.execute("SELECT * FROM sources ORDER BY source_id"):
            require(row["source_id"] == len(sources), "source_sequence")
            issues = json.loads(row["issues_json"])
            sources.append({"source_id": row["source_id"], "label": row["label"], "filename": row["filename"],
                            "size_bytes": row["size_bytes"],
                            "sha256": row["sha256"], "counts": json.loads(row["counts_json"]), "issues": issues,
                            "status": "blocked" if issues else "ok", "kept": Counter()})
        require(sources and sources[0]["label"] == ".", "no_current")
        totals = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("targets", "snapshots", "daily_observations", "target_asset_history")}
        for row in db.execute("SELECT * FROM snapshots"):
            items = ordered(unpack(row["items_zlib"]))
            count = sum(units(i["amount"]) for i in items)
            protected = sum(i["amount"] for i in items if i["is_trade_protected"])
            require(protected == row["protected_items"] and
                    count == (row["total_items"] if row["scope"] == "inventory" else protected), "snapshot_totals")
            sources[row["source_id"]]["kept"][row["scope"]] += 1
        for row in db.execute("SELECT * FROM daily_observations"):
            assets = ordered(unpack(row["assets_zlib"]))
            changes = unpack(row["changes_zlib"])
            require(sum(units(i["amount"]) for i in assets) == row["total_items"]
                    and isinstance(changes, list) and (row["comparable"] or not changes), "daily_totals")
            sources[row["source_id"]]["kept"]["daily_observations"] += 1
        for col in ("first_source_id", "last_source_id"):
            for key, count in db.execute(f"SELECT {col},count(*) FROM target_asset_history GROUP BY {col}"):
                sources[key]["kept"][col.replace("_source_id", "_seen")] = count
    require(fingerprint(path) == stamp, "archive_changed")
    blocked = [s["label"] for s in sources if s["issues"]]
    allowed = len(sources) > 1 and not blocked
    return {"version": 1, "verified": True, "sha256": checksum, "size_bytes": stamp[2], "totals": totals,
            "sources": sources, "blocked_sources": blocked, "cleanup_allowed": allowed,
            "issues": ["no_sources"] if len(sources) == 1 else []}


def extract(root, output, expected_sources=None):
    root, output = Path(root).absolute(), Path(output).absolute()
    require(not output.exists() and not output.is_symlink(), "output_exists")
    require(output.name not in {DB_NAME, GZIP_NAME, DB_NAME + "-wal", DB_NAME + "-shm", DB_NAME + "-journal"},
            "reserved_path")
    require(not any(output.resolve().is_relative_to(p.parent.resolve()) for p in discover(root)), "inside_backup")
    fd, name = tempfile.mkstemp(dir=output.parent, prefix=".inventory-history-", suffix=".tmp")
    os.close(fd)
    temp = Path(name)
    try:
        build(root, temp, expected_sources)
        report = verify(temp)
        os.link(temp, output)  # Atomic no-clobber publication, including against concurrent runs.
        return report
    finally:
        temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", "--state-dir", type=Path, default=Path("/var/lib/cs2-inventory"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="new archive in an existing directory outside backups")
    mode.add_argument("--verify", type=Path, help="offline archive verification only")
    parser.add_argument("--sha256", help="expected archive hash for --verify")
    parser.add_argument("--expect-sources", type=int, help="expected number of backups, including repairs")
    args = parser.parse_args(argv)
    try:
        require(not args.sha256 or args.verify, "sha256_requires_verify")
        require(args.expect_sources is None or args.output, "expect_sources_requires_output")
        result = verify(args.verify, args.sha256) if args.verify else extract(args.root, args.output, args.expect_sources)
    except (OSError, sqlite3.Error, *DATA_ERRORS) as exc:
        result = {"verified": False, "cleanup_allowed": False,
                  "issues": [str(exc) if isinstance(exc, Invalid) else type(exc).__name__]}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["cleanup_allowed"] else 2 if result["verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
