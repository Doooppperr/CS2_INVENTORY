"""每个订阅拥有自己的首扫。只回填能与现有订阅和原始任务精确对应的结果。"""
import gzip
import json
import zlib
from collections import defaultdict
from itertools import zip_longest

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


def _replayable(row, quality):
    # 缺少分区证据不等于该分区未成功。精简过的明细也不能拿来做逐件对照。
    protected = quality.get("api_contexts", {}).get("protected", {})
    return (quality.get("source_policy") and isinstance(protected.get("complete"), bool)
            and quality.get("comparable") is (row.coverage in ("complete", "ok"))
            and sum(item.amount for item in row.items) == row.total_items)


def _successors(session, first_job, first, first_quality):
    """逐一核对相邻的成功任务和快照。None 表示中间缺轮，不能跨过缺口推断个人增量。"""
    from cs2_inventory.inventory_access import scheduled_jobs
    from cs2_inventory.models import ScanBatch, ScanJob, Snapshot

    if not _replayable(first, first_quality):
        yield None
        return
    jobs = scheduled_jobs(
        session.query(ScanJob.id, ScanJob.steamid, ScanJob.started_at, ScanJob.finished_at, ScanBatch.slot_key)
        .join(ScanBatch, ScanBatch.id == ScanJob.batch_id)
        .filter(ScanJob.target_id == first.target_id, ScanJob.status == "completed",
                ScanJob.finished_at > first.scanned_at)
    ).order_by(ScanJob.finished_at, ScanJob.id)
    snapshots = session.query(Snapshot).filter(
        Snapshot.target_id == first.target_id, Snapshot.scheduled_slot.is_not(None),
        Snapshot.scanned_at > first.scanned_at,
    ).order_by(Snapshot.scanned_at, Snapshot.id)
    for job, row in zip_longest(jobs.yield_per(8), snapshots.yield_per(1)):
        quality = _quality(row) if row else {}
        if (not job or not row or job.steamid != first_job.steamid or job.slot_key != row.scheduled_slot
                or str(quality.get("scan_round")) != str(job.id) or row.scanned_at > job.finished_at
                or (job.started_at and row.scanned_at < job.started_at) or not _replayable(row, quality)):
            yield None
            return
        yield row, quality


def _backfill(connection):
    from cs2_inventory.models import (
        ScanJob,
        Snapshot,
        SteamTarget,
        Subscription,
        SubscriptionScan,
    )
    from cs2_inventory.subscription_scans import (
        record_subscription_scan,
        restore_subscription_rounds,
    )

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
                    if link.snapshot_id:
                        restore_subscription_rounds(session, link, _successors(session, job, row, quality))
                    break
        session.commit()


def upgrade():
    from cs2_inventory.models import SubscriptionScan

    connection = op.get_bind()
    SubscriptionScan.__table__.create(connection, checkfirst=True)
    _backfill(connection)


def downgrade():
    op.drop_table("subscription_scans")
