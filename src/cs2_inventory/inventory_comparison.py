"""Read exactly the observations chosen in the warehouse, within the viewer's scope."""
from __future__ import annotations

from datetime import date, timedelta, timezone

from flask import current_app

from .inventory_timeline import apply_latest, resolve, timeline
from .inventory_views import is_api_snapshot
from .models import Snapshot, SubscriptionScan, beijing_iso
from .observation import snapshot_quality
from .services import snapshot_diff, snapshot_public


def with_timeline(target, user, detail):
    """Keep partial rounds in inventory history, but only offer comparable scans in the picker."""
    history = detail["history"]
    by_id = {row["id"]: row for row in history}
    first_ids = {row[0] for row in SubscriptionScan.query.with_entities(
        SubscriptionScan.snapshot_id).filter(SubscriptionScan.snapshot_id.in_(by_id))} if by_id else set()
    for row in history:
        if row["id"] in first_ids:
            row["scan_source"] = "initial"
    candidates = timeline(target, user)
    extra = [item for item in candidates if item["source"] == "extra"]
    if extra:
        history.extend(extra)
        history.sort(key=lambda row: row["scanned_at"], reverse=True)
    latest = detail["snapshot"]
    policy = latest["quality"].get("source_policy") if latest else None
    if extra:
        from .api_inventory import SOURCE_POLICY
        policy = SOURCE_POLICY
    selectable = []
    for item in candidates:
        if item["source"] == "regular":
            row = by_id.get(item["id"])
            if not row or not policy or row["quality"].get("source_policy") != policy or not row["quality"].get("comparable"):
                continue
            item["scan_source"] = row.get("scan_source", "regular")
        else:
            item["scan_source"] = "extra"
        selectable.append(item)
    detail["timeline"] = selectable
    if latest and latest["id"] in first_ids:
        latest["scan_source"] = "initial"
    return apply_latest(target, user, detail)


def _complete(row):
    return is_api_snapshot(row) and row.coverage == "complete" and snapshot_quality(row).get("comparable")


def _lookup(target, user, ref):
    if not ref:
        raise ValueError("请选择两次扫描")
    row = resolve(target, user, ref)
    if row is None:
        raise LookupError("快照不存在")
    return row


def _time(row):
    dt = row.scanned_at
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _compatible(row, other):
    return snapshot_quality(row).get("source_policy") == snapshot_quality(other).get("source_policy")


def _payload(current, baseline, user):
    return {
        "current": snapshot_public(current) if current else None,
        "baseline": snapshot_public(baseline, include_items=False) if baseline else None,
        "diff": snapshot_diff(current, baseline, user=user) if current and baseline else None,
    }


def compare_scans(target, user, args):
    if "from" in args or "to" in args:
        start = _lookup(target, user, args.get("from"))
        end = _lookup(target, user, args.get("to"))
        if _time(start) >= _time(end):
            raise ValueError("开始时间须早于结束时间")
        if not _compatible(end, start) or not (_complete(start) and _complete(end)):
            raise ValueError("请选择两次可对比的完整扫描")
        return {"baseline_selection": "selected", **_payload(end, start, user)}

    # Older links use Beijing calendar days, measured from the latest complete round.
    try:
        days = int(args.get("days", ""))
    except (TypeError, ValueError):
        raise ValueError("请选择对比天数") from None
    if not 1 <= days <= current_app.config["SNAPSHOT_RETENTION_DAYS"]:
        raise ValueError("对比天数超出快照保留范围")
    candidates = timeline(target, user)
    end = start = wanted = None
    for item in candidates:
        if end and item["scanned_at"][:10] != wanted:
            continue
        other = resolve(target, user, item["ref"])
        if not other or not _complete(other):
            continue
        if not end:
            end = other
            wanted = (date.fromisoformat(item["scanned_at"][:10]) - timedelta(days=days)).isoformat()
        elif _compatible(end, other):
            start = other
            break
    return {"days": days, "requested_baseline_date": wanted,
            "baseline_selection": "beijing_calendar_day_latest", **_payload(end, start, user)}


def historical_snapshot(target, user, ref):
    # Old numeric links may point at a partial round. They remain readable in history.
    row = _lookup(target, user, ref)
    previous = None
    for item in timeline(target, user):
        if item["scanned_at"] >= beijing_iso(row.scanned_at):
            continue
        candidate = resolve(target, user, item["ref"])
        if candidate is not None and _compatible(row, candidate) and snapshot_quality(candidate).get("comparable"):
            previous = candidate
            break
    data = snapshot_public(row)
    data["source"] = "extra" if ref.startswith("a:") else "regular"
    if isinstance(row, Snapshot) and not row.scheduled_slot and SubscriptionScan.query.filter_by(snapshot_id=row.id).first():
        data["scan_source"] = "initial"
    return {"snapshot": data, "diff": snapshot_diff(row, previous, user=user)}
