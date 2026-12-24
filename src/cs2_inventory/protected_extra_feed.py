"""超级管理员最新轮次的加扫对照。先排时间，再批量读取入选的两侧资产。"""

from collections import defaultdict

from flask import current_app
from sqlalchemy import func
from sqlalchemy.orm import selectinload, undefer

from .api_inventory import SOURCE_POLICY
from .database import db
from .extra_scans import AdminScanRun
from .inventory_timeline import _extra_snapshot, complete_extra_runs
from .inventory_views import _protected_changes
from .localization import localization_map
from .models import Snapshot, TargetAssetHistory, beijing_iso
from .observation import snapshot_quality
from .scheduling import as_utc


def extra_revision(ids, start, end):
    run = AdminScanRun
    return list(complete_extra_runs().filter(
        run.target_id.in_(ids), run.finished_at >= start, run.finished_at <= end,
    ).with_entities(func.count(run.id), func.max(run.id), func.max(run.finished_at)).one())


def _latest_two(query, model, stamp, ids, end):
    position = func.row_number().over(
        partition_by=model.target_id, order_by=(stamp.desc(), model.id.desc())
    ).label("position")
    ranked = query.filter(model.target_id.in_(ids), stamp < end).with_entities(
        model.target_id, model.id, stamp.label("stamp"), position
    ).subquery()
    return db.session.query(ranked).filter(ranked.c.position <= 2)


def _pairs(ids, start, end):
    # 加扫、常规快照的主键可能相同。时间相同时按详情页规则优先常规快照。
    entries = defaultdict(list)
    for row in _latest_two(complete_extra_runs(), AdminScanRun, AdminScanRun.finished_at, ids, end):
        entries[row.target_id].append((row.stamp, False, row.id))
    if not entries:
        return {}
    regular = Snapshot.query.filter(Snapshot.coverage.in_(("ok", "complete")))
    for row in _latest_two(regular, Snapshot, Snapshot.scanned_at, entries, end):
        entries[row.target_id].append((row.stamp, True, row.id))
    pairs = {}
    for tid, rows in entries.items():
        rows.sort(reverse=True)
        current = rows[0]
        if current[0] < start:
            continue
        previous = next((row for row in rows[1:] if row[0] < current[0]), None)
        if not current[1] or (previous and not previous[1]):
            pairs[tid] = current, previous
    return pairs


def _load_pairs(pairs):
    selected = [entry for pair in pairs.values() for entry in pair if entry]
    regular_ids = [key for _, regular, key in selected if regular]
    extra_ids = [key for _, regular, key in selected if not regular]
    selected_rows = {}
    if regular_ids:
        for snapshot in Snapshot.query.filter(Snapshot.id.in_(regular_ids)).options(selectinload(Snapshot.items)):
            quality = snapshot_quality(snapshot)
            if (quality.get("source_policy") == SOURCE_POLICY and quality.get("comparable")
                    and quality.get("final") is not False):
                selected_rows[True, snapshot.id] = snapshot
    # 只有当前轮为加扫时才需要首次出现时间，避免将回流资产算成新增。
    current_extras = {tid: cur[0] for tid, (cur, prev) in pairs.items() if not cur[1] and prev}
    seen = defaultdict(dict)
    if current_extras:
        history = TargetAssetHistory
        query = db.session.query(history.target_id, history.asset_key, history.first_seen_at)
        for tid, asset, stamp in query.filter(history.target_id.in_(current_extras)):
            if as_utc(stamp) <= as_utc(current_extras[tid]):
                seen[tid][asset] = stamp
    aliases = localization_map(current_app.config.get("ITEM_LANGUAGE", "schinese"))
    runs = complete_extra_runs().filter(AdminScanRun.id.in_(extra_ids)).options(undefer(AdminScanRun.payload_gzip))
    for run in runs.yield_per(10):
        selected_rows[False, run.id] = _extra_snapshot(run, aliases=aliases, seen=seen[run.target_id])
    return selected_rows


def merge_extra_reports(records, ids, start, end):
    pairs = _pairs(ids, start, end)
    if not pairs:
        return
    rows = _load_pairs(pairs)
    for tid, (current, previous) in pairs.items():
        latest = rows.get(current[1:])
        baseline = rows.get(previous[1:]) if previous else None
        if latest is None or (current[1] and baseline is None):
            continue
        stamp = beijing_iso(latest.scanned_at)
        record = records.get(tid)
        if record:
            # 旧快照按日精简后，不能跨过已有摘要证明存在的较新常规轮。
            if record["scanned_at"] > stamp:
                continue
            prior = record["baseline_at"] if current[1] else record["scanned_at"]
            if prior and baseline and prior > beijing_iso(baseline.scanned_at):
                if current[1]:
                    continue
                baseline = None
        groups = {}
        if baseline is not None:
            for name, market, count in _protected_changes(latest, baseline):
                item = groups.setdefault(market, {"key": market, "name": name, "count": 0})
                item["count"] += count
        records[tid] = {
            "scanned_at": stamp,
            "baseline_at": beijing_iso(baseline.scanned_at) if baseline else None,
            "items": list(groups.values()),
        }
