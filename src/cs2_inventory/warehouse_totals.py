"""当前范围的黄锁件数，在分页之前选取各仓库对登录人可见的保护分区。"""
from __future__ import annotations

import zlib
from datetime import datetime

from sqlalchemy import case, func
from sqlalchemy.orm import undefer

from .api_inventory import API_POLICIES
from .auth import can_inventory_diagnostics
from .database import db
from .entitlements import entitlement_state
from .extra_scans import AdminScanRun
from .inventory_access import visible_snapshots
from .inventory_timeline import _extra_items, complete_extra_runs
from .inventory_views import displayable
from .models import Snapshot, SnapshotItem, SteamTarget
from .observation import row_evidence, snapshot_quality
from .scheduling import as_utc


def _regular_sections(scope, user):
    """每仓只解码到首个有保护分区的可见结果。保留有库存但没扫到黄锁的仓库。"""
    visible = visible_snapshots(Snapshot.query, user, None).filter(
        Snapshot.coverage.notin_(("failed", "private")))
    if entitlement_state(user) == "grace":
        visible = visible.filter(Snapshot.scanned_at <= user.activation_expires_at)
    rows = visible.with_entities(Snapshot.id, Snapshot.target_id, Snapshot.scanned_at,
                                 Snapshot.coverage, Snapshot.errors_json, Snapshot.payload_gzip).subquery()
    key = scope.c.target
    records = (db.session.query(key, rows).select_from(scope).outerjoin(rows, rows.c.target_id == key)
               .order_by(key, rows.c.scanned_at.desc(), rows.c.id.desc()))
    sections, complete, targets = {}, {}, set()
    for row in records.yield_per(128):
        target = row.target
        targets.add(target)
        if row.id is None:
            continue
        if row.coverage in ("complete", "ok"):
            complete.setdefault(target, as_utc(row.scanned_at))
        if target in sections:
            continue
        quality = snapshot_quality(row)
        context = quality.get("api_contexts", {}).get("protected", {})
        if quality.get("source_policy") in API_POLICIES and displayable(context):
            stamp = context.get("scanned_at")
            # 整轮按落库时间排序；仅独立更新的分区可以凭自己的观测时间覆盖完整加扫。
            separate = row.coverage != "complete" or not quality.get("comparable")
            updated = as_utc(datetime.fromisoformat(stamp)) if separate and stamp else None
            sections[target] = row.id, updated
    return targets, sections, complete


def _section_counts(sections):
    # 仅对选定的分区按件数求和。与详情使用同一份逐件来源，不能把普通区缺失算成零黄锁。
    if not sections:
        return {}
    evidence = SnapshotItem.evidence_json
    valid = case((func.json_valid(evidence), evidence), else_="{}")
    contexts = func.json_each(valid, "$.api_contexts").table_valued("value")
    protected = db.select(contexts.c.value).where(contexts.c.value == "protected").correlate(SnapshotItem)
    ids = [value[0] for value in sections.values()]
    amounts = dict(db.session.query(SnapshotItem.snapshot_id, func.sum(SnapshotItem.amount)).filter(
        SnapshotItem.snapshot_id.in_(ids), protected.exists(),
    ).group_by(SnapshotItem.snapshot_id).all())
    return {key: amounts.get(row_id, 0) for key, (row_id, _) in sections.items()}


def _apply_extra_counts(targets, sections, complete, counts):
    # 与库存卡片一致，完整加扫先与常规完整轮比较，再保留更晚更新的分区。
    rank = func.row_number().over(partition_by=AdminScanRun.target_id,
                                  order_by=(AdminScanRun.finished_at.desc(), AdminScanRun.id.desc()))
    latest = complete_extra_runs().filter(AdminScanRun.target_id.in_(targets)).with_entities(
        AdminScanRun.id, rank.label("pos")).subquery()
    runs = AdminScanRun.query.options(undefer(AdminScanRun.payload_gzip)).filter(
        AdminScanRun.id.in_(db.select(latest.c.id).where(latest.c.pos == 1)))
    for run in runs:
        key, stamp = run.target_id, as_utc(run.finished_at)
        if key in complete and complete[key] >= stamp:
            continue
        if key in sections and sections[key][1] is not None and sections[key][1] > stamp:
            continue
        try:
            items = _extra_items(run, aliases={}, seen={})
        except (OSError, EOFError, zlib.error, TypeError, ValueError, OverflowError):
            continue
        if items is not None:
            counts[key] = sum(item.amount for item in items if "protected" in row_evidence(item).get("api_contexts", ()))


def protected_summary(query, user):
    """总仓数与已观测仓数分列。无观测、观测为零是两种状态。"""
    scope = query.order_by(None).with_entities(SteamTarget.id.label("target")).subquery()
    targets, sections, complete = _regular_sections(scope, user)
    counts = _section_counts(sections)
    if targets and can_inventory_diagnostics(user):
        _apply_extra_counts(targets, sections, complete, counts)
    locked = [key for key, value in counts.items() if value > 0]
    return {
        "accounts": len(locked), "items": sum(counts.values()),
        "observed": len(counts), "total": len(targets),
    }, locked
