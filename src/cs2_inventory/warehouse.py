"""仓库分组与列表偏好。标记只属于登录人，查看客户时也不会改写客户数据。"""
from __future__ import annotations

from flask import abort, jsonify, request
from sqlalchemy import case, func, or_

from .auth import (
    can_inventory_diagnostics,
    login_required,
    require_csrf,
    super_admin_required,
)
from .database import db
from .entitlements import entitlement_state, lock_user, state_allows_monitor_write
from .extra_scans import AdminScanRun
from .inventory_access import visible_scan_issues, visible_snapshots
from .inventory_views import target_additions
from .models import Snapshot, SteamTarget, Subscription
from .services import ensure_mutation_allowed
from .warehouse_totals import protected_summary


class WarehouseMark(db.Model):
    __tablename__ = "warehouse_marks"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    target_id = db.Column(db.Integer, db.ForeignKey("steam_targets.id", ondelete="CASCADE"), primary_key=True)
    kind = db.Column(db.String(12), primary_key=True)
    label = db.Column(db.String(32), primary_key=True, default="")
    __table_args__ = (db.Index("ix_warehouse_marks_scope", "user_id", "kind", "label", "target_id"),)


def ensure_warehouse_schema():
    WarehouseMark.__table__.create(bind=db.engine, checkfirst=True)


def _mine(user_id):
    return db.select(Subscription.target_id).where(Subscription.user_id == user_id)


def _marked(user_id, kind, label=None):
    stmt = db.select(WarehouseMark.target_id).filter_by(user_id=user_id, kind=kind)
    return SteamTarget.id.in_(stmt.where(WarehouseMark.label == label) if label is not None else stmt)


def order_recent_scan(query, user, clock, *, personal=False):
    """在分页前按当前访问者可见的最近扫描排序，不读取库存明细。"""
    scope = _mine(user.id) if personal else None
    if can_inventory_diagnostics(user):
        from .inventory_timeline import complete_extra_runs

        runs = complete_extra_runs()
        if scope is not None:
            runs = runs.filter(AdminScanRun.target_id.in_(scope))
        times = runs.with_entities(
            AdminScanRun.target_id, func.max(AdminScanRun.finished_at).label("stamp"),
        ).group_by(AdminScanRun.target_id).subquery()
        stamp = case((clock.is_(None), times.c.stamp), (times.c.stamp > clock, times.c.stamp), else_=clock)
    else:
        rows = visible_snapshots(Snapshot.query, user, scope).filter(Snapshot.coverage.in_(("ok", "complete")))
        times = rows.with_entities(
            Snapshot.target_id, func.max(Snapshot.scanned_at).label("stamp"),
        ).group_by(Snapshot.target_id).subquery()
        stamp = times.c.stamp
    return query.outerjoin(times, times.c.target_id == SteamTarget.id).order_by(stamp.desc().nulls_last())


def filter_warehouse(query, user, args, *, personal=False):
    """先按整个可见集合筛选和置顶，再交给现有服务排序、分页。"""
    tag = args.get("tag", "").strip()
    if tag:
        query = query.filter(_marked(user.id, "tag", tag))
    mode = args.get("warehouse_filter", "")
    if mode in {"pinned", "favorite"}:
        query = query.filter(_marked(user.id, mode))
    elif mode == "attention" and entitlement_state(user) != "grace":
        if can_inventory_diagnostics(user):
            query = query.filter(SteamTarget.scan_status.in_(("private", "partial", "failed")))
        else:
            scope = query.order_by(None).with_entities(SteamTarget.id).statement
            issues = visible_scan_issues(user, scope)
            query = query.filter(SteamTarget.id.in_(db.select(issues.c.target_id)))
    elif mode == "not_mine" and not personal:
        query = query.filter(SteamTarget.id.not_in(_mine(user.id)))
    elif mode and mode != "protected":
        abort(400, description="筛选条件无效")
    # 黄锁件数跟随搜索、标签和分类。旧链接的 protected 等同于单独打开「只看有黄锁」。
    only_locked = mode == "protected" or args.get("protected_only") == "1"
    summary = None
    if args.get("include_protected_summary") == "1" or only_locked:
        summary, locked = protected_summary(query, user)
        if only_locked:
            query = query.filter(SteamTarget.id.in_(locked))
    if personal:
        order = args.get("order", "newest")
        if order == "recent_scan" and entitlement_state(user) != "grace":
            return order_recent_scan(query, user, SteamTarget.last_success_at, personal=True), summary
        if order != "newest":
            abort(400, description="排序方式无效")
    if args.get("order", "newest") == "newest":
        query = query.order_by(_marked(user.id, "pinned").desc())
    return query, summary


def personal_warehouse_query(user, args):
    query = Subscription.query.filter_by(user_id=user.id).join(SteamTarget)
    search = args.get("q", "").strip()[:100]
    if search:
        query = query.filter(or_(
            SteamTarget.steamid.contains(search, autoescape=True),
            SteamTarget.persona_name.icontains(search, autoescape=True),
            Subscription.remark.icontains(search, autoescape=True),
        ))
    query, summary = filter_warehouse(query, user, args, personal=True)
    return query.order_by(Subscription.created_at.desc(), Subscription.id.desc()), summary


def with_marks(cards, user):
    if not cards:
        return cards
    marked = {card["id"]: {"tags": [], "pinned": False, "favorite": False} for card in cards}
    for mark in (WarehouseMark.query.filter_by(user_id=user.id)
                 .filter(WarehouseMark.target_id.in_(marked.keys())).order_by(WarehouseMark.label)):
        if mark.kind == "tag":
            marked[mark.target_id]["tags"].append(mark.label)
        elif mark.kind in {"pinned", "favorite"}:
            marked[mark.target_id][mark.kind] = True
    for card in cards:
        card["marks"] = marked[card["id"]]
    return cards


def _ids(payload):
    values = payload.get("target_ids") if isinstance(payload, dict) else None
    if (not isinstance(values, list) or not 1 <= len(values) <= 500 or
            any(type(i) is not int or not 1 <= i < 2**63 for i in values)):
        abort(400, description="请选择 1 至 500 个仓库")
    return set(values)


def _list_tags(user):
    if entitlement_state(user) == "expired":
        return jsonify(tags=[])
    query = WarehouseMark.query.filter_by(user_id=user.id, kind="tag")
    args = request.args
    if "user_id" in args or "subscriber_id" in args:
        if not can_inventory_diagnostics(user):
            return jsonify(error="无权选择客户"), 403
        value = args.get("user_id", args.get("subscriber_id"))
        if not value.isascii() or not value.isdigit() or len(value) > 18 or not int(value):
            abort(400, description="客户编号无效")
        query = query.filter(WarehouseMark.target_id.in_(_mine(int(value))))
    elif not can_inventory_diagnostics(user) or args.get("scope") == "mine":
        query = query.filter(WarehouseMark.target_id.in_(_mine(user.id)))
    labels = query.with_entities(WarehouseMark.label).distinct().order_by(WarehouseMark.label)
    return jsonify(tags=[label for (label,) in labels])


def _set_marks(user):
    require_csrf()
    data = request.get_json(silent=True)
    ids = _ids(data)
    kind, enabled = data.get("kind"), data.get("enabled")
    if kind not in ("favorite", "pinned", "tag") or type(enabled) is not bool:
        abort(400, description="请选择有效的仓库操作")
    label = data.get("label") if kind == "tag" else ""
    if kind == "tag" and (not isinstance(label, str) or not 1 <= len(label.strip()) <= 32
                         or not label.isprintable()):
        abort(400, description="标签须为 1 至 32 个可见字符")
    label = label.strip()
    lock_user(user.id)
    blocked = ensure_mutation_allowed(user)
    if blocked:
        return blocked
    if not state_allows_monitor_write(user):
        return jsonify(error="当前账号只读"), 403
    visible = SteamTarget.query.filter(SteamTarget.id.in_(ids))
    if not can_inventory_diagnostics(user):
        visible = visible.filter(SteamTarget.id.in_(_mine(user.id)))
    if visible.count() != len(ids):
        return jsonify(error="仓库不存在或不可访问"), 404
    marks = WarehouseMark.query.filter_by(user_id=user.id, kind=kind, label=label).filter(
        WarehouseMark.target_id.in_(ids))
    if enabled:
        existing = {mark.target_id for mark in marks}
        db.session.add_all(WarehouseMark(user_id=user.id, target_id=i, kind=kind, label=label)
                           for i in ids - existing)
    else:
        marks.delete(synchronize_session=False)
    db.session.commit()
    return jsonify(ok=True, count=len(ids))


def _subscribe_existing(user):
    """加入现有目标，无需重复建档或触发扫描。"""
    require_csrf()
    ids = _ids(request.get_json(silent=True))
    lock_user(user.id)
    blocked = ensure_mutation_allowed(user)
    if blocked:
        return blocked
    if SteamTarget.query.filter(SteamTarget.id.in_(ids)).count() != len(ids):
        return jsonify(error="所选仓库已发生变化，请刷新后重试"), 404
    existing = {i for (i,) in db.session.execute(_mine(user.id).where(Subscription.target_id.in_(ids)))}
    additions = ids - existing
    db.session.add_all(Subscription(user_id=user.id, target_id=i) for i in additions)
    db.session.commit()
    return jsonify(ok=True, added=len(additions))


def _personal_growth(user, target_id):
    if entitlement_state(user) == "expired" or not Subscription.query.filter_by(
            user_id=user.id, target_id=target_id).first():
        return jsonify(error="仓库不存在"), 404
    days = request.args.get("days", "1")
    if days not in {"1", "7"}:
        abort(400, description="请选择 1 天或 7 天")
    response = jsonify(target_additions(target_id, user, int(days)))
    response.headers["Cache-Control"] = "private, no-store"
    response.vary.add("Cookie")
    return response


def register_warehouse(app):
    app.add_url_rule("/api/warehouse/tags", view_func=login_required(_list_tags))
    app.add_url_rule("/api/warehouse/marks", view_func=login_required(_set_marks), methods=["PATCH"])
    app.add_url_rule("/api/warehouse/subscriptions", view_func=super_admin_required(_subscribe_existing),
                     methods=["POST"])
    app.add_url_rule("/api/monitors/<int:target_id>/protected-additions",
                     view_func=login_required(_personal_growth))
