#!/usr/bin/env python3
"""Emit the releases value of a storage-maintenance manifest from trusted commits."""

import argparse
import hashlib
import io
import json
import re
import subprocess
import sys
import tarfile
from pathlib import Path


def file_hashes(repo, sha):
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError(f"expected full lowercase commit SHA: {sha!r}")
    archive = subprocess.check_output(["git", "-C", str(repo), "archive", "--format=tar", sha])
    result = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
        if tar.pax_headers.get("comment") != sha:
            raise ValueError(f"{sha} is not the archived commit")
        for entry in tar:
            name = entry.name
            if {"", ".", ".."}.intersection(name.split("/")) or "\\" in name or ":" in name:
                raise ValueError(f"unsafe archive path in {sha}: {name!r}")
            if entry.isdir():
                continue
            if not entry.isfile() or name in result:
                raise ValueError(f"non-regular or duplicate entry in {sha}: {name!r}")
            with tar.extractfile(entry) as stream:
                result[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if not {"requirements.txt", "src/cs2_inventory/app.py"} <= result.keys():
        raise ValueError(f"not a CS2 Inventory release: {sha}")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1], help="trusted Git repository")
    parser.add_argument("commits", metavar="SHA", nargs="+", help="one or more 40-character commit IDs")
    args = parser.parse_args(argv)
    try:
        releases = {sha: file_hashes(args.repo, sha) for sha in dict.fromkeys(args.commits)}
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(json.dumps(releases, sort_keys=True))


if __name__ == "__main__":
    sys.exit(main())
