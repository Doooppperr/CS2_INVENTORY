"""订阅首扫只改变本人的基线。公共摘要和管理员的完整时间线均保持独立。"""
from __future__ import annotations

from datetime import date

from .analysis.archive import _assets, _changes, _holdings, pack, unpack, utc_time
from .api_inventory import API_POLICIES
from .database import db
from .inventory_views import _protected_changes, displayable
from .models import ScanJob, Snapshot, Subscription, SubscriptionScan, beijing_iso
from .observation import snapshot_quality
from .subscription_history import observed_identities


def _protected(quality):
    return bool(quality.get("source_policy") in API_POLICIES
                and quality.get("api_contexts", {}).get("protected", {}).get("complete"))


def _complete_assets(snapshot, quality):
    if snapshot.coverage not in ("complete", "ok") or not quality.get("comparable"):
        return None
    assets = _assets(snapshot.items)
    if assets is not None and sum(row[2] for row in assets.values()) == snapshot.total_items:
        return assets
    return None


def _bind_result(session, snapshot, quality):
    key = str(quality.get("scan_round") or "")
    if not key.isdecimal() or len(key) > 18:
        return
    job = session.get(ScanJob, int(key))
    if (not job or job.kind != "initial" or job.batch_id is not None or not job.requested_by
            or job.target_id != snapshot.target_id or job.steamid != snapshot.target.steamid):
        return
    link = (session.query(SubscriptionScan)
            .join(Subscription, Subscription.id == SubscriptionScan.subscription_id)
            .filter(SubscriptionScan.job_id == job.id, Subscription.user_id == job.requested_by,
                    Subscription.target_id == snapshot.target_id).one_or_none())
    if not link:
        return
    link.snapshot_id = snapshot.id
    # 首扫从零建立个人基线，绝不把全量持仓当成新增。归档不包含原始资产标识。
    report = {"at": utc_time(snapshot.scanned_at).isoformat(), "protected": _protected(quality)}
    if quality.get("source_policy") in API_POLICIES:
        contexts = quality.get("api_contexts", {})
        visible = {section for section in ("protected", "other") if displayable(contexts.get(section, {}))}
        if identities := observed_identities(snapshot, visible):
            report["identities"] = identities
    assets = _complete_assets(snapshot, quality)
    if assets is not None:
        report["holdings"] = _holdings(assets)
    link.report = pack(report)


def _next_round(session, link, snapshot, quality):
    """只校正首扫后紧邻的定时轮。之后本人与公共定时流使用相同基线。"""
    report = unpack(link.report)
    start = utc_time(report["at"])
    end = utc_time(snapshot.scanned_at)
    if end <= start:
        return report
    slot = snapshot.scheduled_slot
    signal = (report["protected"] and _protected(quality)
              and report.get("signal_slot", slot) == slot)
    change = ("holdings" in report and quality.get("comparable")
              and report.get("event_slot", slot) == slot)
    if not (signal or change):
        return report
    first = session.get(Snapshot, link.snapshot_id)
    first_quality = snapshot_quality(first)
    same = first_quality.get("source_policy") == quality.get("source_policy")
    if signal:
        comparable = same and first_quality.get("comparable")
        items = {}
        if comparable:
            for name, key, count in _protected_changes(snapshot, first):
                items.setdefault(key, {"name": name, "key": key, "count": 0})["count"] += count
        report["signal_slot"] = slot
        report["signal"] = {"scanned_at": beijing_iso(end),
                            "baseline_at": beijing_iso(start) if comparable else None,
                            "items": list(items.values())}
    if change:
        after = _complete_assets(snapshot, quality)
        if after is not None:
            before = _complete_assets(first, first_quality)
            gap = date.fromisoformat(beijing_iso(end)[:10]) - date.fromisoformat(beijing_iso(start)[:10])
            report["event_slot"] = slot
            report["event"] = [end.isoformat(),
                               _changes(before, after) if same and before is not None and gap.days <= 1 else None]
    link.report = pack(report)
    return report


def restore_subscription_rounds(session, link, rounds):
    """迁移只回放本订阅。黄锁分区和完整库存第一次可用的定时轮可能不同。"""
    for pair in rounds:
        if pair is None:
            # 未出现的键等待下一轮，显式空值表示历史轮已发生但不能还原，沿用公共摘要。
            report = unpack(link.report)
            if report["protected"]:
                report.setdefault("signal_slot", None)
            if "holdings" in report:
                report.setdefault("event_slot", None)
            link.report = pack(report)
            return
        report = _next_round(session, link, *pair)
        if ((not report["protected"] or "signal_slot" in report)
                and ("holdings" not in report or "event_slot" in report)):
            return


def record_subscription_scan(session, snapshot, quality):
    if quality.get("final") is not True:
        return
    if not snapshot.scheduled_slot:
        _bind_result(session, snapshot, quality)
        return
    links = (session.query(SubscriptionScan)
             .join(Subscription, Subscription.id == SubscriptionScan.subscription_id)
             .filter(Subscription.target_id == snapshot.target_id, SubscriptionScan.snapshot_id.is_not(None),
                     SubscriptionScan.report.is_not(None)))
    for link in links:
        _next_round(session, link, snapshot, quality)


def personal_reports(user_id, targets):
    """按当前订阅读取，不使用可复用的 Steam 目标编号作为授权凭据。"""
    if not user_id or not targets:
        return {}
    rows = (db.session.query(Subscription.target_id, SubscriptionScan.report)
            .join(SubscriptionScan, Subscription.id == SubscriptionScan.subscription_id)
            .filter(Subscription.user_id == user_id, Subscription.target_id.in_(targets),
                    SubscriptionScan.report.is_not(None)))
    return {tid: unpack(blob) for tid, blob in rows}
