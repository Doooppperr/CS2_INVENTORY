"""仓库范围由订阅决定，扫描可见性只认当前登录者和后台实际轮次。"""
from __future__ import annotations

from datetime import date

from sqlalchemy import and_, func, or_

from .auth import can_inventory_diagnostics
from .database import db
from .extra_scans import AdminScanRun
from .models import ScanBatch, ScanJob, Snapshot, Subscription
from .scheduling import SCHEDULED_ROUNDS

_SLOT_KINDS = {suffix: kind for _, suffix, kind in SCHEDULED_ROUNDS}


def valid_slot(job_kind, batch_kind, slot_key):
    if batch_kind != "daily" or not slot_key:
        return None
    day, _, suffix = slot_key.rpartition("-")
    if suffix not in _SLOT_KINDS or job_kind != _SLOT_KINDS[suffix]:
        return None
    try:
        return slot_key if date.fromisoformat(day).isoformat() == day else None
    except ValueError:
        return None


def snapshot_slot(target, quality):
    """进度与最终结果共用任务编号。延迟完成仍然归入调度轮次。"""
    key = str(quality.get("scan_round") or "")
    if quality.get("final") is not True or not key.isdecimal() or len(key) > 18:
        return None
    job = db.session.get(ScanJob, int(key))
    if not job or not job.batch_id or job.target_id != target.id or job.steamid != target.steamid:
        return None
    batch = db.session.get(ScanBatch, job.batch_id)
    return valid_slot(job.kind, batch.kind, batch.slot_key) if batch else None


def scheduled_jobs(query):
    """已调度的任务，包括尚未落库的轮次。"""
    return query.filter(or_(*(
        and_(ScanJob.kind == kind, ScanJob.batch_id.in_(
            db.select(ScanBatch.id).where(
                ScanBatch.kind == "daily",
                ScanBatch.slot_key == func.date(func.substr(ScanBatch.slot_key, 1, 10), "+0 days") + f"-{suffix}",
            ).correlate(None)
        ))
        for suffix, kind in _SLOT_KINDS.items()
    )))


def visible_snapshots(query, user, target_ids):
    if target_ids is not None:
        query = query.filter(Snapshot.target_id.in_(target_ids))
    if not can_inventory_diagnostics(user):
        query = query.filter(Snapshot.scheduled_slot.is_not(None))
    return query


def latest_subscription_time(user, state):
    targets = db.select(Subscription.target_id).where(Subscription.user_id == user.id)
    base = db.session.query(func.max(Snapshot.scanned_at)).filter(Snapshot.coverage.in_(("ok", "complete")))
    base = visible_snapshots(base, user, targets)
    if state == "grace":
        base = base.filter(Snapshot.scanned_at <= user.activation_expires_at)
    regular = base.scalar()
    if not can_inventory_diagnostics(user):
        return regular
    from .inventory_timeline import complete_extra_runs
    extra = complete_extra_runs().filter(AdminScanRun.target_id.in_(targets)).with_entities(
        func.max(AdminScanRun.finished_at)
    ).scalar()
    return max(regular, extra) if regular and extra else regular or extra


def inventory_revision(target_id, user):
    """Only two indexed identifiers are needed to refresh an open inventory."""
    from .entitlements import snapshot_query_for_user
    regular = snapshot_query_for_user(user, target_id).with_entities(func.max(Snapshot.id)).scalar()
    revision = str(regular or 0)
    if can_inventory_diagnostics(user):
        from .inventory_timeline import complete_extra_runs
        extra = complete_extra_runs().filter_by(target_id=target_id).with_entities(func.max(AdminScanRun.id)).scalar()
        revision += f":{extra or 0}"
    return revision
