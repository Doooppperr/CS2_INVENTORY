"""先确定可见目标及截止时间，后续所有排行、明细、搜索均用同一集合。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from ..auth import can_inventory_diagnostics
from ..database import db
from ..entitlements import entitlement_state
from ..models import BEIJING_TIMEZONE, SteamTarget, Subscription, User, utcnow
from .archive import utc_time


def number(args, key, default=None, limit=2**63-1):
    value = args.get(key, default)
    try:
        n = int(value)
    except (ValueError, TypeError):
        raise ValueError(f"{key} 参数无效") from None
    if not 1 <= n <= limit:
        raise ValueError(f"{key} 超出范围")
    return n


@dataclass
class Selection:
    scope: str
    user_id: int | None
    private: bool
    cutoff: datetime | None
    dates: list[str]
    targets: dict
    aliases: dict
    viewer_id: int


def select_targets(user, args):
    from ..admin_targets import target_names

    privileged = can_inventory_diagnostics(user)
    state = entitlement_state(user)
    if state == "expired":
        raise PermissionError("账号已过期")
    scope = args.get("scope", "all" if privileged else "mine")
    if scope not in {"mine", "all"}:
        raise ValueError("未知监控范围")
    if not privileged and ("user_id" in args or scope != "mine"):
        raise PermissionError("仅超级管理员可查看其他监控范围")
    user_id = number(args, "user_id") if "user_id" in args else None
    if user_id and db.session.get(User, user_id) is None:
        raise LookupError("该用户不存在")
    owner = user_id or (user.id if scope == "mine" else None)
    cutoff = utc_time(user.activation_expires_at) if state == "grace" else None
    days = number(args, "days", 8, 90)
    today = utcnow().astimezone(BEIJING_TIMEZONE).date()
    try:
        end = date.fromisoformat(args.get("date") or today.isoformat())
        if end > today:
            raise ValueError
        dates = [(end - timedelta(days=n)).isoformat() for n in range(days)]
    except (ValueError, OverflowError):
        raise ValueError("结束日期无效") from None

    if owner:
        query = SteamTarget.query.filter(SteamTarget.subscriptions.any(Subscription.user_id == owner))
    else:
        active = [u.id for u in User.query.filter_by(is_active=True) if entitlement_state(u) != "expired"]
        query = SteamTarget.query.filter(SteamTarget.subscriptions.any(Subscription.user_id.in_(active)))
    tag = args.get("tag", "").strip()
    if tag:
        from ..warehouse import WarehouseMark
        marked = db.select(WarehouseMark.target_id).filter_by(user_id=user.id, kind="tag", label=tag)
        query = query.filter(SteamTarget.id.in_(marked))
    targets = query.order_by(SteamTarget.id).all()
    names = target_names(targets, user, owner)
    records = {t.id: {"target_id": t.id, "steamid": t.steamid, "label": names[t.id]["label"]}
               for t in targets}
    aliases = {t.id: [t.persona_name] for t in targets}
    if owner is None:
        for tid in aliases:
            aliases[tid].extend(row["remark"] for row in names[tid]["remarks"])
    return Selection(scope, user_id, privileged, cutoff, dates, records, aliases, user.id)
