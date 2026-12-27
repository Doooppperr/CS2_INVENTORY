"""当前范围的黄锁件数，在分页之前选取各仓库对登录人可见的保护分区。"""
from __future__ import annotations

import zlib
from datetime import datetime

from sqlalchemy import func, literal
from sqlalchemy.orm import undefer

from .api_inventory import API_POLICIES
from .auth import can_inventory_diagnostics
from .database import db
from .entitlements import entitlement_state
from .extra_scans import AdminScanRun
from .inventory_access import visible_snapshots
from .inventory_metrics import section_totals
from .inventory_timeline import _extra_items, complete_extra_runs
from .inventory_views import displayable
from .models import Snapshot, SteamTarget
from .observation import row_evidence, snapshot_metadata
from .scheduling import as_utc


def _regular_sections(scope, user):
    """每仓只解码到首个有保护分区的可见结果。保留有库存但没扫到黄锁的仓库。"""
    visible = visible_snapshots(Snapshot.query, user, None).filter(
        Snapshot.coverage.notin_(("failed", "private")))
    if entitlement_state(user) == "grace":
        visible = visible.filter(Snapshot.scanned_at <= user.activation_expires_at)
    # 先按仓库索引定位最新可见轮次。正常只从 SQLite 取每仓一份压缩数据。
    key = scope.c.target
    scoped = visible.filter(Snapshot.target_id == key).correlate(scope)
    latest = (scoped.with_entities(Snapshot.id)
              .order_by(Snapshot.scanned_at.desc(), Snapshot.id.desc()).limit(1).scalar_subquery())
    last_full = literal(None)
    if can_inventory_diagnostics(user):
        last_full = (scoped.filter(Snapshot.coverage.in_(("complete", "ok")))
                     .with_entities(func.max(Snapshot.scanned_at)).scalar_subquery())
    records = (db.session.query(key, last_full, Snapshot).select_from(scope)
               .outerjoin(Snapshot, Snapshot.id == latest))
    sections, complete, targets = {}, {}, set()
    counts, missing, unresolved = {}, {}, {}

    def consume(row):
        target = row.target_id
        quality, stored = snapshot_metadata(row)
        context = quality.get("api_contexts", {}).get("protected", {})
        if quality.get("source_policy") in API_POLICIES and displayable(context):
            stamp = context.get("scanned_at")
            # 整轮按落库时间排序；仅独立更新的分区可以凭自己的观测时间覆盖完整加扫。
            separate = row.coverage != "complete" or not quality.get("comparable")
            updated = as_utc(datetime.fromisoformat(stamp)) if separate and stamp else None
            sections[target] = updated
            amount = stored.get("protected", {}).get("total_items")
            if type(amount) is int and amount >= 0:
                counts[target] = amount
            else:
                missing[row.id] = target

    for target, finished, row in records:
        targets.add(target)
        if finished is not None:
            complete[target] = as_utc(finished)
        if row is not None:
            consume(row)
            if target not in sections:
                unresolved[target] = row.id
    # 最新一轮没返回保护区时，继续沿用最近能看到的保护区，保持与逐仓详情一致。
    if unresolved:
        history = (visible.filter(Snapshot.target_id.in_(unresolved), Snapshot.id.notin_(unresolved.values()))
                   .order_by(Snapshot.target_id, Snapshot.scanned_at.desc(), Snapshot.id.desc()))
        for row in history.yield_per(128):
            if row.target_id not in sections:
                consume(row)
    for row_id, values in section_totals(missing.keys(), protected_only=True).items():
        counts[missing[row_id]] = values["protected"]
    return targets, sections, complete, counts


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
        if sections.get(key) and sections[key] > stamp:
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
    targets, sections, complete, counts = _regular_sections(scope, user)
    if targets and can_inventory_diagnostics(user):
        _apply_extra_counts(targets, sections, complete, counts)
    locked = [key for key, value in counts.items() if value > 0]
    return {
        "accounts": len(locked), "items": sum(counts.values()),
        "observed": len(counts), "total": len(targets),
    }, locked
