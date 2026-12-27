from __future__ import annotations

import gzip
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from flask import current_app
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError

from .database import db
from .entitlements import (
    can_add_monitor,
    cleanup_lifecycle,
    entitlement_state,
    lock_user,
    protected_snapshot_ids,
    state_allows_monitor_write,
)
from .localization import (
    canonicalize_unified,
    has_han,
    localization_map,
    queue_localization_job,
)
from .models import (
    BEIJING_TIMEZONE,
    DailyObservation,
    QuotaUsage,
    ScanJob,
    Snapshot,
    SnapshotItem,
    SteamTarget,
    Subscription,
    SubscriptionScan,
    SystemState,
    TargetAssetHistory,
    User,
    beijing_iso,
    utcnow,
)
from .observation import (
    evidence_observation,
    private_errors,
    quality_messages,
    reliable_id,
    row_evidence,
    scan_status_details,
    snapshot_quality,
)
from .scheduling import SCHEDULED_ROUNDS
from .subscription_history import initial_assets
from .unified import evidence_json, public_payload

STEAMID_RE = re.compile(r"^7656119\d{10}$")


def state_get(key: str, default: str = "") -> str:
    row = db.session.get(SystemState, key)
    return row.value if row else default


def state_set(key: str, value: str) -> None:
    row = db.session.get(SystemState, key)
    if row:
        row.value = value
    else:
        db.session.add(SystemState(key=key, value=value))


def maintenance_active() -> bool:
    return state_get("maintenance", "0") == "1"


def ensure_mutation_allowed(user: User | None) -> tuple[dict, int] | None:
    if maintenance_active() and (not user or user.role != "admin"):
        return {"error": "每日库存维护进行中，当前为只读模式", "maintenance": True}, 423
    return None


def target_label(target: SteamTarget) -> str:
    return f"{target.persona_name} ({target.steamid})" if target.persona_name else target.steamid


def latest_snapshot(target_id: int) -> Snapshot | None:
    return (
        Snapshot.query.filter_by(target_id=target_id).filter(Snapshot.coverage.notin_(["failed", "private"]))
        .order_by(Snapshot.scanned_at.desc(), Snapshot.id.desc())
        .first()
    )


def snapshot_public(snapshot: Snapshot, *, include_items: bool = True, totals=None) -> dict:
    quality = snapshot_quality(snapshot)
    quality["messages"] = quality_messages(quality.get("reason_codes", []))
    data = {
        "id": snapshot.id,
        "total_items": snapshot.total_items,
        "item_types": snapshot.item_types,
        "coverage": snapshot.coverage,
        "scanned_at": beijing_iso(snapshot.scanned_at),
        "elapsed_ms": snapshot.elapsed_ms,
        "errors": json.loads(snapshot.errors_json or "[]"),
        "quality": quality,
    }
    if getattr(snapshot, "scheduled_slot", None):
        data["scan_source"] = "scheduled"
    elif isinstance(snapshot.id, str) and snapshot.id.startswith("a:"):
        data["scan_source"] = "extra"
    if include_items:
        rows = Counter()
        newest_discovery: dict[tuple[str, bool], float] = {}
        for item in snapshot.items:
            key = (item.name, bool(item.is_trade_protected))
            rows[key] += item.amount
            seen = item.first_seen_at or snapshot.scanned_at
            seen_key = _datetime_sort_key(seen)
            current = newest_discovery.get(key)
            if current is None or seen_key > current:
                newest_discovery[key] = seen_key
        ordered_groups = sorted(
            rows,
            key=lambda key: (
                -int(key[1]),
                -newest_discovery[key],
                key[0].casefold(),
            ),
        )
        data["items"] = [
            {
                "name": name,
                "count": rows[(name, is_trade_protected)],
                "is_trade_protected": is_trade_protected,
            }
            for name, is_trade_protected in ordered_groups
        ]
    if quality.get("source_policy") in {"api_only_v1", "api_preferred_v2"}:
        from .inventory_views import inventory_view
        view = inventory_view(snapshot.target_id, None, rows=[snapshot], include_items=include_items, totals=totals)
        data["inventory_sections"] = view["inventory_sections"]
        data["sections_same_complete_round"] = view["sections_same_complete_round"]
        if not quality.get("comparable"):
            data["total_items"] = None
            data["item_types"] = None
    return data


def _datetime_sort_key(value: datetime) -> float:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def target_public(target: SteamTarget, *, include_latest: bool = True, user=None) -> dict:
    if user:
        counts = {target.id: len(target.subscriptions)}
        return target_cards([target], user, counts, include_latest=include_latest)[0]
    snapshot = latest_snapshot(target.id) if include_latest else None
    return target_card_fields(target, snapshot, len(target.subscriptions))


def target_card_fields(target, snapshot, subscriber_count, *, include_latest=True, totals=None):
    return {
        "id": target.id,
        "updating": target.scan_status in {"queued", "running", "scanning"},
        "steamid": target.steamid,
        "persona_name": target.persona_name,
        "label": target_label(target),
        "scan_status": target.scan_status,
        **scan_status_details(target.scan_status, snapshot_quality(snapshot) if snapshot else None, target.last_error),
        "last_scan_at": beijing_iso(target.last_scan_at),
        "last_success_at": beijing_iso(target.last_success_at),
        "last_error": target.last_error,
        "latest": snapshot_public(snapshot, include_items=False, totals=totals) if include_latest and snapshot else None,
        "subscriber_count": subscriber_count,
    }


def target_cards(targets, user, counts, *, include_latest=True):
    """Build inventory and scan state for the viewer, regardless of the selected subscriber."""
    from .inventory_cards import card_inventories

    inventories, totals = card_inventories(targets, user)
    cards = []
    for target in targets:
        snapshot, fields = inventories[target.id]
        card = target_card_fields(target, snapshot, counts[target.id], include_latest=include_latest, totals=totals)
        card.update(fields)
        cards.append(card)
    return cards


def monitor_cards(subscriptions, user, *, include_latest=True):
    if not subscriptions:
        return []
    ids = [sub.target_id for sub in subscriptions]
    entries = (db.session.query(SteamTarget, func.count(Subscription.id))
               .join(Subscription, Subscription.target_id == SteamTarget.id)
               .filter(SteamTarget.id.in_(ids)).group_by(SteamTarget.id))
    targets, counts = {}, {}
    for target, count in entries:
        targets[target.id], counts[target.id] = target, count
    cards = target_cards([targets[key] for key in ids], user, counts, include_latest=include_latest)
    for sub, card in zip(subscriptions, cards):
        name, steamid = card["persona_name"], card["steamid"]
        card["remark"] = sub.remark
        if sub.remark:
            card["label"] = f"{sub.remark} -（{name}）- {steamid}" if name else f"{sub.remark} - {steamid}"
        else:
            card["label"] = f"{name} - {steamid}" if name else steamid
    return cards


def monitor_public(subscription: Subscription, user: User, *, include_latest: bool = True) -> dict:
    return monitor_cards([subscription], user, include_latest=include_latest)[0]


def queue_job(target: SteamTarget, *, kind: str, requested_by: int | None = None, batch_id: int | None = None) -> ScanJob:
    # SQLite 写锁覆盖检查与插入，跨进程防止并发重复入队。
    db.session.execute(update(SteamTarget).where(SteamTarget.id == target.id).values(persona_name=SteamTarget.persona_name))
    # 私查不发布到共享仓库，也不能代替订阅者的首次扫描。
    private = kind in {"manual", "instant"}
    # 新订阅已经在 add_monitor 内按用户去重，不能复用其他人或退订前的首扫。
    if kind != "initial" or requested_by is None:
        existing = ScanJob.query.filter(
            ScanJob.target_id == target.id, ScanJob.status.in_(["queued", "running"]),
            ScanJob.kind == kind, ScanJob.batch_id == batch_id,
        ).first()
        if existing:
            return existing
    job = ScanJob(
        target_id=target.id,
        steamid=target.steamid,
        requested_by=requested_by,
        batch_id=batch_id,
        kind=kind,
    )
    db.session.add(job)
    if not private:
        target.scan_status = "queued"
    return job


def add_monitor(user: User, steamid: str) -> tuple[SteamTarget, ScanJob | None, bool]:
    steamid = steamid.strip()
    if not STEAMID_RE.fullmatch(steamid):
        raise ValueError("请输入有效的 SteamID64")
    user_id = user.id
    lock_user(user_id)
    db.session.refresh(user)
    target = SteamTarget.query.filter_by(steamid=steamid).first()
    existing_subscription = (
        Subscription.query.filter_by(user_id=user_id, target_id=target.id).first()
        if target else None
    )
    if existing_subscription:
        state = entitlement_state(user)
        if state in {"grace", "expired"}:
            raise PermissionError("当前账号为只读或已过期，请先重新激活")
        return target, None, False
    allowed, reason = can_add_monitor(user)
    if not allowed:
        raise OverflowError(reason or "当前账号不能添加监控")
    created = False
    if target is None:
        target = SteamTarget(steamid=steamid)
        db.session.add(target)
        try:
            db.session.flush()
            created = True
        except IntegrityError:
            db.session.rollback()
            target = SteamTarget.query.filter_by(steamid=steamid).first()
            if target is None:
                raise
    subscription = Subscription(user_id=user_id, target_id=target.id)
    db.session.add(subscription)
    job = queue_job(target, kind="initial", requested_by=user_id)
    db.session.flush()
    db.session.add(SubscriptionScan(subscription_id=subscription.id, job_id=job.id))
    db.session.commit()
    return target, job, created


def delete_monitor(user: User, target: SteamTarget) -> bool:
    lock_user(user.id)
    db.session.refresh(user)
    if not state_allows_monitor_write(user):
        raise PermissionError("套餐到期宽限期为只读状态，不能删除监控")
    subscription = Subscription.query.filter_by(user_id=user.id, target_id=target.id).first()
    if not subscription and user.role != "admin":
        raise LookupError("监控不存在")
    if subscription:
        db.session.delete(subscription)
        db.session.flush()
    remaining = Subscription.query.filter_by(target_id=target.id).count()
    deleted_target = remaining == 0
    if deleted_target:
        db.session.delete(target)
    db.session.commit()
    return deleted_target


def restore_target_after_unsubscribe(target):
    if target.scan_status not in {"queued", "running", "scanning"}:
        return
    active = ScanJob.query.filter(
        ScanJob.target_id == target.id, ScanJob.status.in_(("queued", "running")),
        ScanJob.kind.notin_(("manual", "instant")),
    ).first()
    if not active:
        target.scan_status = "ready" if target.last_success_at else "pending"


def delete_user_account(user: User) -> int:
    """Permanently delete a user and targets that only they subscribed to."""
    targets = list({subscription.target for subscription in user.subscriptions})
    # 删除用户会把 requested_by 置空，先结束其首扫，避免共享仓库留下无主的付费任务。
    affected = set()
    for job in ScanJob.query.filter(ScanJob.requested_by == user.id, ScanJob.kind == "initial",
                                    ScanJob.status.in_(("queued", "running"))):
        job.status, job.finished_at = "cancelled", utcnow()
        affected.add(job.target_id)
    db.session.delete(user)
    db.session.flush()
    deleted_targets = 0
    for target in targets:
        if Subscription.query.filter_by(target_id=target.id).count() == 0:
            db.session.delete(target)
            deleted_targets += 1
        elif target.id in affected:
            restore_target_after_unsubscribe(target)
    db.session.commit()
    return deleted_targets


def store_snapshot(target: SteamTarget, unified: dict) -> Snapshot | None:
    scanned_at = utcnow()
    status = unified.get("_scan_status") or (
        "private" if private_errors(unified.get("errors") or []) else
        "failed" if unified.get("coverage") == "failed" else
        "ready" if unified.get("coverage") in {"ok", "complete"} else "partial"
    )
    target.last_scan_at = scanned_at
    target.scan_status = status
    target.last_error = {"private": "已私密", "failed": "扫描失败，保留上次有效库存",
                         "partial": "数据不完整，缺失物品尚未确认移除"}.get(status)
    reasons = quality_messages((unified.get("_quality") or {}).get("reason_codes", []))
    if status == "partial" and reasons:
        target.last_error = "；".join(reasons)
    if status in {"private", "failed"}:
        return None
    from .api_inventory import API_POLICIES
    from .inventory_access import snapshot_slot

    quality = unified.get("_quality") or {}
    slot = snapshot_slot(target, quality)
    api_round = quality.get("source_policy") in API_POLICIES
    history = {row.asset_key: row for row in TargetAssetHistory.query.filter_by(target_id=target.id)}

    # 定时轮的“首次见到”只能由定时轮更新。其他人的首扫及中间进度不能
    # 把本人下一轮才见到的新增改判为回流。旧非 API 采样仍用上次快照补充身份。
    previous = None if api_round else latest_snapshot(target.id)
    previous_seen = {
        item.asset_key: (item.first_seen_at or previous.scanned_at)
        for item in previous.items
        if evidence_observation(row_evidence(item)) == "live"
    } if previous else {}
    previous_seen.update({key: row.first_seen_at for key, row in history.items()})
    language = current_app.config.get("ITEM_LANGUAGE", "schinese")
    unresolved_count = canonicalize_unified(target, unified, language=language)
    public = public_payload(unified, scanned_at=beijing_iso(scanned_at))
    blob = gzip.compress(json.dumps(public, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if slot:
        # A retried batch supersedes its earlier result without removing admin history.
        Snapshot.query.filter_by(target_id=target.id, scheduled_slot=slot).update({"scheduled_slot": None})
    snapshot = Snapshot(
        scheduled_slot=slot,
        target_id=target.id,
        total_items=unified["total_items"],
        item_types=unified["item_types"],
        coverage="complete" if status == "ready" else "degraded" if unified.get("errors") else "partial",
        elapsed_ms=unified["elapsed_ms"],
        errors_json=json.dumps(unified.get("errors") or [], ensure_ascii=False),
        payload_gzip=blob,
        scanned_at=scanned_at,
    )
    db.session.add(snapshot)
    db.session.flush()
    for asset in unified.get("_assets") or []:
        asset.setdefault("observation", "live")
        key = asset["asset_key"]
        first_seen = previous_seen.get(key, scanned_at)
        if (slot or not api_round) and reliable_id(key) and asset.get("observation") == "live":
            if key in history:
                history[key].last_seen_at = scanned_at
            else:
                history[key] = TargetAssetHistory(target_id=target.id, asset_key=key,
                    first_seen_at=first_seen, last_seen_at=scanned_at)
                db.session.add(history[key])
        db.session.add(SnapshotItem(
            snapshot_id=snapshot.id,
            asset_key=asset["asset_key"],
            name=asset["name"],
            raw_name=asset.get("raw_name") or asset["name"],
            classid=str(asset.get("classid") or ""),
            instanceid=str(asset.get("instanceid") or "0"),
            name_localized=bool(asset.get("name_localized", False)),
            amount=int(asset.get("amount", 1)),
            evidence_json=evidence_json(asset),
            first_seen_at=previous_seen.get(asset["asset_key"], scanned_at),
            is_trade_protected=bool(asset.get("is_trade_protected", False)),
        ))
    if (unified.get("_quality") or {}).get("source_policy") not in {"api_only_v1", "api_preferred_v2"}:
        queue_localization_job(snapshot, target, unresolved_count, language=language)
    if status == "ready" or (unified.get("_quality") or {}).get("source_policy") not in {"api_only_v1", "api_preferred_v2"}:
        target.last_success_at = snapshot.scanned_at
    target.last_scan_at = snapshot.scanned_at

    from .analysis import archive_snapshot
    from .subscription_scans import record_subscription_scan
    db.session.flush()
    archive_snapshot(snapshot)
    record_subscription_scan(db.session, snapshot, quality)
    return snapshot


def snapshot_diff(current: Snapshot, previous: Snapshot | None, *, user=None) -> dict:
    policies = {snapshot_quality(row).get("source_policy", "legacy") for row in (current, previous) if row}
    if policies & {"api_only_v1", "api_preferred_v2"} and (len(policies) > 1 or not snapshot_quality(current).get("comparable")
                                      or (previous and not snapshot_quality(previous).get("comparable"))):
        return {"from_snapshot_id": previous.id if previous else None, "to_snapshot_id": current.id,
                "added": [], "removed": [], "changed": [], "reappeared": [], "pending": [], "unconfirmed": [],
                "historical_closed": [], "comparable": False, "removal_comparable": False,
                "baseline_only": True, "comparison_note": "仅比较同口径的完整 API 快照", "note": ""}
    current_rows = {row.asset_key: row for row in current.items}
    previous_rows = {row.asset_key: row for row in previous.items} if previous else {}
    aliases = localization_map(current_app.config.get("ITEM_LANGUAGE", "schinese"))
    for asset_key in set(current_rows) & set(previous_rows):
        current_row = current_rows[asset_key]
        previous_row = previous_rows[asset_key]
        if current_row.name == previous_row.name:
            continue
        if current_row.name_localized or has_han(current_row.name):
            aliases[previous_row.raw_name or previous_row.name] = current_row.name
            aliases[previous_row.name] = current_row.name
        elif previous_row.name_localized or has_han(previous_row.name):
            aliases[current_row.raw_name or current_row.name] = previous_row.name
            aliases[current_row.name] = previous_row.name

    def stable_name(row: SnapshotItem) -> str:
        return aliases.get(row.raw_name or row.name) or aliases.get(row.name) or row.name

    current_counts = Counter()
    previous_counts = Counter()
    for row in current_rows.values():
        current_counts[stable_name(row)] += row.amount
    for row in previous_rows.values():
        previous_counts[stable_name(row)] += row.amount
    new_counts, returns, confirmed_missing, closed_history = Counter(), Counter(), Counter(), Counter()
    uncertain, missing = {}, {}
    current_verified = current.coverage in {"ok", "complete"} and snapshot_quality(current).get("comparable", False)
    complete = bool(previous and current_verified and previous.coverage in {"ok", "complete"}
                    and snapshot_quality(previous).get("comparable", False))
    history = {row.asset_key: row.first_seen_at for row in TargetAssetHistory.query.filter_by(target_id=current.target_id)}
    if previous:
        first = initial_assets(user, [current.target_id]).get(current.target_id)
        for key, row in current_rows.items():
            if key in previous_rows:
                continue
            name = stable_name(row)
            evidence = row_evidence(row)
            if not reliable_id(key) or evidence_observation(evidence) != "live":
                uncertain[key] = row
                continue
            seen = history.get(key, row.first_seen_at or current.scanned_at)
            if (_datetime_sort_key(seen) <= _datetime_sort_key(previous.scanned_at)
                    or (first and first.seen_by(key, previous.scanned_at))):
                returns[name] += row.amount
            else:
                new_counts[name] += row.amount
        for key, row in previous_rows.items():
            if key not in current_rows:
                # 旧基线整体不完整，不否定其中已经实时确认过的单件资产。
                # 本次完整实时库存足以核验这些资产的缺失，无需等待旧基线升级。
                if current_verified:
                    counts = (confirmed_missing if reliable_id(key)
                              and evidence_observation(row_evidence(row)) == "live" else closed_history)
                    counts[stable_name(row)] += row.amount
                else:
                    missing[key] = row
    removed, changed = [], []
    for name in sorted(set(current_counts) | set(previous_counts)):
        before, after = previous_counts[name], current_counts[name]
        if not previous or before == after:
            continue
        if complete and not after and before:
            removed.append({"name": name, "count": before})
        elif complete and before and after and before != after:
            changed.append({"name": name, "before": before, "after": after, "delta": after - before})
    def rows(counts):
        return [{"name": name, "count": amount} for name, amount in sorted(counts.items()) if amount]

    def pending_rows(candidates):
        if not candidates:
            return []
        # 仅查询本目标、当前时间以前的候选资产；读取对比接口不调用外部 API、不续期。
        evidence_rows = db.session.query(Snapshot.scanned_at, SnapshotItem.asset_key, SnapshotItem.evidence_json).join(
            SnapshotItem, SnapshotItem.snapshot_id == Snapshot.id).filter(
            Snapshot.target_id == current.target_id, Snapshot.scanned_at <= current.scanned_at,
            SnapshotItem.asset_key.in_(list(candidates))).order_by(Snapshot.scanned_at).all()
        first_observed, last_live = {}, {}
        for scanned_at, key, evidence in evidence_rows:
            first_observed.setdefault(key, scanned_at)
            try:
                parsed = json.loads(evidence or "{}")
            except (TypeError, ValueError):
                parsed = {}
            if isinstance(parsed, dict) and evidence_observation(parsed) == "live":
                last_live[key] = scanned_at
        scan_times = [r[0] for r in db.session.query(Snapshot.scanned_at).filter(
            Snapshot.target_id == current.target_id, Snapshot.scanned_at <= current.scanned_at).order_by(Snapshot.scanned_at)]
        groups = {}
        for key, row in candidates.items():
            confirmed_at = last_live.get(key)
            since = (next((t for t in scan_times if _datetime_sort_key(t) > _datetime_sort_key(confirmed_at)), current.scanned_at)
                     if confirmed_at else first_observed.get(key, previous.scanned_at))
            name = stable_name(row)
            group = groups.setdefault(name, {"name": name, "count": 0, "since": since, "confirmed": confirmed_at})
            group["count"] += row.amount
            if _datetime_sort_key(since) < _datetime_sort_key(group["since"]):
                group["since"] = since
            if confirmed_at and (not group["confirmed"] or _datetime_sort_key(confirmed_at) < _datetime_sort_key(group["confirmed"])):
                group["confirmed"] = confirmed_at
        return [{"name": g["name"], "count": g["count"], "pending_since": beijing_iso(g["since"]),
                 "last_confirmed_at": beijing_iso(g["confirmed"]),
                 "pending_days": max(0, int((_datetime_sort_key(current.scanned_at) - _datetime_sort_key(g["since"])) // 86400))}
                for _, g in sorted(groups.items())]

    if not complete and current_verified:
        removed = rows(confirmed_missing)
    comparison_note = ("本次完整库存已逐件核验历史实时资产；旧基线未核实的观察单独结束，不计为确定移除。"
                       if current_verified and not complete else
                       "两次库存均已通过校验。" if complete else
                       "本次仍有待核验项；持续未见显示起始时间，不据此推断卖出或移除。")
    return {"from_snapshot_id": previous.id if previous else None, "to_snapshot_id": current.id,
            "added": rows(new_counts), "removed": removed, "changed": changed,
            "reappeared": rows(returns), "unconfirmed": pending_rows(missing) if not current_verified else [],
            "pending": pending_rows(uncertain), "historical_closed": rows(closed_history),
            "removal_comparable": bool(previous and current_verified), "comparison_note": comparison_note,
            "comparable": complete, "baseline_only": previous is None,
            "note": "首次发现不等于买入；再次出现可能来自组件取出或此前漏扫。"}



def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def prune_expired() -> dict:
    """分层保留：48 小时内全保留；更早的每个（目标, 北京自然日）只留当日最后一张；按配置天数截止。"""
    now = _aware_utc(utcnow())
    cutoff = now - timedelta(days=current_app.config["SNAPSHOT_RETENTION_DAYS"])
    protected = protected_snapshot_ids()
    recent_cutoff = now - timedelta(hours=48)

    expired_jobs = ScanJob.query.filter(ScanJob.expires_at.is_not(None), ScanJob.expires_at < now).all()

    keep_ids: set[int] = set(protected)
    # 首扫属于订阅者自己。即便多人同天添加同一仓库，也要分别保留其对比基线。
    initial_ids = {key for (key,) in db.session.query(SubscriptionScan.snapshot_id)
                   .filter(SubscriptionScan.snapshot_id.is_not(None))}
    from .inventory_views import (
        complete_snapshot,
        is_api_snapshot,
        section_snapshot_ids,
    )
    recent_rows = Snapshot.query.order_by(Snapshot.scanned_at.desc(), Snapshot.id.desc()).all()
    by_target = {}
    for row in recent_rows:
        by_target.setdefault(row.target_id, []).append(row)
    for history in by_target.values():
        # A newer private or in-progress scan cannot displace the public display dependencies.
        scheduled = [row for row in history if row.scheduled_slot]
        personal = []
        for row in history:
            if row.id not in initial_ids:
                continue
            if _aware_utc(row.scanned_at) >= cutoff:
                keep_ids.add(row.id)
            else:
                # 超期仅保留个人展示仍依赖的完整结果和分区。
                personal.append([item for item in history if item.scheduled_slot or item.id == row.id])
        for rows in (history, scheduled, *personal):
            keep_ids.update(section_snapshot_ids(rows))
            full = complete_snapshot([row for row in rows if is_api_snapshot(row)])
            if full:
                keep_ids.add(full.id)
    stale_snapshots: list[Snapshot] = []
    old_snapshot_ids = {
        row[0]
        for row in db.session.query(Snapshot.id).filter(Snapshot.scanned_at < cutoff).all()
    }
    target_ids = [
        row[0]
        for row in db.session.query(Snapshot.target_id).filter(Snapshot.scanned_at < recent_cutoff).distinct().all()
    ]
    for target_id in target_ids:
        rows = (
            Snapshot.query.filter(Snapshot.target_id == target_id, Snapshot.scanned_at < recent_cutoff)
            .order_by(Snapshot.scanned_at.asc(), Snapshot.id.asc())
            .all()
        )
        last_of_day: dict[str, Snapshot] = {}
        last_complete_of_day: dict[tuple, Snapshot] = {}
        for row in rows:
            if row.id in old_snapshot_ids:
                continue
            local_day = _aware_utc(row.scanned_at).astimezone(BEIJING_TIMEZONE).date().isoformat()
            last_of_day[local_day] = row
            if is_api_snapshot(row) and snapshot_quality(row).get("comparable") and row.coverage == "complete":
                policy = snapshot_quality(row).get("source_policy")
                last_complete_of_day[local_day, policy] = row
                if row.scheduled_slot:
                    last_complete_of_day[local_day, policy, "published"] = row
        keep_ids.update(row.id for row in last_of_day.values())
        keep_ids.update(row.id for row in last_complete_of_day.values())
        # 48 小时至快照保留上限：仅保留每个（目标, 北京自然日）的最后一张。
        stale_snapshots.extend(
            row
            for row in rows
            if row.id not in keep_ids
        )
    # 超过 按配置天数截止：早于 cutoff 的行一律过期（受保护快照除外）。
    expired_snapshots = [
        row
        for row in Snapshot.query.filter(Snapshot.id.in_(old_snapshot_ids)).all()
        if row.id not in keep_ids
    ]
    seen_ids = {row.id for row in stale_snapshots}
    stale_snapshots.extend(row for row in expired_snapshots if row.id not in seen_ids)

    for row in stale_snapshots + expired_jobs:
        db.session.delete(row)
    db.session.commit()
    day_cutoff = (now.astimezone(BEIJING_TIMEZONE).date() - timedelta(days=7)).isoformat()
    from .protected_feed import prune_scan_signals
    prune_scan_signals(day_cutoff)
    DailyObservation.query.filter(DailyObservation.day < day_cutoff).delete(synchronize_session=False)
    db.session.commit()
    lifecycle = cleanup_lifecycle()
    return {"snapshots": len(stale_snapshots), "jobs": len(expired_jobs), "lifecycle": lifecycle}


def billing_period_start(now: datetime | None = None) -> datetime:
    now = now or utcnow()
    year, month = now.year, now.month
    if now.day < 25:
        month -= 1
        if month == 0:
            month, year = 12, year - 1
    return datetime(year, month, 25, tzinfo=timezone.utc)


def effective_billing_period(now: datetime) -> tuple[datetime, str]:
    """优先采用供应商有效订阅起点；自然月 month 字段不是账期扣费。"""
    try:
        official = json.loads(state_get("official_quota_json", "{}"))
        payload = official.get("payload") if isinstance(official, dict) and official.get("available") else None
        if isinstance(payload, dict):
            start = datetime.fromisoformat(str(payload.get("subscriptionstart", "")).replace("Z", "+00:00"))
            end = datetime.fromisoformat(str(payload.get("subscriptionuntil", "")).replace("Z", "+00:00"))
            start, end = _aware_utc(start), _aware_utc(end)
            if start <= now < end:
                return start.astimezone(timezone.utc), "provider_subscription"
    except (ValueError, TypeError):
        pass
    return billing_period_start(now), "legacy_25th_estimate"


def quota_status() -> dict:
    now = utcnow()
    daily_start = now.astimezone(BEIJING_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    period_start, period_source = effective_billing_period(now)
    monthly = db.session.query(func.coalesce(func.sum(QuotaUsage.credits), 0)).filter(
        QuotaUsage.endpoint == "inventory", QuotaUsage.used_at >= period_start
    ).scalar()
    daily = db.session.query(func.coalesce(func.sum(QuotaUsage.credits), 0)).filter(
        QuotaUsage.endpoint == "inventory", QuotaUsage.used_at >= daily_start
    ).scalar()
    billing_budget = current_app.config["INVENTORY_MONTHLY_BUDGET"]
    billing_used = int(monthly or 0)
    billing_remaining = max(0, billing_budget - billing_used)
    warning_reserve = current_app.config["INVENTORY_RESERVE"]
    critical_reserve = current_app.config["INVENTORY_CRITICAL_RESERVE"]
    if billing_remaining <= critical_reserve:
        warning_level = "critical"
    elif billing_remaining <= warning_reserve:
        warning_level = "warning"
    else:
        warning_level = "normal"
    return {
        "daily_used": int(daily or 0),
        "daily_budget": current_app.config["INVENTORY_DAILY_BUDGET"],
        "daily_budget_enforced": False,
        "billing_used": billing_used,
        "billing_period_start": beijing_iso(period_start),
        "billing_period_source": period_source,
        "billing_budget": billing_budget,
        "billing_remaining": billing_remaining,
        "billing_budget_enforced": False,
        "reserve": warning_reserve,
        "warning_reserve": warning_reserve,
        "critical_reserve": critical_reserve,
        "warning_level": warning_level,
        "estimated_credits_per_scan": (
            current_app.config["REQUESTS_PER_SCAN"]
            * current_app.config["INVENTORY_CREDITS_PER_REQUEST"]
        ),
        "scheduled_scans_per_day": len(SCHEDULED_ROUNDS),
        "scheduled_scan_hours_beijing": [hour for hour, _, _ in SCHEDULED_ROUNDS],
        "estimated_scheduled_credits_per_target_day": (
            len(SCHEDULED_ROUNDS) * current_app.config["REQUESTS_PER_SCAN"]
            * current_app.config["INVENTORY_CREDITS_PER_REQUEST"]
        ),
    }


def quota_allows_scan(*, admin: bool = False) -> bool:
    # Provider limits and reserve thresholds are observability-only. The worker
    # continues scheduled, initial and administrator jobs at every warning level.
    return True
