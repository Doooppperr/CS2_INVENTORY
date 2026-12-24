"""Read-only inventory history for a Steam target and its authenticated viewer.

timeline(target, user) returns newest-first dicts with ref ('s:12' or 'a:34'),
id (12 or 'a:34'), scanned_at (Beijing ISO), source ('regular' or 'extra'),
total_items and item_types. Only the super admin sees private extra scans.

resolve(target, user, ref) accepts those refs or a legacy numeric snapshot ID.
It returns a snapshot-compatible object, or None for missing or forbidden refs.

apply_latest(target, user, detail) returns detail, overlaying a newer complete
private scan only for the super admin. No database state is changed.
"""
from __future__ import annotations

import gzip
import json
import re
import zlib
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from flask import current_app
from sqlalchemy import func
from sqlalchemy.orm import undefer

from .api_inventory import SECTIONS, SOURCE_POLICY
from .auth import can_inventory_diagnostics
from .entitlements import snapshot_query_for_user
from .extra_scans import AdminScanRun
from .inventory_views import inventory_view
from .localization import has_han, localization_map
from .models import Snapshot, Subscription, TargetAssetHistory, beijing_iso
from .observation import asset_evidence, reliable_id, scan_status_details
from .scheduling import as_utc
from .services import snapshot_public


def _regular(target, user):
    query = snapshot_query_for_user(user, target.id)
    # The entitlement query applies the grace-period cutoff, but does not
    # itself verify the subscription checked by the monitor routes.
    if user.role != "admin":
        query = query.filter(Subscription.query.filter_by(user_id=user.id, target_id=target.id).exists())
    return query


def _extras(target):
    return complete_extra_runs().filter_by(target_id=target.id)


def complete_extra_runs():
    """Only complete, saved runs have a result the administrator can open."""
    return AdminScanRun.query.filter_by(status="success", coverage="complete").filter(
        AdminScanRun.finished_at.is_not(None), AdminScanRun.total_items >= 0,
        AdminScanRun.item_types >= 0, func.length(AdminScanRun.payload_gzip) > 0,
    )


def timeline(target, user):
    """List selectable observations without loading any blobs or asset rows."""
    if not user or not user.is_active:
        return []
    regular = _regular(target, user).filter(Snapshot.coverage.in_(("complete", "ok"))).with_entities(
        Snapshot.id, Snapshot.scanned_at, Snapshot.total_items, Snapshot.item_types,
    )
    entries = [(as_utc(t), "s", key, total, types) for key, t, total, types in regular]
    if can_inventory_diagnostics(user):
        extras = _extras(target).with_entities(
            AdminScanRun.id, AdminScanRun.finished_at, AdminScanRun.total_items, AdminScanRun.item_types,
        )
        entries.extend((as_utc(t), "a", key, total, types) for key, t, total, types in extras)
    # Keep sub-second precision until the merge. A tie goes to the regular scan.
    result = []
    for stamp, prefix, key, total, types in sorted(entries, reverse=True):
        ref = f"{prefix}:{key}"
        result.append({
            "ref": ref, "id": key if prefix == "s" else ref, "scanned_at": beijing_iso(stamp),
            "source": "regular" if prefix == "s" else "extra", "total_items": total, "item_types": types,
        })
    return result


def _extra_items(run, *, aliases=None, seen=None):
    """Adapt the worker's archived asset list in memory, without canonicalization writes."""
    assets = json.loads(gzip.decompress(run.payload_gzip))
    if not isinstance(assets, list):
        return None
    if aliases is None:
        aliases = localization_map(current_app.config.get("ITEM_LANGUAGE", "schinese"))
    if seen is None:
        seen = dict(TargetAssetHistory.query.with_entities(
            TargetAssetHistory.asset_key, TargetAssetHistory.first_seen_at,
        ).filter_by(target_id=run.target_id).filter(TargetAssetHistory.first_seen_at <= run.finished_at).all())
    items = {}
    for asset in assets:
        if not isinstance(asset, dict):
            return None
        key = str(asset.get("asset_key") or "")
        name = asset.get("name")
        amount = int(asset.get("amount", 1))
        if not reliable_id(key) or key in items or not isinstance(name, str) or not name or amount <= 0:
            return None
        raw = asset.get("raw_name") or name
        evidence = json.loads(asset.get("evidence_json") or "{}")
        if not isinstance(evidence, dict):
            return None
        evidence.update(asset_evidence(asset))
        if evidence.setdefault("observation", "live") != "live":
            return None
        protected = bool(asset.get("is_trade_protected"))
        contexts = evidence.setdefault("api_contexts", ["protected" if protected else "other"])
        if not isinstance(contexts, list) or not contexts or any(section not in SECTIONS for section in contexts):
            return None
        localized = aliases.get(raw) or aliases.get(name) or aliases.get(evidence.get("market_name"))
        items[key] = SimpleNamespace(
            asset_key=key, name=localized or name, raw_name=raw, amount=amount,
            name_localized=bool(localized or asset.get("name_localized") or has_han(name)),
            first_seen_at=seen.get(key, run.finished_at), is_trade_protected=protected,
            evidence_json=json.dumps(evidence, ensure_ascii=False),
        )
    if sum(item.amount for item in items.values()) != run.total_items:
        return None
    return list(items.values())


def _extra_snapshot(run, *, aliases=None, seen=None):
    try:
        items = _extra_items(run, aliases=aliases, seen=seen)
    except (OSError, EOFError, zlib.error, TypeError, ValueError, OverflowError):
        return None
    if items is None:
        return None
    # Only successful two-section API runs are archived. The archive has
    # one completion time, no per-section timestamps or request diagnostics.
    context = {"complete": True, "displayable": True, "scanned_at": beijing_iso(run.finished_at)}
    quality = {
        "source_policy": SOURCE_POLICY, "scan_round": f"admin-extra-{run.id}", "comparable": True,
        "api_contexts": {section: context for section in SECTIONS}, "reason_codes": [],
    }
    elapsed = as_utc(run.finished_at) - as_utc(run.started_at or run.finished_at)
    return SimpleNamespace(
        id=f"a:{run.id}", target_id=run.target_id, scanned_at=run.finished_at, coverage="complete",
        total_items=run.total_items, item_types=len({item.name for item in items}), items=items,
        errors_json="[]", elapsed_ms=max(0, int(elapsed.total_seconds() * 1000)),
        payload_gzip=gzip.compress(json.dumps({"quality": quality}).encode()),
    )


def resolve(target, user, ref):
    """Resolve against the requested target and viewer, even for hand-written refs."""
    if not user or not user.is_active:
        return None
    match = re.fullmatch(r"(?:([sa]):)?([1-9][0-9]{0,18})", str(ref))
    if not match or int(match[2]) >= 2**63:
        return None
    key = int(match[2])
    if match[1] == "a":
        if not can_inventory_diagnostics(user):
            return None
        run = _extras(target).options(undefer(AdminScanRun.payload_gzip)).filter_by(id=key).first()
        return _extra_snapshot(run) if run else None
    query = _regular(target, user).filter(Snapshot.id == key)
    if match[1] == "s":  # Legacy numeric history links can also open partial public results.
        query = query.filter(Snapshot.coverage.in_(("complete", "ok")))
    return query.first()


def _baseline_rows(target, user, entries):
    """Read only the latest candidate on each Beijing 1/7-day baseline date."""
    today = date.fromisoformat(entries[0]["scanned_at"][:10])
    dates = {(today - timedelta(days=n)).isoformat() for n in (1, 7)}
    for entry in entries[1:]:
        day = entry["scanned_at"][:10]
        if day in dates:
            dates.remove(day)
            row = resolve(target, user, entry["ref"])
            if row:
                yield row
            if not dates:
                break


def apply_latest(target, user, detail):
    """Overlay a newer extra scan on this viewer's response only."""
    if not can_inventory_diagnostics(user):
        return detail
    entries = detail.get("timeline")
    if entries is None:
        entries = timeline(target, user)
    if not entries or entries[0]["source"] != "extra":
        return detail
    current = resolve(target, user, entries[0]["ref"])
    if current is None:
        return detail
    stamp = as_utc(current.scanned_at)
    previous = detail.get("last_complete_snapshot_at")
    if previous and as_utc(datetime.fromisoformat(previous)) > stamp:
        return detail
    rows = [current, *_baseline_rows(target, user, entries)]
    view = inventory_view(target.id, user, rows=rows)
    # Both sections of an older complete round are superseded together. Only
    # a later partial round can provide a fresher individual section.
    partial = {} if detail.get("sections_same_complete_round") else detail.get("inventory_sections", {})
    for section, data in partial.items():
        updated = data.get("updated_at")
        if updated and as_utc(datetime.fromisoformat(updated)) > stamp:
            view["inventory_sections"][section] = data
            view["sections_same_complete_round"] = False
            if section == "protected":
                view["protected_additions"] = detail.get("protected_additions")
    snapshot = snapshot_public(current)
    detail.update(view, snapshot=snapshot)
    monitor = detail.get("monitor")
    if monitor is not None:
        sections = {key: dict(value, items=[]) for key, value in view["inventory_sections"].items()}
        monitor.update(view, inventory_sections=sections, last_success_at=snapshot["scanned_at"])
        if not monitor.get("last_scan_at") or as_utc(datetime.fromisoformat(monitor["last_scan_at"])) <= stamp:
            monitor["last_scan_at"] = snapshot["scanned_at"]
            if not monitor.get("updating"):
                monitor.update(scan_status="ready", last_error=None, **scan_status_details("ready"))
    return detail
