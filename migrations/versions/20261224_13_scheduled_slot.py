"""Publish one final inventory per scheduled Beijing round."""
import gzip
import json
import zlib
from collections import defaultdict
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "20261224_13"
down_revision = "20261222_12"
branch_labels = None
depends_on = None


def _slot(kind, batch_kind, key):
    # Keep the eligibility rule as it was at the time of this migration.
    if batch_kind != "daily" or not key:
        return None
    day, _, suffix = key.rpartition("-")
    if (kind, suffix) not in {("daily", "R2"), ("daily_light", "R3"), ("daily_light", "R5")}:
        return None
    try:
        return key if datetime.strptime(day, "%Y-%m-%d").date().isoformat() == day else None
    except ValueError:
        return None


def _backfill(connection):
    jobs = {}
    intervals = defaultdict(list)
    for job, tid, kind, start, end, batch, slot in connection.exec_driver_sql(
        "SELECT j.id, j.target_id, j.kind, j.started_at, j.finished_at, b.kind, b.slot_key "
        "FROM scan_jobs j JOIN steam_targets t ON t.id=j.target_id AND t.steamid=j.steamid "
        "LEFT JOIN scan_batches b ON b.id=j.batch_id"
    ):
        key = _slot(kind, batch, slot)
        if key:
            jobs[tid, str(job)] = key
        if start and end:
            intervals[tid].append((start, end, key))

    selected = {}
    sources = {}
    for sid, tid, stamp, blob in connection.exec_driver_sql(
        "SELECT id, target_id, scanned_at, payload_gzip FROM snapshots "
        "WHERE coverage NOT IN ('failed','private') ORDER BY scanned_at, id"
    ):
        sources[tid, stamp] = None
        try:
            quality = json.loads(gzip.decompress(blob))["quality"]
        except (OSError, EOFError, zlib.error, KeyError, ValueError, TypeError):
            continue
        if not isinstance(quality, dict) or quality.get("final") is not True:
            continue
        key = jobs.get((tid, str(quality.get("scan_round"))))
        if key:
            selected[tid, key] = sid, stamp
    for (tid, slot), (_, stamp) in selected.items():
        sources[tid, stamp] = slot
    if selected:
        connection.exec_driver_sql("UPDATE snapshots SET scheduled_slot=? WHERE id=?",
                                   [(slot, sid) for (_, slot), (sid, _) in selected.items()])
    return sources, intervals


def _published(sources, intervals, tid, instant):
    if (tid, instant) in sources:
        return sources[tid, instant]
    # Older compacted events have no snapshot id. Require a unique job covering
    # the exact timestamp for the same warehouse, never just a matching hour.
    jobs = [key for a, b, key in intervals[tid] if a <= instant <= b]
    return jobs[0] if len(jobs) == 1 else None


def _restore_close(connection, tid, stamp):
    from cs2_inventory.analysis.archive import _assets, _holdings, pack
    observation = connection.exec_driver_sql(
        "SELECT id,total_items FROM snapshots WHERE target_id=? AND scanned_at=? AND scheduled_slot IS NOT NULL "
        "AND coverage IN ('complete','ok')", (tid, stamp)).first()
    if not observation:
        return None
    items = connection.exec_driver_sql(
        "SELECT asset_key,name,raw_name,amount,is_trade_protected,evidence_json FROM snapshot_items "
        "WHERE snapshot_id=?", (observation.id,))
    assets = _assets(dict(row) for row in items.mappings())
    if assets is None or sum(asset[2] for asset in assets.values()) != observation.total_items:
        return None
    return pack(_holdings(assets))


def _scope_analysis(connection, sources, intervals):
    """Preserve the original merged days for the admin. Never infer a slot from the clock hour."""
    rows = connection.exec_driver_sql(
        "SELECT target_id, day, events FROM analysis_days WHERE private=0 ORDER BY target_id, day"
    ).fetchall()
    hidden = set()
    for tid, day, blob in rows:
        events = json.loads(zlib.decompress(blob))
        public = []
        changed = False
        for stamp, delta in events:
            instant = datetime.fromisoformat(stamp).strftime("%Y-%m-%d %H:%M:%S.%f")
            slot = _published(sources, intervals, tid, instant)
            if not slot:
                hidden.add(tid)
                changed = True
                continue
            if tid in hidden:
                changed |= delta is not None
                delta = None
                hidden.discard(tid)
            public.append([stamp, delta])
        if not changed:
            continue
        where = " WHERE target_id=? AND day=? AND private=0"
        connection.exec_driver_sql(
            "INSERT INTO analysis_days (target_id,day,private,scanned_at,holdings,events,compared) "
            "SELECT target_id,day,1,scanned_at,holdings,events,compared FROM analysis_days" + where +
            " ON CONFLICT(target_id,day,private) DO NOTHING", (tid, day))
        if tid in hidden:
            stamp = datetime.fromisoformat(public[-1][0]).strftime("%Y-%m-%d %H:%M:%S.%f") if public else None
            holdings = _restore_close(connection, tid, stamp) if stamp else None
            if holdings is None:
                # The original is preserved in the administrator's stream.
                # A private closing inventory cannot substitute for a missing scheduled one.
                connection.exec_driver_sql("DELETE FROM analysis_days" + where, (tid, day))
                continue
            connection.exec_driver_sql("UPDATE analysis_days SET scanned_at=?, holdings=?" + where,
                                       (stamp, holdings, tid, day))
        packed = zlib.compress(json.dumps(public, ensure_ascii=False, separators=(",", ":")).encode(), 3)
        connection.exec_driver_sql("UPDATE analysis_days SET events=?, compared=?" + where,
                                   (packed, any(change is not None for _, change in public), tid, day))

    # If a day now has two event streams, continue writing both until their baselines merge.
    cursors = connection.exec_driver_sql(
        "SELECT c.target_id,c.stream,c.scanned_at,d.day FROM analysis_cursors c LEFT JOIN analysis_days d "
        "ON c.target_id=d.target_id AND c.scanned_at=d.scanned_at AND d.private=1 "
        "WHERE c.stream IN ('public','history')"
    ).fetchall()
    for tid, stream, stamp, private_day in cursors:
        published = _published(sources, intervals, tid, stamp)
        if published and not private_day:
            continue
        destination = "private" if stream == "public" else "history_all"
        connection.exec_driver_sql(
            "INSERT INTO analysis_cursors (target_id,stream,scanned_at,policy,assets) "
            "SELECT target_id,?,scanned_at,policy,assets FROM analysis_cursors "
            "WHERE target_id=? AND stream=? ON CONFLICT(target_id,stream) DO UPDATE SET "
            "scanned_at=excluded.scanned_at,policy=excluded.policy,assets=excluded.assets "
            "WHERE excluded.scanned_at>analysis_cursors.scanned_at", (destination, tid, stream))
        if not published:
            connection.exec_driver_sql("DELETE FROM analysis_cursors WHERE target_id=? AND stream=?", (tid, stream))


def upgrade():
    connection = op.get_bind()
    inspect = sa.inspect(connection)
    columns = {column["name"] for column in inspect.get_columns("snapshots")}
    if "scheduled_slot" not in columns:
        op.add_column("snapshots", sa.Column("scheduled_slot", sa.String(32), nullable=True))
    if "uq_snapshot_slot" not in {index["name"] for index in inspect.get_indexes("snapshots")}:
        op.create_index("uq_snapshot_slot", "snapshots", ["target_id", "scheduled_slot"], unique=True)
    sources, intervals = _backfill(connection)
    if inspect.has_table("analysis_days"):
        _scope_analysis(connection, sources, intervals)


def downgrade():
    # Do not re-publish private observations when rolling back the schema.
    op.drop_index("uq_snapshot_slot", table_name="snapshots")
    op.drop_column("snapshots", "scheduled_slot")
