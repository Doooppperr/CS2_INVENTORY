"""按当前页读取可见库存，卡片和新增明细共用同一轮及北京自然日基线。"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta

from flask import current_app
from sqlalchemy import func
from sqlalchemy.orm import undefer

from .auth import can_inventory_diagnostics
from .database import db
from .entitlements import entitlement_state
from .extra_scans import AdminScanRun
from .inventory_access import initial_jobs, visible_scan_issues, visible_snapshots
from .inventory_metrics import card_metrics
from .inventory_timeline import _extra_snapshot, complete_extra_runs
from .inventory_views import inventory_sources, inventory_view
from .localization import localization_map
from .models import ScanJob, Snapshot, TargetAssetHistory, beijing_iso
from .observation import private_errors, scan_status_details
from .scheduling import as_utc
from .subscription_history import initial_assets


def _extra_candidates(histories):
    """按完成时间合并每日最后一轮。只为选中的当前轮及 1/7 日基线提取加扫载荷。"""
    run = AdminScanRun
    rank = func.row_number().over(
        partition_by=(run.target_id, func.date(func.substr(run.finished_at, 1, 19), "+8 hours")),
        order_by=(run.finished_at.desc(), run.id.desc()),
    ).label("position")
    ranked = complete_extra_runs().filter(run.target_id.in_(histories)).with_entities(
        run.id, run.target_id, run.finished_at, rank,
    ).subquery()
    days = defaultdict(dict)
    for row in db.session.query(ranked).filter(ranked.c.position == 1):
        days[row.target_id][date.fromisoformat(beijing_iso(row.finished_at)[:10])] = row
    result = {}
    for key, by_day in days.items():
        for regular in histories[key]:
            if regular.coverage not in ("ok", "complete"):
                continue
            day = date.fromisoformat(beijing_iso(regular.scanned_at)[:10])
            extra = by_day.get(day)
            if extra is None or (not isinstance(extra, Snapshot) and
                                 as_utc(regular.scanned_at) >= as_utc(extra.finished_at)):
                by_day[day] = regular
        today = max(by_day)
        if not isinstance(by_day[today], Snapshot):
            result[key] = [by_day[day] for day in (today, today - timedelta(days=1), today - timedelta(days=7))
                           if day in by_day]
    return result


def _merge_extras(histories, plans, latest):
    candidates = _extra_candidates(histories)
    if not candidates:
        return
    ids = [row.id for rows in candidates.values() for row in rows if not isinstance(row, Snapshot)]
    aliases = localization_map(current_app.config.get("ITEM_LANGUAGE", "schinese"))
    # 首次出现时间只影响当前受保护物品的正增量，不需要为每条历史加扫查一遍。
    seen = defaultdict(dict)
    compared = [key for key, rows in candidates.items() if len(rows) > 1]
    if compared:
        history = TargetAssetHistory
        records = db.session.query(history.target_id, history.asset_key, history.first_seen_at)
        for key, asset, stamp in records.filter(history.target_id.in_(compared)):
            if as_utc(stamp) <= as_utc(candidates[key][0].finished_at):
                seen[key][asset] = stamp
    extras = {}
    runs = AdminScanRun.query.options(undefer(AdminScanRun.payload_gzip)).filter(AdminScanRun.id.in_(ids))
    for run in runs.yield_per(10):
        first_seen = seen[run.target_id] if run.id == candidates[run.target_id][0].id else {}
        extras[run.id] = _extra_snapshot(run, aliases=aliases, seen=first_seen)
    for key, candidates_for_target in candidates.items():
        rows = [row if isinstance(row, Snapshot) else extras.get(row.id) for row in candidates_for_target]
        current, regular = rows[0], plans[key]
        if current is None:
            continue
        merged = inventory_sources(row for row in rows if row is not None)
        # 与详情一样，仅更新过的较新分区优先于该次完整加扫。
        for section, row in regular.sections.items():
            if row is regular.full:
                continue
            updated = regular.quality[row.id]["api_contexts"][section].get("scanned_at")
            if updated and as_utc(datetime.fromisoformat(updated)) > as_utc(current.scanned_at):
                merged.sections[section] = row
                merged.quality[row.id] = regular.quality[row.id]
                if section == "protected":
                    merged.baselines = regular.baselines
        plans[key], latest[key] = merged, current


def card_sources(ids, user):
    query = visible_snapshots(Snapshot.query, user, ids).filter(Snapshot.coverage.notin_(["failed", "private"]))
    state = entitlement_state(user)
    if state == "grace":
        query = query.filter(Snapshot.scanned_at <= user.activation_expires_at)
    elif state == "expired":
        query = query.filter(Snapshot.id == -1)
    histories = {key: [] for key in ids}
    for row in query.order_by(Snapshot.target_id, Snapshot.scanned_at.desc(), Snapshot.id.desc()):
        histories[row.target_id].append(row)
    plans = {key: inventory_sources(rows) for key, rows in histories.items()}
    latest = {key: rows[0] if rows else None for key, rows in histories.items()}
    if can_inventory_diagnostics(user):
        _merge_extras(histories, plans, latest)
    else:
        compared = [key for key, plan in plans.items() if plan.baselines]
        for key, assets in initial_assets(user, compared).items():
            plans[key].initial = assets
    return plans, latest


def _private_failure(issue):
    try:
        contexts = json.loads(issue.result_json or "{}").get("diagnostics", {}).get("api_contexts")
    except (ValueError, AttributeError):
        contexts = None
    if contexts:
        return all(contexts.get(section, {}).get("private") for section in ("protected", "other"))
    return private_errors((issue.error or "").split("; "))


def _public_state(snapshot, view, issue):
    # 失败仍保留上次可见库存，错误和时间均不读取共享目标的全局状态。
    status = "pending"
    stamp = success = error = None
    if snapshot:
        status = "ready" if snapshot.coverage in ("complete", "ok") else "partial"
        stamp = beijing_iso(snapshot.scanned_at)
        success = stamp if status == "ready" else view["last_complete_snapshot_at"]
    if issue:
        status, stamp = issue.status, beijing_iso(issue.finished_at)
        if status == "failed" and _private_failure(issue):
            status = "private"
        if status == "cancelled":
            status, error = "failed", "扫描已取消"
        elif status in {"private", "failed"}:
            error = "已私密" if status == "private" else "扫描失败"
    # 普通用户收到的响应会移除诊断字段。只传本次可见结果中需要提示的两种情况。
    if status in {"private", "failed"}:
        view["inventory_notice"] = status
    view.update(scan_status=status, last_error=error, updating=False, last_scan_at=stamp, last_success_at=success,
                **scan_status_details(status, last_error=error))


def card_inventories(targets, user):
    if not targets:
        return {}, {}
    ids = [target.id for target in targets]
    plans, latest = card_sources(ids, user)
    totals, growth = card_metrics(plans, latest)
    diagnostics = can_inventory_diagnostics(user)
    jobs = {}
    initial = {}
    current = entitlement_state(user) not in {"grace", "expired"}
    if diagnostics and current:
        pending = initial_jobs(user.id, ids).filter(ScanJob.status.in_(("queued", "running", "failed", "cancelled")))
        initial = {job.target_id: job for job in pending.with_entities(
            ScanJob.target_id, ScanJob.id, ScanJob.status, ScanJob.finished_at,
        )}
        query = db.session.query(func.max(ScanJob.id)).filter(ScanJob.target_id.in_(ids))
        jobs = {job.target_id: job for job in ScanJob.query.filter(ScanJob.id.in_(query.group_by(ScanJob.target_id)))}
    elif current:
        legacy = [t.id for t in targets if latest[t.id] is None and t.scan_status in {"private", "partial", "failed"}]
        issues = visible_scan_issues(user, ids, page_legacy_ids=legacy)
        rows = db.session.query(issues, ScanJob.id, ScanJob.kind, ScanJob.error, ScanJob.result_json).outerjoin(
            ScanJob, ScanJob.id == issues.c.job_id,
        )
        for row in rows:
            snapshot = latest[row.target_id]
            if row.status in {"queued", "running"}:
                initial[row.target_id] = row
            elif not snapshot or as_utc(row.finished_at) >= as_utc(snapshot.scanned_at):
                jobs[row.target_id] = row
                if row.kind == "initial":
                    initial[row.target_id] = row
    result = {}
    for target in targets:
        key = target.id
        snapshot, plan, job = latest[key], plans[key], jobs.get(key)
        view = inventory_view(key, None, include_items=False, sources=plan, totals=totals, growth=growth[key])
        if not diagnostics:
            _public_state(snapshot, view, job)
        else:
            view["diagnostics"] = dict(plan.last_quality)
            if job and job.result_json:
                view["diagnostics"]["last_job"] = json.loads(job.result_json).get("diagnostics", {})
            if snapshot and isinstance(snapshot.id, str):
                view["last_success_at"] = beijing_iso(snapshot.scanned_at)
                if not target.last_scan_at or as_utc(target.last_scan_at) <= as_utc(snapshot.scanned_at):
                    view["last_scan_at"] = view["last_success_at"]
                    if target.scan_status not in {"queued", "running", "scanning"}:
                        view.update(scan_status="ready", last_error=None, **scan_status_details("ready"))
        first = initial.get(key)
        if first and first.status in {"queued", "running"}:
            view.update(updating=True, initial_job_id=first.id, initial_scan_status=first.status)
        elif (first and first.finished_at and (not snapshot or as_utc(first.finished_at) >= as_utc(snapshot.scanned_at))
              and (not job or not job.finished_at or as_utc(first.finished_at) >= as_utc(job.finished_at))):
            view["initial_scan_status"] = first.status
        result[key] = snapshot, view
    return result, totals
