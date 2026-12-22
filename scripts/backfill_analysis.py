"""回填已验证的库存记录。历史输入目录来自本机备份，处理时不调用扫描 API。"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from cs2_inventory.analysis import backfill_analysis, import_history
from cs2_inventory.app import create_app


def archive_files(state: Path):
    for folder in state.glob("pre-deploy-*"):
        if folder.is_symlink() or not re.fullmatch(r"pre-deploy-[0-9a-f]{40}", folder.name):
            continue
        for name in ("cs2_inventory.db", "cs2_inventory.db.gz"):
            path = folder / name
            if path.is_file() and not path.is_symlink():
                yield path
    for name in ("completeness-fix-20261020/before-probe.db", "scan-recovery-20261019/before-scans.db"):
        path = state / name
        if path.is_file() and not path.is_symlink() and not path.parent.is_symlink():
            yield path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", type=Path)
    args = parser.parse_args()
    with create_app().app_context():
        if args.history:
            sources = sorted(archive_files(args.history), key=lambda p: (p.stat().st_mtime, str(p)))
            for path in sources:
                with TemporaryDirectory() as tmp:
                    # SQLite 读取 WAL 模式的历史库时可能创建共享内存文件，在临时副本上读取。
                    if any(Path(str(path) + suffix).is_file() and Path(str(path) + suffix).stat().st_size
                           for suffix in ("-wal", "-journal")):
                        raise ValueError(f"备份尚未完成写入 {path.parent.name}")
                    db_file = Path(tmp) / "source.db"
                    reader = gzip.open if path.suffix == ".gz" else open
                    with reader(path, "rb") as source, db_file.open("wb") as output:
                        shutil.copyfileobj(source, output, 1024 * 1024)
                    summary = import_history(db_file)
                    print(json.dumps({"source": str(path.relative_to(args.history)), **summary}), flush=True)
        print(json.dumps({"live": backfill_analysis()}), flush=True)


if __name__ == "__main__":
    main()
