"""每个订阅拥有自己的首扫。只回填能与现有订阅和原始任务精确对应的结果。"""
import gzip
import json
import zlib
from collections import defaultdict

from alembic import op
from sqlalchemy.orm import Session

revision = "20261227_14"
down_revision = "20261224_13"
branch_labels = None
depends_on = None


def _quality(row):
    try:
        quality = json.loads(gzip.decompress(row.payload_gzip))["quality"]
    except (EOFError, OSError, TypeError, KeyError, ValueError, zlib.error):
        return {}
    return quality if isinstance(quality, dict) and quality.get("final") is True else {}


def _backfill(connection):
    from cs2_inventory.inventory_access import scheduled_jobs
    from cs2_inventory.models import (
        ScanJob,
        Snapshot,
        SteamTarget,
        Subscription,
        SubscriptionScan,
    )
    from cs2_inventory.subscription_scans import record_subscription_scan

    with Session(bind=connection) as session:
        # 旧版只在新建目标或没有快照时安排首扫。不能拿同仓的其他用户结果补空缺。
        jobs = (session.query(Subscription.id, ScanJob)
                .join(SteamTarget, SteamTarget.id == Subscription.target_id)
                .join(ScanJob, ScanJob.target_id == SteamTarget.id)
                .filter(ScanJob.kind == "initial", ScanJob.batch_id.is_(None),
                        ScanJob.steamid == SteamTarget.steamid, ScanJob.requested_by == Subscription.user_id,
                        ScanJob.created_at >= Subscription.created_at,
                        ~Subscription.id.in_(session.query(SubscriptionScan.subscription_id))))
        by_subscription = defaultdict(list)
        for sid, job in jobs:
            by_subscription[sid].append(job)
        for sid, candidates in by_subscription.items():
            if len(candidates) != 1:
                continue
            job = candidates[0]
            link = SubscriptionScan(subscription_id=sid, job_id=job.id)
            session.add(link)
            if job.status != "completed" or not job.finished_at:
                continue
            results = session.query(Snapshot).filter(
                Snapshot.target_id == job.target_id, Snapshot.scheduled_slot.is_(None),
                Snapshot.scanned_at >= (job.started_at or job.created_at), Snapshot.scanned_at <= job.finished_at,
                Snapshot.coverage.notin_(("failed", "private")),
            ).order_by(Snapshot.scanned_at.desc(), Snapshot.id.desc())
            for row in results:
                quality = _quality(row)
                if str(quality.get("scan_round")) == str(job.id):
                    record_subscription_scan(session, row, quality)
                    break
            if not link.snapshot_id:
                continue
            # 按日压缩可能已淘汰紧随首扫的原始快照。缺失时保留公共摘要，不跨轮推断。
            later = scheduled_jobs(session.query(ScanJob.id).filter(
                ScanJob.target_id == job.target_id, ScanJob.status == "completed",
                ScanJob.finished_at > row.scanned_at,
            )).order_by(ScanJob.finished_at.asc(), ScanJob.id.asc()).first()
            if later:
                first_round = session.query(Snapshot).filter(
                    Snapshot.target_id == job.target_id, Snapshot.scheduled_slot.is_not(None),
                    Snapshot.scanned_at > row.scanned_at,
                ).order_by(Snapshot.scanned_at, Snapshot.id).first()
                if first_round:
                    quality = _quality(first_round)
                    if str(quality.get("scan_round")) == str(later.id):
                        record_subscription_scan(session, first_round, quality)
        session.commit()


def upgrade():
    from cs2_inventory.models import SubscriptionScan

    connection = op.get_bind()
    SubscriptionScan.__table__.create(connection, checkfirst=True)
    _backfill(connection)


def downgrade():
    op.drop_table("subscription_scans")
