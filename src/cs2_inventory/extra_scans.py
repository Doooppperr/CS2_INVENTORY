"""Private scheduling and queue. Never create public jobs, batches or snapshots."""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import Index, UniqueConstraint, or_, text
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import deferred

from .auth import can_inventory_diagnostics
from .database import db
from .entitlements import target_daily_eligible
from .models import BEIJING_TIMEZONE, ScanJob, SteamTarget, User, utcnow
from .scheduling import BASE_TIMES, as_utc, extra_slots


class AdminScanPlan(db.Model):
    __tablename__ = "admin_scan_plans"

    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    mode = db.Column(db.String(16), nullable=False)
    interval_minutes = db.Column(db.Integer)
    times = db.Column(db.JSON, nullable=False)
    started_at = db.Column(db.DateTime(timezone=True), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True))
    next_scan_at = db.Column(db.DateTime(timezone=True), index=True)

    def active(self, now):
        return self.mode != "default" and (not self.expires_at or as_utc(self.expires_at) > now)

    def slots(self, after):
        return extra_slots(after=after, started_at=self.started_at, interval_minutes=self.interval_minutes,
                           times=self.times, expires_at=self.expires_at)


class AdminScanRun(db.Model):
    __tablename__ = "admin_scan_runs"

    id = db.Column(db.Integer, primary_key=True)
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), nullable=False)
    # NULL denotes a timer slot; explicit requests survive plan changes and expiry.
    manual_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE", name="fk_admin_scan_manual_by"))
    status = db.Column(db.String(16), nullable=False)
    scheduled_at = db.Column(db.DateTime(timezone=True), nullable=False, index=True)
    started_at = db.Column(db.DateTime(timezone=True))
    finished_at = db.Column(db.DateTime(timezone=True))
    credits = db.Column(db.Integer, nullable=False, default=0)
    total_items = db.Column(db.Integer)
    item_types = db.Column(db.Integer)
    coverage = db.Column(db.String(32))
    error = db.Column(db.Text)
    payload_gzip = deferred(db.Column(db.LargeBinary))
    __table_args__ = (
        UniqueConstraint("target_id", "scheduled_at", name="uq_admin_scan_slot"),
        Index("ix_admin_scan_queue", "status", "scheduled_at"),
        Index("ix_admin_scan_active", "target_id", unique=True,
              sqlite_where=text("status IN ('queued', 'running')")),
        {"sqlite_autoincrement": True},
    )


def enqueue_private_run(target_id: int, minute: datetime, *, manual_by: int | None = None) -> int:
    """Both triggers share the unique minute slot and the one-active-run constraint."""
    statement = insert(AdminScanRun).values(
        target_id=target_id, scheduled_at=minute, manual_by=manual_by, status="queued", credits=0,
    ).on_conflict_do_nothing()
    return db.session.execute(statement).rowcount


def enqueue_extra_scans(*, now: datetime | None = None) -> dict:
    """A timer tick checks indexed due plans only. Missed minutes are never replayed."""
    now = as_utc(now or utcnow())
    minute = now.replace(second=0, microsecond=0)
    plans = AdminScanPlan.query.filter(AdminScanPlan.next_scan_at <= minute).all()
    queued = 0
    for plan in plans:
        # Also handles downtime: find the current slot without walking old periods.
        due = next(plan.slots(minute - timedelta(minutes=1)), None)
        following = next(plan.slots(minute), None)
        changed = AdminScanPlan.query.filter_by(
            target_id=plan.target_id, started_at=plan.started_at, next_scan_at=plan.next_scan_at,
        ).update({"next_scan_at": following}, synchronize_session=False)
        if changed and due == minute and plan.active(now):
            queued += enqueue_private_run(plan.target_id, minute)
    # High-frequency raw results expire independently of public snapshot retention.
    cutoff = now - timedelta(days=current_app.config.get("ADMIN_SCAN_RETENTION_DAYS", 8))
    removed = AdminScanRun.query.filter(
        AdminScanRun.scheduled_at < cutoff, AdminScanRun.status.notin_(["queued", "running"]),
    ).delete(synchronize_session=False)
    db.session.commit()
    return {"queued": queued, "pruned": removed}


def claim_extra_scan() -> int | None:
    row = (db.session.query(AdminScanRun.id).filter_by(status="queued")
           .order_by(AdminScanRun.scheduled_at, AdminScanRun.id).first())
    if not row:
        return None
    changed = AdminScanRun.query.filter_by(id=row.id, status="queued").update(
        {"status": "running", "started_at": utcnow()}, synchronize_session=False)
    db.session.commit()
    return row.id if changed else None


def skip_reason(run: AdminScanRun, target: SteamTarget | None, now: datetime) -> str | None:
    if not target:
        return "仓库已删除"
    owner_id = run.manual_by
    if owner_id is None:
        plan = db.session.get(AdminScanPlan, run.target_id)
        if not plan or not plan.active(now) or as_utc(plan.started_at) > as_utc(run.scheduled_at):
            return "计划已变更或到期"
        if not target_daily_eligible(target, now=now):
            return "仓库已无有效监控"
        owner_id = plan.owner_id
    if not can_inventory_diagnostics(db.session.get(User, owner_id)):
        return "发起人已无诊断权限"
    if now - as_utc(run.scheduled_at) >= timedelta(minutes=15):
        return "已错过加扫时段"
    if now.astimezone(BEIJING_TIMEZONE).strftime("%H:%M") in BASE_TIMES:
        return "与基础轮重合"
    if db.session.query(ScanJob.id).filter(
        ScanJob.steamid == target.steamid,
        or_(ScanJob.status.in_(["queued", "running"]), ScanJob.finished_at >= run.scheduled_at),
    ).first():
        return "已有同仓库扫描"
    return None
