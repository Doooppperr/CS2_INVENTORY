from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import py_compile
import sqlite3
import tarfile
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import release_manifest
from scripts import storage_maintenance as sm


def link(target, path):
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


def unlink_dir_link(path):
    if os.name == "nt":
        path.rmdir()
    else:
        path.unlink()


def sha(number):
    return f"{number:040x}"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReleaseManifestTests(unittest.TestCase):
    @staticmethod
    def archive(commit, symlink=False):
        out = io.BytesIO()
        with tarfile.open(mode="w", fileobj=out, pax_headers={"comment": commit}) as archive:
            for name in ("requirements.txt", "src/cs2_inventory/app.py"):
                data = commit.encode()
                item = tarfile.TarInfo(name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
            if symlink:
                item = tarfile.TarInfo("link")
                item.type, item.linkname = tarfile.SYMTYPE, "outside"
                archive.addfile(item)
        return out.getvalue()

    def test_multiple_commits_output_only_releases_value(self):
        with patch.object(release_manifest.subprocess, "check_output", side_effect=lambda args: self.archive(args[-1])):
            with redirect_stdout(io.StringIO()) as out:
                release_manifest.main([sha(1), sha(2)])
        releases = json.loads(out.getvalue())
        self.assertEqual(set(releases), {sha(1), sha(2)})
        self.assertEqual(releases[sha(2)]["requirements.txt"], hashlib.sha256(sha(2).encode()).hexdigest())

    def test_wrong_commit_bad_id_or_archive_link_is_refused(self):
        with self.assertRaises(ValueError):
            release_manifest.file_hashes(".", "HEAD")
        for payload in (self.archive(sha(2)), self.archive(sha(1), symlink=True)):
            with patch.object(release_manifest.subprocess, "check_output", return_value=payload), self.assertRaises(ValueError):
                release_manifest.file_hashes(".", sha(1))


class StorageMaintenanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.base = root / "app"
        self.code = self.base / "releases"
        self.state = root / "state"
        self.code.mkdir(parents=True)
        self.state.mkdir()
        self.manifest = root / "extraction.json"
        self.approval = {"version": 1, "current": sha(3), "previous": sha(2), "backups": {}, "releases": {}}
        self.args = ["--base-dir", str(self.base), "--state-dir", str(self.state)]
        self.live = self.state / sm.DB
        self.live.write_bytes(b"live untouched")
        self.units = {name: (Path(__file__).resolve().parents[1] / "deploy" / name).read_bytes() for name in sm.UNITS}
        self.old = self.release(1)
        self.prev = self.release(2)
        self.current = self.release(3)
        link(self.current, self.base / "current")
        self.first = self.backup(1)
        self.second = self.backup(2)
        self.latest = self.backup(3)

    def release(self, number):
        folder = self.code / sha(number)
        files = {}
        for rel in sm.ROLLBACK_FILES:
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(self.units.get(path.name, b"# fixture"))
            files[rel] = digest(path)
        self.approval["releases"][folder.name] = files
        return folder

    def backup(self, number):
        folder = self.state / ("pre-deploy-" + sha(number))
        folder.mkdir()
        for name, payload in self.units.items():
            (folder / name).write_bytes(payload)
        path = folder / sm.DB
        with closing(sqlite3.connect(path)) as db, db:
            for table in sorted(sm.CORE_TABLES):
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO users VALUES (?)", (number,))
        os.utime(path, (1700000000 + number, 1700000000 + number))
        self.approval["backups"][folder.name] = {"sha256": digest(path), "history_extracted": True}
        return folder

    def compress(self, folder):
        source, archive = folder / sm.DB, folder / sm.GZ
        content = source.read_bytes()
        original = source.stat().st_mtime_ns
        archive.write_bytes(gzip.compress(content))
        os.utime(archive, ns=(original, original))
        meta = {"sha256": digest(source), "compressed_sha256": digest(archive), "original_size": len(content)}
        (folder / sm.META).write_text(json.dumps(meta), encoding="utf-8")
        self.approval["backups"][folder.name]["sha256"] = digest(archive)
        source.unlink()
        return archive

    def run_cli(self, *, apply=False, manifest=True, write=True, status=0):
        args = self.args.copy()
        if manifest:
            if write:
                self.manifest.write_text(json.dumps(self.approval), encoding="utf-8")
            args += ["--manifest", str(self.manifest)]
        if apply:
            args.append("--apply")
        with redirect_stdout(io.StringIO()) as out:
            rc = sm.main(args)
        report = json.loads(out.getvalue())
        self.assertEqual(status, rc, report)
        self.assertEqual(self.live.read_bytes(), b"live untouched")
        return report

    def assert_rollback(self):
        self.assertTrue((self.prev / "deploy/rollback.sh").is_file())
        self.assertEqual(self.current, (self.base / "current").resolve())
        for folder in (self.second, self.latest):
            self.assertEqual(set(os.listdir(folder)), sm.UNITS | {sm.DB})
            self.assertEqual(self.approval["backups"][folder.name]["sha256"], digest(folder / sm.DB))
            for name, content in self.units.items():
                self.assertEqual((folder / name).read_bytes(), content)

    def test_default_audit_no_mutations_then_apply_then_repeat(self):
        def snapshot():
            return {p: (p.stat().st_mtime_ns, digest(p) if p.is_file() else "") for root in (self.code, self.state) for p in root.rglob("*")}

        before = snapshot()
        audit = self.run_cli(manifest=False)
        self.assertEqual(audit["mode"], "dry-run")
        self.assertEqual(audit["planned_bytes"], 0)
        self.assertEqual(audit["recoverable_count"], 3)
        plan = self.run_cli()
        self.assertEqual(plan["entries"][self.first.name]["action"], "would_remove")
        self.assertGreater(plan["planned_bytes"], 0)
        self.assertEqual(snapshot(), before)
        done = self.run_cli(apply=True)
        self.assertEqual(plan["planned_bytes"], done["removed_bytes"])
        self.assertFalse(self.old.exists())
        self.assertFalse(self.first.exists())
        self.assert_rollback()
        self.assertEqual(self.run_cli(apply=True)["removed_bytes"], 0)

    def test_21_directories_19_databases_and_two_incomplete(self):
        for number in range(4, 20):
            self.backup(number)
        for number in (20, 21):
            (self.state / ("pre-deploy-" + sha(number))).mkdir()
        # Directory mtime and SHA sort order are deliberately misleading.
        for number, folder in ((50, self.latest), (49, self.second)):
            os.utime(folder / sm.DB, (1700000000 + number,) * 2)
        os.utime(self.first, (1800000000,) * 2)
        result = self.run_cli(apply=True)
        self.assertEqual((result["backup_count"], result["recoverable_count"]), (21, 19))
        self.assertEqual(result["database_count"], 19)
        self.assertEqual(len(list(self.state.glob("pre-deploy-*"))), 4)
        self.assertEqual(len(list(self.state.glob("pre-deploy-*/*.db"))), 2)
        self.assert_rollback()

    def test_production_layout_19_raw_nine_empty_wals_and_two_gz(self):
        for number in range(4, 22):
            folder = self.backup(number)
            if number <= 12:
                (folder / sm.WAL).touch()
                (folder / sm.SHM).write_bytes(bytes(32768))
            if number > 19:
                self.compress(folder)
        for number, folder in ((50, self.latest), (49, self.second)):
            os.utime(folder / sm.DB, (1700000000 + number,) * 2)
        report = self.run_cli()
        self.assertEqual(report["backup_count"], 21)
        self.assertEqual(report["database_count"], 19)
        self.assertEqual(report["gzip_count"], 2)
        self.assertEqual(report["rollback_ready_count"], 19)
        self.assertEqual(report["recoverable_count"], 21)
        self.assertEqual(sum(row.get("wal_bytes") == 0 for row in report["entries"].values()), 9)
        for number in (20, 21):
            folder = self.state / ("pre-deploy-" + sha(number))
            self.assertEqual(report["entries"][folder.name]["sha256"], digest(folder / sm.GZ))
        result = self.run_cli(apply=True)
        self.assertEqual(result["removed_bytes"], report["planned_bytes"])
        self.assertEqual(len(list(self.state.glob("pre-deploy-*"))), 2)
        self.assert_rollback()

    def test_nonempty_wal_and_isolated_shm_never_opened_as_immutable(self):
        (self.first / sm.WAL).write_bytes(b"unsafe")
        (self.first / sm.SHM).write_bytes(bytes(32768))
        orphan = self.backup(7)
        (orphan / sm.SHM).touch()
        with patch.object(sm, "validate_db", wraps=sm.validate_db) as check:
            result = self.run_cli(apply=True)
            self.assertEqual(check.call_count, 2)
        self.assertEqual(result["entries"][self.first.name]["reason"], "nonempty WAL")
        self.assertEqual((self.first / sm.WAL).read_bytes(), b"unsafe")
        self.assertTrue((orphan / sm.SHM).exists())

    def test_gzip_corruption_metadata_and_plaintext_digest_cannot_authorize_delete(self):
        original = digest(self.first / sm.DB)
        compressed = self.compress(self.first)
        self.approval["backups"][self.first.name]["sha256"] = original
        result = self.run_cli(apply=True)
        self.assertEqual(result["entries"][self.first.name]["reason"], "extraction digest mismatch")
        self.approval["backups"][self.first.name]["sha256"] = digest(compressed)
        (self.first / sm.META).write_text('{"sha256":"wrong"}', encoding="utf-8")
        result = self.run_cli(apply=True)
        self.assertEqual(result["recoverable_count"], 2)
        (self.first / sm.META).write_text(json.dumps({"sha256": original}), encoding="utf-8")
        payload = bytearray(compressed.read_bytes())
        payload[-8] ^= 1
        compressed.write_bytes(payload)
        self.approval["backups"][self.first.name]["sha256"] = digest(compressed)
        result = self.run_cli(apply=True)
        self.assertEqual(result["recoverable_count"], 2)
        self.assertTrue(compressed.exists())

    def test_compressed_backup_cannot_replace_two_direct_rollback_copies(self):
        self.compress(self.latest)
        self.run_cli(apply=True, status=1)
        self.compress(self.second)
        result = self.run_cli(apply=True, status=1)
        self.assertEqual(result["rollback_ready_count"], 1)
        self.assertTrue(self.first.exists())
        self.assertTrue(self.old.exists())

    def test_six_to_eight_unit_transition_and_incomplete_extra_pair(self):
        extra = {name: (Path(__file__).resolve().parents[1] / "deploy" / name).read_bytes() for name in sm.EXTRA_UNITS}
        for name, payload in extra.items():
            (self.current / "deploy" / name).write_bytes(payload)
        (self.first / next(iter(extra))).write_bytes(next(iter(extra.values())))
        result = self.run_cli(apply=True)
        self.assertEqual(result["entries"][self.first.name]["action"], "skip")
        for name, payload in extra.items():
            (self.prev / "deploy" / name).write_bytes(payload)
        self.run_cli(apply=True, status=1)
        for folder in (self.latest, self.first):
            for name, payload in extra.items():
                (folder / name).write_bytes(payload)
        result = self.run_cli(apply=True)
        self.assertEqual(result["entries"][self.latest.name]["unit_count"], 8)
        self.assertEqual(result["entries"][self.second.name]["unit_count"], 6)
        self.assertFalse(self.first.exists())

    def test_manifest_required_no_abbreviated_apply(self):
        for args in (["--apply"], ["--app"], ["--apply", "--dry-run"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                sm.main(self.args + args)
            self.assertEqual(error.exception.code, 2)
        self.assertTrue(self.first.is_dir())

    def test_each_database_requires_its_own_exact_extraction_record(self):
        item = self.approval["backups"].pop(self.first.name)
        self.approval.pop("releases")
        for entry in (None, {**item, "history_extracted": False}, {**item, "sha256": "a" * 64}):
            if entry:
                self.approval["backups"][self.first.name] = entry
            report = self.run_cli(apply=True)
            self.assertEqual(report["removed_bytes"], 0)
            self.assertTrue((self.first / sm.DB).exists())
            self.assertTrue(self.old.is_dir())

    def test_reject_stale_or_malformed_manifest_and_path_traversal(self):
        raw = json.dumps(self.approval)
        for text in (
            "{", raw.replace("true", "1"), raw.replace("true", '"true"'),
            raw.replace(sha(3), sha(9)), raw.replace('"version": 1', '"version": 1, "version": 1'),
            raw.replace("requirements.txt", "../requirements.txt"),
        ):
            with self.subTest(prefix=text[:45]):
                self.manifest.write_text(text, encoding="utf-8")
                self.run_cli(write=False, apply=True, status=1)
                self.assertTrue(self.old.is_dir())
                self.assertTrue(self.first.is_dir())

    def test_corrupt_or_foreign_db_never_counts_even_with_matching_digest(self):
        path = self.second / sm.DB
        for payload in (b"SQLite format 3", b""):
            path.write_bytes(payload)
            self.approval["backups"][self.second.name]["sha256"] = digest(path)
            result = self.run_cli(apply=True)
            self.assertEqual(result["recoverable_count"], 2)
            self.assertTrue(self.second.exists())
            self.assertTrue(self.first.exists())

    def test_foreign_key_violations_not_removed(self):
        path = self.first / sm.DB
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("CREATE TABLE bad(id REFERENCES users(id)); INSERT INTO bad VALUES(42);")
        self.approval["backups"][self.first.name]["sha256"] = digest(path)
        result = self.run_cli(apply=True)
        self.assertEqual(result["entries"][self.first.name]["reason"], "foreign_key_check failed")
        self.assertTrue(path.is_file())

    def test_unsafe_units_missing_rollback_and_only_one_backup_block_all_removals(self):
        unit = "cs2-inventory-web.service"
        path = self.latest / unit
        path.write_text("[Unit]\n[Service]\nExecStart=/unexpected", encoding="utf-8")
        self.run_cli(apply=True, status=1)
        path.write_bytes(self.units[unit] + b"\n# differs from previous\n")
        report = self.run_cli(apply=True, status=1)
        self.assertIn("previous release units differ from current rollback backup", report["blockers"])
        path.write_bytes(self.units[unit])
        (self.prev / "deploy/rollback.sh").unlink()
        self.run_cli(apply=True, status=1)
        (self.prev / "deploy/rollback.sh").write_bytes(b"# fixture")
        (self.second / unit).unlink()
        (self.first / unit).write_bytes(b"")
        report = self.run_cli(apply=True, status=1)
        self.assertEqual(report["recoverable_count"], 1)
        self.assertTrue(self.old.exists())
        self.assertTrue(self.first.exists())

    def test_unknown_entries_links_sidecars_and_hardlinks_untouched(self):
        outsider = self.state / "other"
        outsider.mkdir()
        marker = outsider / "secret"
        marker.write_bytes(b"keep")
        link(outsider, self.old / "assets")
        link(outsider, self.state / ("pre-deploy-" + sha(88)))
        link(outsider, self.code / sha(99))
        extra = self.backup(5)
        (extra / (sm.DB + "-wal")).write_bytes(b"sidecar")
        linked = self.backup(6)
        (linked / sm.DB).unlink()
        os.link(self.live, linked / sm.DB)
        (self.first / "unrecognized").write_bytes(b"keep")
        unrelated = self.code / "invalid-sha"
        unrelated.mkdir()
        (self.state / "pre-deploy-abc").mkdir()
        with patch.object(sm, "validate_db", wraps=sm.validate_db) as check:
            result = self.run_cli(apply=True)
            self.assertEqual(check.call_count, 2)
        self.assertEqual(result["removed_bytes"], 0)
        self.assertEqual(marker.read_bytes(), b"keep")
        self.assertTrue((self.old / "assets").exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue((self.state / "pre-deploy-abc").is_dir())
        self.assertEqual(self.live.stat().st_nlink, 2)
        self.assert_rollback()

    def test_archive_mismatch_unknown_file_and_known_bytecode(self):
        module = self.old / "src/cs2_inventory/app.py"
        original = module.read_bytes()
        module.write_bytes(b"changed")
        self.run_cli(apply=True)
        self.assertTrue(self.old.exists())
        module.write_bytes(original)
        extra = self.old / "notes.txt"
        extra.touch()
        self.run_cli(apply=True)
        self.assertTrue(extra.exists())
        extra.unlink()
        cache = Path(py_compile.compile(str(module), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP))
        payload = cache.read_bytes()
        cache.write_bytes(payload[:12] + bytes(4) + payload[16:])
        self.run_cli(apply=True)
        self.assertTrue(cache.exists())
        cache.write_bytes(payload)
        self.run_cli(apply=True)
        self.assertFalse(self.old.exists())

    def test_allowlisted_release_subdirectory_replaced_with_link(self):
        deployed = self.old / "src"
        external = self.base.parent / "external"
        deployed.rename(external)
        link(external, deployed)
        self.run_cli(apply=True)
        self.assertTrue((external / "cs2_inventory/app.py").is_file())
        self.assertTrue(self.old.exists())
        self.assert_rollback()

    def test_tied_timestamps_and_current_backup_outside_newest_two_are_retained(self):
        self.backup(4)
        self.backup(5)
        os.utime(self.second / sm.DB, (1700000004,) * 2)
        self.run_cli(apply=True)
        self.assertFalse(self.first.exists())
        self.assertEqual(len(list(self.state.glob("pre-deploy-*"))), 4)
        self.assert_rollback()

    def test_symlinked_root_and_external_current_are_refused(self):
        alias = self.base.parent / "alias"
        link(self.state, alias)
        self.args[-1] = str(alias)
        self.run_cli(apply=True, status=1)
        self.args[-1] = str(self.state)
        unlink_dir_link(self.base / "current")
        link(self.state, self.base / "current")
        self.run_cli(apply=True, status=1)
        self.assertTrue(self.first.is_dir())
        self.assertTrue(self.old.is_dir())

    def test_mount_filter_rejects_bind_mounts_inside_managed_entries(self):
        from pathlib import PurePosixPath

        releases, state = PurePosixPath("/app/releases"), PurePosixPath("/var/app data")
        for mount in (f"{releases}/{sha(1)}/src", f"/var/app\\040data/{self.first.name}/{sm.DB}"):
            line = f"10 1 8:1 / {mount} rw - ext4 /dev/test rw\n"
            with patch.object(sm.os, "name", "posix"), patch.object(sm, "Path", PurePosixPath), patch(
                "builtins.open", return_value=io.StringIO(line)
            ), self.assertRaisesRegex(sm.Unsafe, "mount inside managed entry"):
                sm.check_mounts(releases, state)

    def test_deployment_or_manifest_change_before_delete_aborts(self):
        original = sm.load_manifest
        for event in ("switch", "new", "stale", "replace"):
            count = 0

            def alter(path):
                nonlocal count
                count += 1
                if count == 2:
                    if event == "switch":
                        link(self.prev, self.base / "current.next")
                    elif event == "new":
                        (self.code / sha(98)).mkdir()
                    elif event == "stale":
                        self.manifest.write_text("{}", encoding="utf-8")
                    else:
                        (self.first / sm.DB).write_bytes(b"replaced")
                return original(path)

            with self.subTest(event=event), patch.object(sm, "load_manifest", side_effect=alter):
                self.run_cli(apply=True, status=1)
                self.assertTrue(self.first.exists())
                self.assertTrue(self.old.exists())
            if event == "switch":
                unlink_dir_link(self.base / "current.next")
            elif event == "new":
                (self.code / sha(98)).rmdir()

    @unittest.skipUnless(os.name == "posix", "Linux flock")
    def test_busy_deployment_lock_blocks_apply(self):
        import fcntl

        fd = os.open(self.code, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.run_cli(apply=True, status=1)
            self.assertTrue(self.first.is_dir())
        finally:
            os.close(fd)
