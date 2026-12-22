"""Publish only aggregate backup counts to the application, without backup access."""

import json
import os
import re
import stat
import tempfile
from pathlib import Path


def publish(state: Path) -> None:
    sizes = []
    for folder in state.glob("pre-deploy-*"):
        if not re.fullmatch("pre-deploy-[0-9a-f]{40}", folder.name):
            continue
        if folder.is_symlink() or not folder.is_dir():
            continue
        for name in ("cs2_inventory.db", "cs2_inventory.db.gz"):
            try:
                info = (folder / name).lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                sizes.append(info.st_size)
                break
    with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as stream:
        json.dump({"backups": len(sizes), "backup_bytes": sum(sizes)}, stream)
        os.fchmod(stream.fileno(), 0o644)
    os.replace(stream.name, state / "storage-summary.json")


if __name__ == "__main__":
    publish(Path("/var/lib/cs2-inventory"))
