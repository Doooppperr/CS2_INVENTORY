"""在指定的库存数据库只读副本中，按同一轮的资产来源复核公开可见范围。

输出仅有汇总。资产 ID 用于内部集合比对，不导出账号或物品标识。
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median


def _members(db, sid):
    members = {"protected": {}, "other": {}}
    rows = db.execute(
        "SELECT asset_key, amount, evidence_json FROM snapshot_items WHERE snapshot_id = ?",
        (sid,),
    )
    for asset, amount, raw in rows:
        evidence = json.loads(raw or "{}")
        for source in evidence.get("api_contexts", ()):
            if source in members:
                members[source][asset] = amount
    return members


def _matches(items, context):
    return sum(items.values()) == context.get("returned_assets") and all(
        key and not key.startswith("synthetic:") and amount > 0
        for key, amount in items.items()
    )


def _inventory_sources(db):
    for sid, target, blob in db.execute(
        "SELECT id, target_id, payload_gzip FROM snapshots WHERE scheduled_slot IS NOT NULL"
    ):
        quality = json.loads(gzip.decompress(blob)).get("quality") or {}
        contexts = quality.get("api_contexts", {})
        yield sid, target, contexts.get("other", {}), contexts.get("protected", {})


def _time(context):
    stamp = datetime.fromisoformat(context["scanned_at"])
    if stamp.tzinfo is None:
        raise ValueError("对照数据缺少观测时区")
    return stamp


def _follow_up(db, probes, first):
    """以每个目标、每件资产的首个配对观测为起点，只计有早期或后续观测机会的样本。"""
    margin = timedelta(minutes=2)
    week = timedelta(days=7)
    times = defaultdict(list)
    seen_earlier, seen_after_week, delays = set(), set(), {}
    excluded = 0
    for sid, target, context in probes:
        other = _members(db, sid)["other"]
        if not _matches(other, context):
            excluded += 1
            continue
        observed = _time(context)
        times[target].append(observed)
        for asset in other:
            key = target, asset
            if key not in first:
                continue
            delta = observed - first[key]
            if delta < -margin:
                seen_earlier.add(key)
            if delta > margin:
                delays[key] = min(delays.get(key, delta), delta)
            if delta >= week:
                seen_after_week.add(key)
    prior = following = after_week = 0
    for (target, _), reference in first.items():
        stamps = times.get(target)
        if not stamps:
            continue
        prior += min(stamps) < reference - margin
        following += max(stamps) > reference + margin
        after_week += max(stamps) >= reference + week
    return {
        "windows": len(probes) - excluded,
        "excluded_windows": excluded,
        "earlier_eligible": prior,
        "seen_earlier": len(seen_earlier),
        "later_eligible": following,
        "seen_later": len(delays),
        "targets_with_later_match": len({target for target, _ in delays}),
        "at_least_7_days_eligible": after_week,
        "seen_at_least_7_days_later": len(seen_after_week),
        "median_days_to_first_later_match": (
            round(median(t.total_seconds() for t in delays.values()) / 86400, 2)
            if delays
            else None
        ),
    }


def analyze(db):
    """逐轮比对受保护分区与公开分区。成功翻完公开页不代表取得完整库存。"""
    paired, observations = Counter(), Counter()
    candidates, targets, locked_targets = [], set(), set()
    first, delays = {}, []
    badges = Counter()
    states = ("protected", "unprotected", "listed", "unknown")
    for sid, target, public, provider in _inventory_sources(db):
        usable = (
            public.get("displayable")
            and public.get("page_complete")
            and not public.get("private")
        )
        if usable and public.get("origin") in {"steam_public", "steamwebapi"}:
            candidates.append((sid, target, public))
        if usable and public.get("origin") == "steam_public":
            badges["eligible"] += 1
            counts = public.get("public_badges")
            if isinstance(counts, dict) and all(
                type(counts.get(name)) is int and counts[name] >= 0 for name in states
            ):
                badges["evaluated"] += 1
                badges["positive"] += counts["protected"] > 0
                for name in states:
                    badges[name] += counts[name]
        if not (
            public.get("origin") == "steam_public"
            and provider.get("origin") == "steamwebapi"
            and provider.get("complete")
        ):
            continue
        paired["selected"] += 1
        if not usable:
            paired["public_incomplete"] += 1
            continue
        if not public.get("scan_round") or public.get("scan_round") != provider.get(
            "scan_round"
        ):
            paired["round_mismatch"] += 1
            continue
        rows = _members(db, sid)
        visible, locked = rows["other"], rows["protected"]
        if not (_matches(visible, public) and _matches(locked, provider)):
            paired["membership_mismatch"] += 1
            continue
        paired["usable"] += 1
        targets.add(target)
        observations["public_all"] += len(visible)
        if public.get("declared_total") is not None:
            paired["public_declared"] += 1
            diff = public["declared_total"] - sum(visible.values())
            paired["positive_count_gap"] += diff > 0
            paired["gap_equals_locked_units"] += diff == sum(locked.values())
        if not locked:
            paired["provider_empty"] += 1
            continue
        locked_targets.add(target)
        paired["provider_positive"] += 1
        stamp = _time(provider)
        delays.append(abs((_time(public) - stamp).total_seconds()))
        observations["protected"] += len(locked)
        observations["public_when_positive"] += len(visible)
        observations["shared_ids"] += len(locked.keys() & visible.keys())
        for asset in locked:
            key = target, asset
            first[key] = min(first.get(key, stamp), stamp)

    def values(counts, keys):
        return {key: counts[key] for key in keys.split()}

    return {
        "snapshots": values(
            paired,
            "selected public_incomplete round_mismatch membership_mismatch usable "
            "provider_positive provider_empty public_declared positive_count_gap "
            "gap_equals_locked_units",
        ),
        "targets": len(targets),
        "positive_targets": len(locked_targets),
        "assets": values(
            observations, "public_all protected public_when_positive shared_ids"
        ),
        "public_badges": {
            "eligible_snapshots": badges["eligible"],
            "evaluated_snapshots": badges["evaluated"],
            "positive_snapshots": badges["positive"] if badges["evaluated"] else None,
            "asset_observations": {name: badges[name] for name in states}
            if badges["evaluated"]
            else None,
        },
        "unique_target_asset_pairs": len(first),
        "positive_time_gap_median_seconds": round(median(delays), 2)
        if delays
        else None,
        "positive_time_gap_max_seconds": round(max(delays), 2) if delays else None,
        "other_context_follow_up": {
            name: _follow_up(
                db,
                [
                    row
                    for row in candidates
                    if row[1] in locked_targets and row[2]["origin"] == name
                ],
                first,
            )
            for name in ("steam_public", "steamwebapi")
        },
        "independent_recall": None,
    }


def retained_summary(path: Path):
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return analyze(db)
