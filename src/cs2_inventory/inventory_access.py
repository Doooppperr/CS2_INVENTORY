"""仓库范围由订阅决定，扫描可见性只认当前登录者和后台实际轮次。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import and_, case, func, literal, or_

from .auth import can_inventory_diagnostics
from .database import db
from .extra_scans import AdminScanRun
from .models import (
    BEIJING_TIMEZONE,
    ScanBatch,
    ScanJob,
    Snapshot,
    SteamTarget,
    Subscription,
    SubscriptionScan,
    beijing_iso,
)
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
        authorized = Snapshot.scheduled_slot.is_not(None)
        if user is not None:
            # 订阅被删除时，其授权行一并删除。内部汇总传入 None，始终只读固定轮。
            mine = db.select(SubscriptionScan.snapshot_id).join(
                Subscription, Subscription.id == SubscriptionScan.subscription_id,
            ).where(Subscription.user_id == user.id, Subscription.target_id == Snapshot.target_id,
                    SubscriptionScan.snapshot_id == Snapshot.id).correlate(Snapshot)
            authorized = or_(authorized, mine.exists())
        query = query.filter(authorized)
    return query


def initial_jobs(user_id, target_ids):
    """只返回此次订阅关联的本人任务，包括尚未落库和失败的任务。"""
    return (ScanJob.query.join(SubscriptionScan, SubscriptionScan.job_id == ScanJob.id)
            .join(Subscription, Subscription.id == SubscriptionScan.subscription_id)
            .filter(Subscription.user_id == user_id, Subscription.target_id.in_(target_ids),
                    ScanJob.kind == "initial", ScanJob.batch_id.is_(None),
                    ScanJob.requested_by == user_id, ScanJob.target_id == Subscription.target_id))


def visible_scan_issues(user, target_ids, *, page_legacy_ids=None):
    """筛选在库内合并可见快照。卡片复用当前页已取回的快照，顺带查询本人未结束的首扫。"""
    page = page_legacy_ids is not None
    fields = (ScanJob.target_id, func.coalesce(ScanJob.finished_at, ScanJob.started_at, ScanJob.created_at)
              .label("finished_at"), ScanJob.status, ScanJob.id.label("job_id"), literal(None).label("snapshot_id"))
    failed = ScanJob.status.in_(("failed", "cancelled"))
    daily = scheduled_jobs(ScanJob.query.filter(ScanJob.target_id.in_(target_ids), failed))
    initial = initial_jobs(user.id, target_ids).filter(
        or_(failed, ScanJob.status.in_(("queued", "running"))) if page else failed,
    )
    records = [initial.with_entities(*fields).statement]
    if not page:
        coverage = case((Snapshot.coverage.in_(("complete", "ok")), "ready"), else_="partial")
        snapshots = visible_snapshots(Snapshot.query, user, target_ids).filter(
            Snapshot.coverage.notin_(("failed", "private")),
        )
        records.append(snapshots.with_entities(
            Snapshot.target_id, Snapshot.scanned_at, coverage, literal(None), Snapshot.id,
        ).statement)
    # 旧仓库可能只留有状态。只要还存在任何扫描记录，就不能从共享状态推断个人结果。
    if not page or page_legacy_ids:
        records.append(db.select(SteamTarget.id, SteamTarget.last_scan_at, SteamTarget.scan_status,
                                 literal(None), literal(None)).where(
            SteamTarget.id.in_(page_legacy_ids if page else target_ids),
            SteamTarget.scan_status.in_(("private", "partial", "failed")),
            ~db.select(Snapshot.id).where(Snapshot.target_id == SteamTarget.id).exists(),
            ~db.select(ScanJob.id).where(ScanJob.target_id == SteamTarget.id).exists(),
        ))
    events = daily.with_entities(*fields).statement.union_all(*records).subquery()
    key = [events.c.target_id]
    if page:
        key.append(events.c.status.in_(("queued", "running")))
    rank = func.row_number().over(partition_by=key, order_by=(
        events.c.finished_at.desc(), events.c.job_id.desc(), events.c.snapshot_id.desc(),
    ))
    ranked = db.select(events, rank.label("position")).subquery()
    return db.select(ranked).where(ranked.c.position == 1, ranked.c.status != "ready").subquery()


def initial_observations(user, target_ids, start, end, cutoff=None):
    """首扫可计为当天已观测，但不顶替早间基线，也不把首批持仓计入增减。"""
    since = datetime.combine(start, time.min, BEIJING_TIMEZONE).astimezone(timezone.utc)
    until = datetime.combine(end + timedelta(days=1), time.min, BEIJING_TIMEZONE).astimezone(timezone.utc)
    rows = (db.session.query(Snapshot.target_id, Snapshot.scanned_at)
            .join(SubscriptionScan, SubscriptionScan.snapshot_id == Snapshot.id)
            .join(Subscription, Subscription.id == SubscriptionScan.subscription_id)
            .filter(Snapshot.target_id.in_(target_ids), Snapshot.target_id == Subscription.target_id,
                    Snapshot.scanned_at >= since, Snapshot.scanned_at < until,
                    Snapshot.coverage.in_(("ok", "complete"))))
    if not can_inventory_diagnostics(user):
        rows = rows.filter(Subscription.user_id == user.id)
    if cutoff:
        rows = rows.filter(Snapshot.scanned_at <= cutoff)
    return {(tid, beijing_iso(stamp)[:10]): stamp for tid, stamp in rows.order_by(Snapshot.scanned_at)}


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
    """只读索引和任务状态，不为轮询读取库存或任务内容。"""
    from .entitlements import entitlement_state, snapshot_query_for_user
    regular = snapshot_query_for_user(user, target_id).with_entities(func.max(Snapshot.id)).scalar()
    revision = str(regular or 0)
    if entitlement_state(user) not in {"grace", "expired"}:
        job = initial_jobs(user.id, [target_id]).filter(
            ScanJob.status.in_(("queued", "running", "failed", "cancelled")),
        ).with_entities(ScanJob.id, ScanJob.status).first()
        if job:
            revision += f":i{job.id}:{job.status}"
    if can_inventory_diagnostics(user):
        from .inventory_timeline import complete_extra_runs
        extra = complete_extra_runs().filter_by(target_id=target_id).with_entities(func.max(AdminScanRun.id)).scalar()
        revision += f":{extra or 0}"
    return revision
