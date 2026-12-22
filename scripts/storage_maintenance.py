#!/usr/bin/env python3
"""Inspect CS2 releases and pre-deploy backups. Mutate only reviewed, intact trees."""

from __future__ import annotations

import argparse
import configparser
import gzip
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import stat
import sys
import zlib
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

SHA = re.compile("[0-9a-f]{40}")
BACKUP = re.compile("pre-deploy-[0-9a-f]{40}")
DIGEST = re.compile("[0-9a-f]{64}")
DB = "cs2_inventory.db"
WAL, SHM = DB + "-wal", DB + "-shm"
GZ, META = DB + ".gz", DB + ".gz.meta.json"
MAX_GZIP_DB = 512 << 20
EXTRA_UNITS = {"cs2-inventory-extra-scan.service", "cs2-inventory-extra-scan.timer"}
UNITS = {
    "cs2-inventory-" + suffix
    for suffix in ("web.service", "worker.service", "schedule.service", "schedule.timer", "cleanup.service", "cleanup.timer")
}
ROLLBACK_FILES = {
    "requirements.txt", "deploy/rollback.sh", "src/cs2_inventory/app.py",
    "src/cs2_inventory/cli.py", "src/cs2_inventory/worker.py",
    *("deploy/" + name for name in UNITS),
}
CORE_TABLES = {"users", "steam_targets", "subscriptions", "snapshots", "snapshot_items"}
READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class Unsafe(Exception):
    """A precondition for safe inspection or removal failed."""


def require(condition, message):
    if not condition:
        raise Unsafe(message)


class Stamp(NamedTuple):
    device: int
    inode: int
    mode: int
    size: int
    mtime_ns: int
    change_ns: int | None


def stamp(info):
    # Windows 3.12 lstat and fstat disagree about whether ctime means birth or change.
    change = info.st_ctime_ns if os.name != "nt" else None
    return Stamp(info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, change)


def checked(path, *, directory=False, device=None):
    info = path.lstat()
    if directory:
        ok = stat.S_ISDIR(info.st_mode) and (os.name != "nt" or not path.is_junction())
    else:
        ok = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    require(ok and (device is None or device == info.st_dev), f"unsafe type, link or device: {path.name}")
    return info


def check_ancestors(path):
    require(path.is_absolute() and ".." not in path.parts, f"expected absolute path without '..': {path}")
    for parent in reversed(path.parents):
        checked(parent, directory=True)


@contextmanager
def pinned(path, expected, *, lock=False):
    """Pin each Linux parent during traversal, including unlink and rmdir."""
    require(stamp(checked(path, directory=True)) == expected, f"directory changed: {path.name}")
    if os.name == "nt":  # Portable local fixtures. Production uses Linux directory descriptors.
        yield path
        return
    import fcntl

    fd = os.open(path, READ_FLAGS | os.O_DIRECTORY)
    try:
        require(stamp(os.fstat(fd)) == expected, f"directory replaced: {path.name}")
        if lock:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


@contextmanager
def reader(path, expected):
    with os.fdopen(os.open(path, READ_FLAGS | getattr(os, "O_BINARY", 0)), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(info.st_nlink == 1 and stamp(info) == expected, f"file replaced: {path.name}")
        yield stream
        require(stamp(os.fstat(stream.fileno())) == expected, f"file changed: {path.name}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate manifest key")
        result[key] = value
    return result


def load_manifest(path):
    if path is None:
        return {"backups": {}, "releases": {}}
    check_ancestors(path)
    info = checked(path)
    require(info.st_size <= 16 * 1024 * 1024, "manifest too large")
    if os.name != "nt":
        require(info.st_uid in (0, os.geteuid()) and not info.st_mode & 0o022, "unsafe manifest owner or mode")
    with reader(path, stamp(info)) as stream:
        data = json.load(stream, object_pairs_hook=unique_keys)
    require(isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1, "expected manifest version 1")
    for key in ("current", "previous"):
        require(isinstance(data.get(key), str) and SHA.fullmatch(data[key]), f"invalid manifest {key}")
    require(data["current"] != data["previous"], "current and previous must differ")
    data.setdefault("releases", {})
    require(isinstance(data.get("backups"), dict) and isinstance(data["releases"], dict), "invalid manifest sections")
    for name, entry in data["backups"].items():
        require(BACKUP.fullmatch(name) and isinstance(entry, dict), "invalid backup record")
        require(isinstance(entry.get("sha256"), str) and DIGEST.fullmatch(entry["sha256"]), f"invalid sha256: {name}")
        require(type(entry.get("history_extracted")) is bool, f"invalid history_extracted: {name}")
    for name, files in data["releases"].items():
        require(SHA.fullmatch(name) and isinstance(files, dict), "invalid release record")
        require({"requirements.txt", "src/cs2_inventory/app.py"} <= files.keys(), f"missing release markers: {name}")
        for rel, digest in files.items():
            require(not {"", ".", ".."}.intersection(rel.split("/")) and "\\" not in rel and ":" not in rel, "invalid archive path")
            require(isinstance(digest, str) and DIGEST.fullmatch(digest), f"invalid file digest: {name}")
    return data


def current_sha(base, releases):
    for suffix in ("next", "rollback"):
        require(not os.path.lexists(base / ("current." + suffix)), "release switch in progress")
    raw = os.readlink(base / "current")
    if os.name == "nt":
        raw = raw.removeprefix("\\\\?\\")
    target = Path(raw)
    if not target.is_absolute():
        target = base / target
    require(target.parent == releases and SHA.fullmatch(target.name), "current must point directly to releases/<sha>")
    checked(target, directory=True)
    return target.name


def check_db(db):
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA temp_store=MEMORY")
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    require(CORE_TABLES <= tables, "missing inventory tables")
    require(db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",), "integrity_check failed")
    require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "foreign_key_check failed")


def validate_db(stream, path):
    # Never open the application database or create WAL/SHM/journal files.
    source = path if os.name == "nt" else Path(f"/proc/self/fd/{stream.fileno()}")
    uri = source.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
        check_db(db)


def validate_gzip(stream, record):
    """Check the full gzip stream in RAM without leaving a plaintext copy."""
    require(hasattr(sqlite3.Connection, "deserialize"), "SQLite deserialize unavailable")
    stream.seek(-4, os.SEEK_END)
    size = int.from_bytes(stream.read(4), "little")
    require(100 <= size <= MAX_GZIP_DB, "gzip size outside allowed range")
    stream.seek(0)
    image = bytearray()
    with gzip.GzipFile(fileobj=stream, mode="rb") as source:
        while chunk := source.read(1 << 20):
            require(len(image) + len(chunk) <= size, "unexpected gzip payload")
            image.extend(chunk)
    require(len(image) == size and image[:16] == b"SQLite format 3\0", "invalid SQLite gzip")
    record.update(uncompressed_sha256=hashlib.sha256(image).hexdigest(), uncompressed_bytes=size)
    # deserialize requires rollback-journal format. There are no sidecars in this layout.
    if image[18:20] == b"\x02\x02":
        image[18:20] = b"\x01\x01"
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(image)
        del image
        check_db(db)
    stream.seek(0)


def validate_meta(stream, record, compressed_hash):
    raw = stream.read(1024 * 1024 + 1)
    require(len(raw) <= 1024 * 1024, "oversized gzip metadata")
    meta = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(meta, dict) and meta, "invalid gzip metadata")
    for key, value in meta.items():
        if key in ("gzip_sha256", "gz_sha256", "compressed_sha256"):
            require(value == compressed_hash, "gzip metadata digest mismatch")
        elif key in ("db_sha256", "source_sha256", "original_sha256", "uncompressed_sha256"):
            require(value == record["uncompressed_sha256"], "database metadata digest mismatch")
        elif key == "sha256":
            require(value in (compressed_hash, record["uncompressed_sha256"]), "metadata digest mismatch")
        elif key in ("original_size", "uncompressed_size", "original_bytes", "uncompressed_bytes"):
            require(value == record["uncompressed_bytes"], "metadata size mismatch")
    stream.seek(0)


def validate_unit(stream, name):
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.optionxform = str
    content = stream.read(256 * 1024 + 1)
    require(len(content) <= 256 * 1024, f"oversized unit: {name}")
    config.read_string(content.decode("utf-8"))
    if name.endswith(".timer"):
        ok = config.get("Timer", "Unit", fallback="") == name[:-6] + ".service" and any(
            key.startswith("On") and value for key, value in config["Timer"].items()
        )
    else:
        program = {
            "cs2-inventory-web.service": "cs2_inventory.app",
            "cs2-inventory-worker.service": "cs2_inventory.worker",
            "cs2-inventory-schedule.service": "cs2_inventory.cli enqueue-daily",
            "cs2-inventory-cleanup.service": "cs2_inventory.cli cleanup-accounts",
            "cs2-inventory-extra-scan.service": "cs2_inventory.cli extra-scan",
        }[name]
        ok = program in config.get("Service", "ExecStart", fallback="")
    require(ok and config.has_section("Unit"), f"invalid unit: {name}")


@dataclass
class Tree:
    name: str
    dirs: dict[str, Stamp] = field(default_factory=dict)
    files: dict[str, Stamp] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)

    @property
    def size(self):
        return sum(info.size for info in self.files.values())


def check_cache(rel, tree, stream):
    """Check cache tag, bytecode magic, timestamp and size against a verified source."""
    path = Path(rel)
    message = f"unrecognized cache: {rel}"
    try:
        source = Path(importlib.util.source_from_cache(rel)).as_posix()
    except ValueError as exc:
        raise Unsafe(message) from exc
    require(path.parent.name == "__pycache__" and source in tree.hashes, message)
    require(rel == Path(importlib.util.cache_from_source(source, optimization="")).as_posix(), message)
    info = tree.files[source]
    header = stream.read(16)
    require(len(header) == 16 and header[:8] == importlib.util.MAGIC_NUMBER + bytes(4), message)
    require(int.from_bytes(header[8:12], "little") == info.mtime_ns // 10**9, message)
    require(int.from_bytes(header[12:], "little") == info.size and stream.read(1) in (b"c", b"\xe3"), message)


def backup_layout(folder, device, record):
    actual = set(os.listdir(folder))
    for filename in (DB, GZ):
        if filename in actual:
            checked(folder / filename, device=device)
            record["database_present" if filename == DB else "gzip_present"] = True
    expected = UNITS.copy()
    if actual & EXTRA_UNITS:
        expected.update(EXTRA_UNITS)
    if GZ in actual:
        expected.update((GZ, META))
        record["filename"] = GZ
    else:
        record["filename"] = DB
        expected.add(DB)
        if WAL in actual:
            wal = checked(folder / WAL, device=device)
            record["wal_bytes"] = wal.st_size
            require(wal.st_size == 0, "nonempty WAL")
            expected.add(WAL)
            if SHM in actual:
                checked(folder / SHM, device=device)
                expected.add(SHM)
    require(expected <= actual, "incomplete backup")
    require(expected == actual, "unexpected backup entries")
    record["unit_count"] = len(actual & (UNITS | EXTRA_UNITS))
    return expected


def inspect(root, name, expected=None, *, backup_record=None, required_only=False):
    """Compare an exact file inventory, or just the entry points of a protected release."""
    tree = Tree(name)
    device = root.stat().st_dev
    backup = backup_record is not None

    def visit(parent, prefix):
        nonlocal expected
        info = checked(parent, directory=True, device=device)
        tree.dirs[prefix] = stamp(info)
        with pinned(parent, stamp(info)) as folder:
            if backup:
                expected = backup_layout(folder, device, backup_record)
            if required_only and prefix == "deploy/" and EXTRA_UNITS.intersection(os.listdir(folder)):
                expected = expected | {"deploy/" + unit for unit in EXTRA_UNITS}
            children = {key[len(prefix):].split("/")[0] for key in expected if key.startswith(prefix)}
            if not required_only and not backup:
                actual = set(os.listdir(folder))
                require(children <= actual, f"incomplete directory: {prefix or name}")
                children = actual
            # Validate the sources before comparing any derived bytecode.
            for child in sorted(children, key=lambda key: (key == "__pycache__", key)):
                path, rel = folder / child, prefix + child
                if rel not in expected and (
                    any(key.startswith(rel + "/") for key in expected)
                    or (child == "__pycache__" and any(
                        key.startswith(prefix) and "/" not in key[len(prefix):] and key.endswith(".py") for key in expected
                    ))
                ):
                    visit(path, rel + "/")
                    continue
                require(rel in expected or prefix.endswith("__pycache__/") and child.endswith(".pyc"), f"unexpected file: {rel}")
                file_info = checked(path, device=device)
                tree.files[rel] = stamp(file_info)
                with reader(path, stamp(file_info)) as stream:
                    if rel not in expected:
                        check_cache(rel, tree, stream)
                        stream.seek(0)
                    if backup and child == DB:
                        validate_db(stream, path)
                    elif backup and child == GZ:
                        validate_gzip(stream, backup_record)
                    elif backup and child == META:
                        validate_meta(stream, backup_record, tree.hashes[GZ])
                    elif backup and child == WAL:
                        require(file_info.st_size == 0, "WAL changed during inspection")
                    elif child in (UNITS | EXTRA_UNITS) and (backup or required_only):
                        validate_unit(stream, child)
                        stream.seek(0)
                    if required_only:
                        require(file_info.st_size > 0, f"empty rollback file: {rel}")
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if isinstance(expected, dict) and rel in expected:
                        require(expected[rel] == digest, f"archive digest mismatch: {rel}")
                    tree.hashes[rel] = digest
            if backup and WAL in expected:
                require(stamp(checked(folder / WAL)) == tree.files[WAL], "WAL changed during inspection")
            require(stamp(folder.stat()) == stamp(info), f"directory changed: {name}")

    visit(root / name, "")
    return tree


def replay(root, tree, *, remove=False):
    """Recheck pinned identities. Only ever unlink reviewed leaves, then rmdir."""
    def visit(path, prefix):
        with pinned(path, tree.dirs[prefix]) as folder:
            files = [rel for rel in tree.files if rel.rpartition("/")[0] == prefix.rstrip("/")]
            dirs = [rel for rel in tree.dirs if rel and rel[:-1].rpartition("/")[0] == prefix.rstrip("/")]
            if remove:
                allowed = {rel[len(prefix):].rstrip("/") for rel in files + dirs}
                require(set(os.listdir(folder)) == allowed, f"inventory changed: {tree.name}")
            for sub in dirs:
                visit(folder / sub[len(prefix):-1], sub)
            # Leave the DB intact as long as possible if an unlink fails.
            for rel in sorted(files, key=lambda name: name in (DB, GZ)):
                item = folder / rel[len(prefix):]
                require(stamp(checked(item)) == tree.files[rel], f"file changed: {rel}")
                if remove:
                    item.unlink()
            if remove:
                require(stamp(checked(path, directory=True))[:2] == tree.dirs[prefix][:2], "directory replaced")
                path.rmdir()

    visit(root / tree.name, "")


def inventory(root, pattern):
    return {name for name in os.listdir(root) if pattern.fullmatch(name)}


def check_mounts(releases, state):
    # Bind mounts can share st_dev with their parents, even for a single database file.
    if os.name == "nt":
        return
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
        for line in mounts:
            fields = line.split()
            require(len(fields) > 5, "invalid mount information")
            mount = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4]))
            for root, pattern in ((releases, SHA), (state, BACKUP)):
                if mount.is_relative_to(root):
                    parts = mount.relative_to(root).parts
                    require(not parts or not pattern.fullmatch(parts[0]), "mount inside managed entry")


def maintain(args, report):
    base, state = args.base_dir, args.state_dir
    releases = base / "releases"
    for root in (releases, state):
        check_ancestors(root)
        checked(root, directory=True)
    require(not base.is_relative_to(state) and not state.is_relative_to(base), "roots overlap")
    check_mounts(releases, state)
    if args.manifest:
        require(not any(args.manifest.is_relative_to(root) for root in (base, state)), "store manifest outside managed roots")
    manifest = load_manifest(args.manifest)
    current = current_sha(base, releases)
    previous = manifest.get("previous")
    require(manifest.get("current", current) == current, "manifest current does not match live current")
    report.update(current=current, previous=previous)
    releases_id = stamp(releases.lstat())
    state_id = stamp(state.lstat())
    with pinned(releases, releases_id, lock=True) as code, pinned(state, state_id) as data:
        code_names = inventory(code, SHA)
        backup_names = inventory(data, BACKUP)
        report.update(release_count=len(code_names), backup_count=len(backup_names))
        protected = []
        candidates = []
        valid = {}
        problems = report["blockers"]
        records = report["entries"]
        for name in sorted(backup_names):
            record = records[name] = {"action": "skip"}
            try:
                tree = inspect(data, name, backup_record=record)
            except (Unsafe, OSError, sqlite3.Error, ValueError, configparser.Error, EOFError, zlib.error) as exc:
                record["reason"] = str(exc) if isinstance(exc, Unsafe) else type(exc).__name__
                continue
            valid[name] = tree
            filename = record["filename"]
            record.update(bytes=tree.size, sha256=tree.hashes[filename], mtime_ns=tree.files[filename].mtime_ns)
        report["database_count"] = sum(record.get("database_present", False) for record in records.values())
        report["gzip_count"] = sum(record.get("gzip_present", False) for record in records.values())
        report["recoverable_count"] = len(valid)
        raw = {name for name in valid if records[name]["filename"] == DB}
        report["rollback_ready_count"] = len(raw)
        times = sorted((records[name]["mtime_ns"] for name in raw), reverse=True)
        if len(times) < 2:
            problems.append("fewer than two recoverable uncompressed backups")
        current_backup = "pre-deploy-" + current
        if current_backup not in raw:
            problems.append("current rollback backup is not recoverable")
        for name, tree in valid.items():
            record = records[name]
            approval = manifest["backups"].get(name)
            if name == current_backup or len(times) < 2 or record["mtime_ns"] >= times[1]:
                protected.append((data, tree))
                record.update(action="keep", reason="rollback" if name == current_backup else "recent")
            elif not approval or not approval["history_extracted"]:
                record["reason"] = "history not confirmed"
            elif approval["sha256"] != record["sha256"]:
                record["reason"] = "extraction digest mismatch"
            else:
                candidates.append((data, tree))
        for name in sorted(code_names):
            record = records[name] = {"action": "skip"}
            if name in (current, previous):
                try:
                    tree = inspect(code, name, ROLLBACK_FILES, required_only=True)
                except (Unsafe, OSError, UnicodeError, configparser.Error) as exc:
                    record["reason"] = str(exc) if isinstance(exc, Unsafe) else type(exc).__name__
                    problems.append(f"rollback release incomplete: {name}")
                    continue
                if name == previous and current_backup in valid:
                    if any(tree.hashes.get("deploy/" + unit) != valid[current_backup].hashes.get(unit) for unit in UNITS | EXTRA_UNITS):
                        problems.append("previous release units differ from current rollback backup")
                protected.append((code, tree))
                record.update(action="keep", reason="current" if name == current else "previous")
            elif name in manifest["releases"]:
                try:
                    tree = inspect(code, name, manifest["releases"][name])
                except (Unsafe, OSError) as exc:
                    record["reason"] = str(exc)
                    continue
                record.update(bytes=tree.size)
                candidates.append((code, tree))
            else:
                record["reason"] = "no archive inventory"
        if previous and previous not in code_names:
            problems.append("previous release missing")
        if current not in code_names:
            problems.append("current release missing")
        for _, tree in candidates:
            records[tree.name].update(action="blocked" if problems else "would_remove")
        report["planned_bytes"] = 0 if problems else sum(tree.size for _, tree in candidates)
        if problems or not args.apply:
            return

        def guard():
            check_mounts(releases, state)
            require(load_manifest(args.manifest) == manifest, "manifest changed")
            for path, handle, identity in ((releases, code, releases_id), (state, data, state_id)):
                check_ancestors(path)
                require(stamp(checked(path, directory=True))[:2] == identity[:2], "root replaced")
                require(inventory(handle, SHA if path == releases else BACKUP) == (
                    code_names if path == releases else backup_names
                ), "deployment inventory changed")
            for root, saved in protected:
                replay(root, saved)
            require(current_sha(base, releases) == current, "current changed")

        # Fail before mutating any directory if the snapshot is already stale.
        for root, tree in candidates:
            replay(root, tree)
        for root, tree in candidates:
            guard()
            replay(root, tree)
            records[tree.name]["action"] = "removal_started"
            replay(root, tree, remove=True)
            (code_names if root == code else backup_names).remove(tree.name)
            records[tree.name]["action"] = "removed"
            report["removed_bytes"] += tree.size
        guard()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base-dir", type=Path, default=Path("/opt/cs2-inventory"))
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/cs2-inventory"))
    parser.add_argument("--manifest", type=Path, help="absolute path to trusted extraction and release manifest v1")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="remove verified historical entries approved by --manifest")
    mode.add_argument("--dry-run", action="store_true", help="audit only (default)")
    args = parser.parse_args(argv)
    if args.apply and not args.manifest:
        parser.error("--apply requires --manifest")
    report = {
        "started_utc": datetime.now(UTC).isoformat(), "mode": "apply" if args.apply else "dry-run",
        "base_dir": str(args.base_dir), "state_dir": str(args.state_dir),
        "entries": {}, "removed_bytes": 0, "blockers": [],
    }
    try:
        maintain(args, report)
    except (OSError, Unsafe, ValueError, RecursionError) as exc:
        report["blockers"].append(str(exc))
    report["finished_utc"] = datetime.now(UTC).isoformat()
    print(json.dumps(report, sort_keys=True))
    return int(bool(report["blockers"]))


if __name__ == "__main__":
    sys.exit(main())
