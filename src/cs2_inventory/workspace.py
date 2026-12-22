"""监控范围选择和仅供超级管理员读取的存储概况。"""
from __future__ import annotations

import shutil
from pathlib import Path

from flask import Blueprint, current_app, jsonify
from sqlalchemy import func

from .analysis.models import AnalysisDay
from .auth import super_admin_required
from .database import db
from .models import Snapshot, User, beijing_iso

workspace = Blueprint("workspace", __name__, url_prefix="/api/workspace")


@workspace.get("/customers")
@super_admin_required
def customers(user):
    rows = db.session.query(User.id, User.username).filter(User.id != user.id).order_by(User.username)
    return jsonify(customers=[{"id": row.id, "name": row.username} for row in rows])


@workspace.get("/storage")
@super_admin_required
def storage(_user):
    state = Path(current_app.config["STATE_DIR"])
    space = shutil.disk_usage(state)
    database = db.engine.url.database
    live = Path(database) if database else None
    backups = []
    # 运行用户无需获得可恢复备份的读取权限，发布流程仅公开总数和大小。
    for path in state.glob("pre-deploy-*/cs2_inventory.db"):
        if path.parent.is_symlink() or path.is_symlink():
            continue
        try:
            backups.append(path.stat())
        except OSError:
            continue
    backup_count, backup_bytes = len(backups), sum(info.st_size for info in backups)
    manifest = state / "storage-summary.json"
    if manifest.is_file():
        import json

        try:
            summary = json.loads(manifest.read_text(encoding="utf-8"))
            backup_count, backup_bytes = int(summary["backups"]), int(summary["backup_bytes"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    first, last = db.session.query(func.min(Snapshot.scanned_at), func.max(Snapshot.scanned_at)).one()
    history = db.session.query(func.min(AnalysisDay.day), func.max(AnalysisDay.day),
                               func.count(func.distinct(AnalysisDay.day))).one()
    return jsonify(total=space.total, free=space.free, used=space.used,
                   history_start=history[0], history_end=history[1], history_days=history[2],
                   database=live.stat().st_size if live and live.is_file() else 0,
                   backups=backup_count, backup_bytes=backup_bytes,
                   first=beijing_iso(first), latest=beijing_iso(last),
                   retention=current_app.config["SNAPSHOT_RETENTION_DAYS"])
