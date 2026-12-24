"""受控的离线回填。只读历史库，不复制原账户、不新建仓库、不发扫描请求。"""
from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from ..database import db
from ..inventory_access import valid_slot
from ..models import Snapshot, SteamTarget
from .archive import HISTORY_PRIVATE, archive_snapshot, utc_time
from .models import AnalysisCursor, AnalysisDay, ensure_analysis_schema


def _summary():
    return Counter(targets=0, archived=0, skipped=0, unmatched=0, duplicates=0)


def backfill_analysis():
    """首次发布回填本库，后续调用只读取各仓库归档游标之后的完整轮。"""
    ensure_analysis_schema()
    stats = _summary()
    targets = db.session.query(SteamTarget.id).all()
    item_select = ("SELECT asset_key, name, raw_name, amount, is_trade_protected, evidence_json "
                   "FROM snapshot_items WHERE snapshot_id=?")
    for (target_id,) in targets:
        cursor = db.session.get(AnalysisCursor, (target_id, "public"))
        query = Snapshot.query.filter_by(target_id=target_id).filter(Snapshot.coverage.in_(("ok", "complete")))
        if cursor:
            query = query.filter(Snapshot.scanned_at > cursor.scanned_at)
        else:
            # A warehouse may only have the archived closing inventory and no later live rounds.
            history = db.session.get(AnalysisCursor, (target_id, "history"))
            if history and db.session.query(AnalysisDay.day).filter_by(
                target_id=target_id, private=False, scanned_at=history.scanned_at
            ).first():
                stats["duplicates"] += query.filter(Snapshot.scanned_at == history.scanned_at).count()
                query = query.filter(Snapshot.scanned_at != history.scanned_at)
        # 仅投影六个必需字段，不把几十万条 SnapshotItem 载入 ORM 身份映射。
        connection = db.session.connection()
        for row in query.order_by(Snapshot.scanned_at, Snapshot.id).yield_per(12):
            items = connection.exec_driver_sql(item_select, (row.id,))
            columns = tuple(items.keys())
            snapshot = SimpleNamespace(
                target_id=target_id, scanned_at=row.scanned_at, coverage=row.coverage, total_items=row.total_items,
                scheduled_slot=row.scheduled_slot, errors_json=row.errors_json, payload_gzip=row.payload_gzip,
                items=(dict(zip(columns, item)) for item in items),
            )
            stats["archived" if archive_snapshot(snapshot) else "skipped"] += 1
            items.close()
        stats["targets"] += 1
        db.session.commit()
    return dict(stats)


def _columns(source, table):
    return {row[1] for row in source.execute(f'PRAGMA table_info("{table}")')}


def _item_select(source):
    columns = _columns(source, "snapshot_items")
    required = {"snapshot_id", "asset_key", "name", "amount", "is_trade_protected"}
    if not required.issubset(columns):
        raise ValueError("备份缺少逐件标识或黄锁状态，无法可靠归档")
    raw = "raw_name" if "raw_name" in columns else "name"
    evidence = "evidence_json" if "evidence_json" in columns else "'{}'"
    return (f"SELECT asset_key, name, {raw} AS raw_name, amount, is_trade_protected, "
            f"{evidence} AS evidence_json FROM snapshot_items WHERE snapshot_id=?")


def _scheduled_rounds(source, target):
    """只在备份内部关联该仓库的任务和批次，任务号不可与线上库混用。"""
    jobs = source.execute(
        "SELECT j.id, j.kind, b.kind, b.slot_key FROM scan_jobs AS j "
        "JOIN scan_batches AS b ON j.batch_id = b.id WHERE j.target_id = ? AND j.steamid = ?",
        (target["id"], target["steamid"]),
    )
    return {str(job): slot for job, kind, batch_kind, key in jobs
            if (slot := valid_slot(kind, batch_kind, key))}


def import_history(path):
    """按备份时间从早到晚调用。对同一历史库重复执行不会增加事件数。"""
    ensure_analysis_schema()
    stats = _summary()
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")
        source.execute("PRAGMA trusted_schema=OFF")
        item_select = _item_select(source)
        slot_field = "scheduled_slot" if "scheduled_slot" in _columns(source, "snapshots") else "NULL"
        # In newer archives NULL deliberately excludes progress, initial scans and superseded retries.
        has_jobs = (slot_field == "NULL" and
                    {"id", "target_id", "steamid", "batch_id", "kind"} <= _columns(source, "scan_jobs")
                    and {"id", "kind", "slot_key"} <= _columns(source, "scan_batches"))
        existing = {s: (i, utc_time(t)) for i, s, t in db.session.query(
            SteamTarget.id, SteamTarget.steamid, SteamTarget.created_at)}
        for old in source.execute("SELECT id, steamid, created_at FROM steam_targets"):
            current = existing.get(str(old["steamid"]))
            if not current or not old["created_at"] or current[1] != utc_time(old["created_at"]):
                stats["unmatched"] += 1
                continue
            target_id = current[0]
            stats["targets"] += 1
            previous = AnalysisCursor.query.filter(
                AnalysisCursor.target_id == target_id,
                AnalysisCursor.stream.in_(("history", HISTORY_PRIVATE)),
            ).order_by(AnalysisCursor.scanned_at.desc()).first()
            # 先看轻量的时间索引。重复发布备份不加载已有库存、资产及压缩响应。
            after = utc_time(previous.scanned_at) if previous else None
            scheduled_rounds = None
            records = source.execute(
                "SELECT id, scanned_at FROM snapshots WHERE target_id=? AND coverage IN ('ok','complete') "
                "ORDER BY scanned_at,id", (old["id"],))
            for record in records:
                stamp = utc_time(record["scanned_at"])
                if after and stamp <= after:
                    stats["duplicates"] += 1
                    continue
                row = source.execute(
                    f"SELECT coverage, total_items, errors_json, payload_gzip, {slot_field} AS scheduled_slot "
                    "FROM snapshots WHERE id=?",
                    (record["id"],)).fetchone()
                if not row["scheduled_slot"] and has_jobs and scheduled_rounds is None:
                    scheduled_rounds = _scheduled_rounds(source, old)
                items = (dict(item) for item in source.execute(item_select, (record["id"],)))
                snapshot = SimpleNamespace(**dict(row), target_id=target_id, scanned_at=stamp, items=items)
                if archive_snapshot(snapshot, historical=True, scheduled_rounds=scheduled_rounds):
                    stats["archived"] += 1
                    after = stamp
                else:
                    stats["skipped"] += 1
            db.session.commit()
    return dict(stats)
