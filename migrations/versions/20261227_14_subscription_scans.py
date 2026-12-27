"""每个订阅拥有自己的首扫。只回填能与现有订阅和原始任务精确对应的结果。"""
import gzip
import json
import zlib
from collections import defaultdict
from itertools import zip_longest

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

revision = "20261227_14"
down_revision = "20261224_13"
branch_labels = None
depends_on = None


def _quality(row, *, final=True):
    try:
        quality = json.loads(gzip.decompress(row.payload_gzip))["quality"]
    except (EOFError, OSError, TypeError, KeyError, ValueError, zlib.error):
        return {}
    return quality if isinstance(quality, dict) and quality.get("final") is final else {}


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


def _legacy_history():
    """只在确有旧首扫独占记录时创建。来源编号用于追溯，快照精简不应删除归档。"""
    from cs2_inventory.models import SteamTarget

    return sa.Table(
        "legacy_initial_asset_history", sa.MetaData(),
        sa.Column("target_id", sa.Integer, sa.ForeignKey(SteamTarget.__table__.c.id, ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("asset_key", sa.String(128), primary_key=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("job_id", sa.Integer, nullable=False),
        sa.Column("snapshot_id", sa.Integer, nullable=False),
    )


def _move_verified(connection, source, original, destination, copy):
    """仅在目标整行回读一致后按原行全部字段移出。降级时绝不覆盖后来的定时观测。"""
    lookup = destination.select().filter_by(target_id=original["target_id"], asset_key=original["asset_key"])
    existing = connection.execute(lookup).mappings().first()
    if existing is None:
        connection.execute(destination.insert(), copy)
    elif existing != copy:
        return
    if connection.execute(lookup).mappings().one() != copy:
        raise RuntimeError("首扫历史归档回读不一致")
    if connection.execute(source.delete().filter_by(**original)).rowcount != 1:
        raise RuntimeError("首扫历史归档时原记录已变化")


def _archive_initial_history(session, link, job, first, quality):
    from cs2_inventory.analysis.archive import unpack
    from cs2_inventory.models import ScanJob, Snapshot, SnapshotItem, TargetAssetHistory
    from cs2_inventory.subscription_history import _identity

    known = set(unpack(link.report).get("identities", ()))
    if not known or not _replayable(first, quality):
        return
    start = job.started_at or job.created_at
    overlaps = session.query(ScanJob.id).filter(
        ScanJob.target_id == first.target_id, ScanJob.id != job.id,
        sa.func.coalesce(ScanJob.started_at, ScanJob.created_at) <= job.finished_at,
        sa.or_(ScanJob.finished_at.is_(None), ScanJob.finished_at >= start),
    )
    if overlaps.first():
        return
    owned = [first.id]
    for row in session.query(Snapshot).filter(
        Snapshot.target_id == first.target_id, Snapshot.id != first.id,
        Snapshot.scanned_at.between(start, job.finished_at),
    ):
        if row.scheduled_slot or str(_quality(row, final=False).get("scan_round")) != str(job.id):
            return
        owned.append(row.id)
    # 早于终稿的首次观测可能来自本次任务的进度。终稿逐件时间必须与共享历史完全一致。
    other = (sa.select(SnapshotItem.asset_key).join(Snapshot, Snapshot.id == SnapshotItem.snapshot_id)
             .where(Snapshot.target_id == first.target_id, Snapshot.id.not_in(owned)).correlate(None))
    history = TargetAssetHistory.__table__
    h = history.c
    rows = session.execute(history.select().join(
        SnapshotItem, sa.and_(SnapshotItem.snapshot_id == first.id, SnapshotItem.asset_key == h.asset_key,
                              SnapshotItem.first_seen_at == h.first_seen_at),
    ).where(h.target_id == first.target_id, h.first_seen_at.between(start, first.scanned_at),
            h.last_seen_at == first.scanned_at, h.asset_key.not_in(other))).mappings()
    confirmed = [dict(row) for row in rows if _identity(first.target_id, row["asset_key"]) in known]
    if confirmed:
        connection = session.connection()
        archive = _legacy_history()
        archive.create(connection, checkfirst=True)
        for row in confirmed:
            _move_verified(connection, history, row, archive, dict(row, job_id=job.id, snapshot_id=first.id))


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
                        _archive_initial_history(session, link, job, row, quality)
                        restore_subscription_rounds(session, link, _successors(session, job, row, quality))
                    break
        session.commit()


def upgrade():
    from cs2_inventory.models import SubscriptionScan

    connection = op.get_bind()
    SubscriptionScan.__table__.create(connection, checkfirst=True)
    _backfill(connection)


def downgrade():
    from cs2_inventory.models import TargetAssetHistory

    connection = op.get_bind()
    archive = _legacy_history()
    if sa.inspect(connection).has_table(archive.name):
        history = TargetAssetHistory.__table__
        for row in connection.execute(archive.select()).mappings().all():
            _move_verified(connection, archive, row, history, {key: row[key] for key in history.c.keys()})
        if not connection.execute(archive.select().limit(1)).first():
            archive.drop(connection)
    op.drop_table("subscription_scans")
