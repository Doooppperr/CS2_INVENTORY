"""Administrator-only plans, previews and short-lived scan results."""
from __future__ import annotations

import gzip
import json
import re
import zlib
from datetime import timedelta

from flask import Blueprint, abort, current_app, jsonify, request
from sqlalchemy import func
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import undefer

from .auth import can_inventory_diagnostics, require_csrf, super_admin_required
from .database import db
from .extra_scans import AdminScanPlan, AdminScanRun, enqueue_private_run
from .inventory_timeline import complete_extra_runs
from .models import SteamTarget, beijing_iso, utcnow
from .observation import reliable_id
from .scheduling import BASE_TIMES

admin_scans_bp = Blueprint("admin_scans", __name__, url_prefix="/api/admin/scan-plans")


def _ids(values):
    if not isinstance(values, list) or not values or any(
        type(v) is not int or not 0 < v < 2**63 for v in values
    ):
        abort(400, description="请选择有效的仓库")
    ids = list(dict.fromkeys(values))
    if len(ids) > 500:
        abort(400, description="单次最多设置 500 个仓库")
    return ids


def _settings(data, now):
    mode = data.get("mode")
    interval, times, expires = None, [], None
    if mode == "interval":
        interval = data.get("interval_minutes")
        if type(interval) is not int or not 15 <= interval <= 1440:
            abort(400, description="间隔须为 15 至 1440 分钟的整数")
    elif mode == "fixed":
        raw = data.get("times")
        if not isinstance(raw, list) or not raw or any(
            not isinstance(t, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t)
            for t in raw
        ):
            abort(400, description="请填写北京时间 HH:MM")
        times = sorted(set(raw).difference(BASE_TIMES))
        minutes = [int(t[:2]) * 60 + int(t[3:]) for t in times]
        # 定点模式同样约束跨午夜的相邻两次加扫。
        if minutes and any(b - a < 15 for a, b in zip(minutes, minutes[1:] + [minutes[0] + 1440])):
            abort(400, description="两次定点加扫至少间隔 15 分钟")
        if not times:
            mode = "default"
    elif mode != "default":
        abort(400, description="无效的扫描模式")
    duration = data.get("duration_minutes")
    if duration is not None and mode != "default":
        if type(duration) is not int or duration <= 0:
            abort(400, description="临时加速时长须为正整数分钟")
        try:
            expires = now + timedelta(minutes=duration)
            beijing_iso(expires)
        except OverflowError:
            abort(400, description="临时加速时长超出范围")
    return dict(mode=mode, interval_minutes=interval, times=times, started_at=now, expires_at=expires)


def _run_json(run):
    if run is None:
        return None
    return dict(id=run.id, target_id=run.target_id, status=run.status, credits=run.credits,
                scheduled_at=beijing_iso(run.scheduled_at), started_at=beijing_iso(run.started_at),
                finished_at=beijing_iso(run.finished_at), error=run.error,
                total_items=run.total_items, item_types=run.item_types, coverage=run.coverage)


def _protected_items(run):
    """A bad archive must not replace the regular counts or break other cards."""
    try:
        assets = json.loads(gzip.decompress(run.payload_gzip))
        if not isinstance(assets, list):
            return None
        seen = set()
        total = protected = 0
        for asset in assets:
            if not isinstance(asset, dict):
                return None
            key = str(asset.get("asset_key") or "")
            amount = int(asset.get("amount", 1))
            if not reliable_id(key) or key in seen or amount <= 0 or not asset.get("name"):
                return None
            seen.add(key)
            total += amount
            if asset.get("is_trade_protected"):
                protected += amount
        return protected if total == run.total_items else None
    except (OSError, EOFError, zlib.error, TypeError, ValueError, OverflowError):
        return None


def _recent_successes(ids, include_counts):
    run = AdminScanRun
    rank = func.row_number().over(
        partition_by=run.target_id, order_by=(run.finished_at.desc(), run.id.desc()),
    ).label("position")
    ranked = complete_extra_runs().filter(run.target_id.in_(ids)).with_entities(run.id, rank).subquery()
    recent = run.query.join(ranked, run.id == ranked.c.id).filter(ranked.c.position == 1)
    if include_counts:
        # Fetch only one payload per visible target, in the same SQL query.
        recent = recent.options(undefer(run.payload_gzip))
    result = {}
    for row in recent.yield_per(20):
        data = _run_json(row)
        if include_counts:
            data["protected_items"] = _protected_items(row)
        result[row.target_id] = data
    return result


def _response(targets, plans, now, *, include_counts=False):
    ids = [target.id for target in targets]
    newest = db.session.query(func.max(AdminScanRun.id)).filter(AdminScanRun.target_id.in_(ids))
    latest = {row.target_id: row for row in AdminScanRun.query.filter(
        AdminScanRun.id.in_(newest.group_by(AdminScanRun.target_id)))}
    successful = _recent_successes(ids, include_counts)
    cost = current_app.config["REQUESTS_PER_SCAN"] * current_app.config["INVENTORY_CREDITS_PER_REQUEST"]
    rows = []
    for target in targets:
        plan = plans.get(target.id)
        active = plan and plan.active(now)
        next_at = None
        count = 0
        if active:
            for slot in plan.slots(now):
                next_at = next_at or slot
                if slot > now + timedelta(days=1):
                    break
                count += 1
        rows.append(dict(
            target_id=target.id, steamid=target.steamid, mode=plan.mode if active else "default",
            times=plan.times if active else [], interval_minutes=plan.interval_minutes if active else None,
            expires_at=beijing_iso(plan.expires_at) if active else None, next_scan_at=beijing_iso(next_at),
            estimated_extra_24h=count, estimated_credits_24h=count * cost,
            latest=_run_json(latest.get(target.id)), latest_success=successful.get(target.id),
        ))
    total = sum(row["estimated_extra_24h"] for row in rows)
    return jsonify(plans=rows, base_times=BASE_TIMES,
                   estimated_extra_24h=total, estimated_credits_24h=total * cost)


def _targets(ids):
    targets = {row.id: row for row in SteamTarget.query.filter(SteamTarget.id.in_(ids))}
    if len(targets) != len(ids):
        abort(404, description="监控仓库不存在")
    return [targets[i] for i in ids]


@admin_scans_bp.errorhandler(404)
def _not_found(error):
    return jsonify(error=error.description), 404


@admin_scans_bp.get("")
@super_admin_required
def list_plans(_user):
    raw = request.args.get("target_ids")
    if raw is None:
        plans = {row.target_id: row for row in AdminScanPlan.query.order_by(AdminScanPlan.target_id)}
        ids = list(plans)
    else:
        values = raw.split(",")
        if any(not re.fullmatch("[0-9]{1,19}", v) for v in values):
            abort(400, description="无效的仓库编号")
        ids = _ids([int(v) for v in values])
        plans = {row.target_id: row for row in AdminScanPlan.query.filter(AdminScanPlan.target_id.in_(ids))}
    return _response(_targets(ids), plans, utcnow(), include_counts=request.args.get("include_counts") == "1")


@admin_scans_bp.post("/estimate", defaults={"preview": True})
@admin_scans_bp.post("", defaults={"preview": False})
@super_admin_required
def save_plans(user, preview):
    require_csrf()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, description="请提交扫描计划")
    now = utcnow()
    ids = _ids(data.get("target_ids"))
    values = _settings(data, now)
    targets = _targets(ids)
    plans = {i: AdminScanPlan(target_id=i, owner_id=user.id, **values) for i in ids}
    if not preview:
        try:
            # One transaction invalidates old pending work and replaces all selected plans.
            AdminScanRun.query.filter(AdminScanRun.target_id.in_(ids), AdminScanRun.status == "queued",
                                      AdminScanRun.manual_by.is_(None)).update(
                {"status": "skipped", "finished_at": now, "error": "计划已修改"}, synchronize_session=False)
            settings = dict(values, owner_id=user.id, next_scan_at=next(plans[ids[0]].slots(now), None))
            stmt = insert(AdminScanPlan).values([dict(settings, target_id=i) for i in ids])
            db.session.execute(stmt.on_conflict_do_update(index_elements=["target_id"], set_=settings))
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return jsonify(error="仓库已变更，请重新选择"), 409
        targets = _targets(ids)
    return _response(targets, plans, now)


def run_now(user, target_id):
    """Shared by the private endpoint and the legacy /targets/<id>/scan handler."""
    if not can_inventory_diagnostics(user):
        return jsonify(error="需要超级管理员权限"), 403
    require_csrf()
    _ids([target_id])
    if db.session.get(SteamTarget, target_id) is None:
        return jsonify(error="监控仓库不存在"), 404
    try:
        enqueue_private_run(target_id, utcnow().replace(second=0, microsecond=0), manual_by=user.id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify(error="仓库已变更，请重新选择"), 409
    return jsonify(ok=True)


@admin_scans_bp.post("/<int:target_id>/run-now")
@super_admin_required
def run_now_api(user, target_id):
    return run_now(user, target_id)


@admin_scans_bp.get("/<int:target_id>/results")
@super_admin_required
def list_results(_user, target_id):
    limit = request.args.get("limit", "20")
    if not re.fullmatch("[0-9]{1,3}", limit) or not 1 <= int(limit) <= 100:
        abort(400, description="每次可查看 1 至 100 条记录")
    _targets(_ids([target_id]))
    runs = AdminScanRun.query.filter_by(target_id=target_id).order_by(AdminScanRun.id.desc()).limit(int(limit))
    return jsonify(results=[_run_json(run) for run in runs])


@admin_scans_bp.get("/<int:target_id>/results/<int:run_id>")
@super_admin_required
def get_result(_user, target_id, run_id):
    _ids([target_id, run_id])
    run = AdminScanRun.query.filter_by(id=run_id, target_id=target_id).first()
    if run is None:
        abort(404, description="加扫结果不存在或已过期")
    items = json.loads(gzip.decompress(run.payload_gzip)) if run.payload_gzip else []
    return jsonify(run=_run_json(run), items=items)
