"""定时扫描与管理员加扫共用一份库存基线，QQ 请求只由投递线程发出。"""
from __future__ import annotations

import gzip
import json
from collections import Counter
from datetime import timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import and_, func, or_
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import aliased

from .api_inventory import SOURCE_POLICY
from .database import db
from .extra_scans import AdminScanRun
from .inventory_timeline import _extra_snapshot, complete_extra_runs
from .models import BEIJING_TIMEZONE, Snapshot, SteamTarget, utcnow
from .observation import (
    evidence_observation,
    new_protected_units,
    reliable_id,
    row_evidence,
    snapshot_quality,
)
from .qq_models import QQBaseline, QQBot, QQDelivery, QQGroup, QQSubscription
from .scheduling import as_utc

_RETRY_SECONDS = (10, 60, 300)


def _binding(bot, group, subscription=None):
    # 回调和群改名不影响排队消息。换机器人、换群、重订或改变通知范围时旧消息作废。
    values = [bot.app_id, bot.secret_ciphertext, group.openid]
    if subscription is not None:
        values.extend([as_utc(subscription.created_at).isoformat(), group.notify_added,
                       group.notify_removed, group.notify_protected])
    return sha256(json.dumps(values).encode()).hexdigest()[:24]


def enqueue_test(group) -> QQDelivery:
    bot = db.session.get(QQBot, 1)
    delivery = QQDelivery(
        group_id=group.id, kind="test", event_key=f"test:{uuid4().hex}:{_binding(bot, group)}",
        content="CS2 库存通知测试\n本群可以接收库存变动通知。",
    )
    db.session.add(delivery)
    return delivery


def _complete(snapshot):
    if not snapshot or snapshot.coverage not in ("complete", "ok"):
        return False
    quality = snapshot_quality(snapshot)
    if (quality.get("source_policy") != SOURCE_POLICY or not quality.get("comparable")
            or quality.get("final") is False):
        return False
    total = 0
    for item in snapshot.items:
        if (not reliable_id(item.asset_key) or item.amount <= 0
                or evidence_observation(row_evidence(item)) != "live"):
            return False
        total += item.amount
    return total == snapshot.total_items


def _assets(snapshot):
    return {item.asset_key: (item.name, item.amount) for item in snapshot.items}


def _previous(target_id, at, saved):
    """首次订阅、暂停后恢复时，补用最近一轮完整结果。只加载入选的快照。"""
    regular = Snapshot.query.filter(
        Snapshot.target_id == target_id, Snapshot.scheduled_slot.is_not(None),
        Snapshot.coverage.in_(("complete", "ok")), Snapshot.scanned_at < at,
    )
    extras = complete_extra_runs().filter(AdminScanRun.target_id == target_id, AdminScanRun.finished_at < at)
    if saved:
        regular = regular.filter(Snapshot.scanned_at > saved.scanned_at)
        extras = extras.filter(AdminScanRun.finished_at > saved.scanned_at)
    scheduled = regular.with_entities(Snapshot.scanned_at, Snapshot.id).order_by(
        Snapshot.scanned_at.desc(), Snapshot.id.desc()).first()
    extra = extras.with_entities(AdminScanRun.finished_at, AdminScanRun.id).order_by(
        AdminScanRun.finished_at.desc(), AdminScanRun.id.desc()).first()
    candidates = [(row[0], flag, row[1]) for flag, row in ((True, scheduled), (False, extra)) if row]
    for stamp, is_regular, key in sorted(candidates, reverse=True):
        row = db.session.get(Snapshot, key) if is_regular else _extra_snapshot(db.session.get(AdminScanRun, key))
        if _complete(row):
            return stamp, _assets(row)
    if saved:
        return saved.scanned_at, json.loads(gzip.decompress(saved.payload_gzip))
    return None, {}


def _changes(snapshot, before, previous_at):
    added, removed, protected = Counter(), Counter(), Counter()
    for item in snapshot.items:
        prior = before.pop(item.asset_key, None)
        amount = prior[1] if prior else None
        delta = item.amount - (amount or 0)
        if delta > 0 and not item.is_trade_protected:
            added[item.name] += delta
        elif delta > 0 and "protected" in row_evidence(item).get("api_contexts", ()):
            units = new_protected_units(item.asset_key, item.amount, item.first_seen_at, amount, previous_at)
            if units:
                protected[item.name] += units
        elif delta < 0:
            removed[item.name] -= delta
    for name, amount in before.values():
        removed[name] += amount
    return added, removed, protected


def _short(name, limit):
    name = " ".join(name.split())
    return name if len(name) <= limit else name[:limit - 1] + "…"


def _message(group, target, at, changes):
    added, removed, protected = changes
    lines = []
    for enabled, label, counts in (
        (group.notify_added, "新增", added),
        (group.notify_protected, "新增黄锁", protected),
        (group.notify_removed, "移除", removed),
    ):
        if enabled and counts:
            top = sorted(counts.items(), key=lambda pair: (-pair[1], pair[0]))[:3]
            names = "、".join(f"{_short(name, 32)} ×{count}" for name, count in top)
            more = f" 等 {len(counts)} 种" if len(counts) > len(top) else ""
            lines.append(f"{label} {counts.total()} 件　{names}{more}")
    if not lines:
        return None
    account = f"{_short(target.persona_name, 32)} ({target.steamid})" if target.persona_name else target.steamid
    stamp = as_utc(at).astimezone(BEIJING_TIMEZONE)
    return "\n".join([f"库存变动 · {stamp:%m-%d %H:%M}", account, *lines])


def _observe(source, at):
    target_id = source.target_id
    groups = db.session.query(QQGroup, QQSubscription).join(QQSubscription).filter(
        QQSubscription.target_id == target_id, QQSubscription.created_at <= at,
        QQGroup.enabled.is_(True), QQGroup.can_send.is_not(False),
        or_(QQGroup.notify_added, QQGroup.notify_removed, QQGroup.notify_protected),
    ).all()
    if not groups:
        return
    bot = db.session.get(QQBot, 1)
    if not bot or not bot.app_id or not bot.get_secret():
        return
    saved = db.session.get(QQBaseline, target_id)
    if saved and as_utc(saved.scanned_at) >= as_utc(at):
        return
    snapshot = source if isinstance(source, Snapshot) else _extra_snapshot(source)
    if not _complete(snapshot):
        return
    previous_at, before = _previous(target_id, at, saved)
    payload = gzip.compress(json.dumps(_assets(snapshot), ensure_ascii=False, separators=(",", ":")).encode())
    # 同一目标的回调可能并发或乱序。基线前移和入队在同一笔事务中完成。
    advance = insert(QQBaseline).values(target_id=target_id, scanned_at=at, payload_gzip=payload)
    advanced = db.session.execute(advance.on_conflict_do_update(
        index_elements=[QQBaseline.target_id], where=QQBaseline.scanned_at < at,
        set_={"scanned_at": at, "payload_gzip": payload},
    )).rowcount
    if advanced and previous_at is not None:
        changes = _changes(snapshot, before, previous_at)
        target = db.session.get(SteamTarget, target_id)
        for group, subscription in groups:
            content = _message(group, target, at, changes)
            if content:
                key = f"change:{group.id}:{target_id}:{as_utc(at).isoformat()}:{_binding(bot, group, subscription)}"
                db.session.execute(insert(QQDelivery).values(
                    group_id=group.id, target_id=target_id, kind="change", event_key=key, content=content,
                ).on_conflict_do_nothing(index_elements=[QQDelivery.event_key]))
    db.session.commit()


def observe_snapshot(snapshot):
    if snapshot and snapshot.scheduled_slot and snapshot.coverage in ("complete", "ok"):
        _observe(snapshot, snapshot.scanned_at)


def observe_extra(run):
    if (run and run.status == "success" and run.coverage == "complete" and run.finished_at
            and run.total_items is not None and run.item_types is not None):
        _observe(run, run.finished_at)


def _cancel_reason(delivery, bot, group):
    if not bot or not bot.app_id or not group or (delivery.kind != "test" and not group.enabled):
        return "机器人未配置或群通知已停用"
    if group.can_send is False:
        return "本群已关闭机器人主动消息"
    subscription = None
    if delivery.kind != "test":
        if delivery.target_id is not None:
            subscription = db.session.get(QQSubscription, (group.id, delivery.target_id))
        if not subscription:
            return "本群已取消订阅该账号"
    if not delivery.event_key.endswith(":" + _binding(bot, group, subscription)):
        return "机器人或群通知设置已变更"
    return None


def _claim(now):
    # 同群同账号的变动按顺序投递，重试不阻塞其他账号。
    other = aliased(QQDelivery)
    busy = db.session.query(other.id).filter(
        other.group_id == QQDelivery.group_id,
        or_(other.status == "sending",
            and_(other.status == "pending", other.id < QQDelivery.id, other.target_id == QQDelivery.target_id),
            and_(other.attempts > 0, other.updated_at > now - timedelta(seconds=1))),
    ).exists()
    # 认领中的消息预占名额。单群每分钟 20 条、每日 1000 条，未认证机器人跨群每分钟 30 条。
    minute = now - timedelta(minutes=1)
    midnight = as_utc(now).astimezone(BEIJING_TIMEZONE).replace(hour=0, minute=0, second=0, microsecond=0)
    recent = db.select(other.group_id).where(or_(other.status == "sending", other.sent_at > minute))
    today = db.select(other.group_id).where(other.sent_at >= as_utc(midnight))
    global_limit = recent.limit(1).offset(29).exists()
    minute_limit = recent.group_by(other.group_id).having(func.count() >= 20)
    day_limit = today.group_by(other.group_id).having(func.count() >= 1000)
    due = QQDelivery.query.filter(
        QQDelivery.status == "pending", QQDelivery.next_attempt_at <= now, ~busy, ~global_limit,
        QQDelivery.group_id.not_in(minute_limit), QQDelivery.group_id.not_in(day_limit),
    )
    key = due.with_entities(QQDelivery.id).order_by(QQDelivery.next_attempt_at, QQDelivery.id).first()
    if not key:
        return None
    claimed = due.filter(QQDelivery.id == key.id).update(
        {"status": "sending", "updated_at": now}, synchronize_session=False)
    db.session.commit()
    return key.id if claimed else None


def dispatch_once() -> bool:
    """先认领再发请求。发送中断时无法确认 QQ 是否已收件，不自动重发。"""
    from .qq_transport import QQError, send_group_message

    now = utcnow()
    stale = QQDelivery.query.filter(QQDelivery.status == "sending", QQDelivery.updated_at < now - timedelta(minutes=5))
    interrupted = stale.with_entities(QQDelivery.id).first()
    if interrupted:
        stale.filter(QQDelivery.id == interrupted.id).update(
            {"status": "failed", "error": "投递中断，无法确认是否送达"}, synchronize_session=False)
        db.session.commit()
        return True
    key = _claim(now)
    if key is None:
        return False
    delivery = db.session.get(QQDelivery, key)
    if not delivery or delivery.status != "sending":
        return True
    bot = db.session.get(QQBot, 1)
    group = db.session.get(QQGroup, delivery.group_id)
    reason = _cancel_reason(delivery, bot, group)
    if reason:
        delivery.status, delivery.error = "cancelled", reason
        db.session.commit()
        return True
    secret = bot.get_secret()
    if not secret:
        delivery.status, delivery.error = "failed", "无法读取机器人密钥，请重新配置"
        db.session.commit()
        return True
    group_id, openid = group.id, group.openid
    attempts = delivery.attempts + 1
    values = {"attempts": attempts, "error": None}
    try:
        send_group_message(bot.app_id, secret, openid, delivery.content)
        values.update(status="sent", sent_at=utcnow())
    except QQError as exc:
        values.update(status="failed", error=str(exc))
        if exc.retryable and attempts <= len(_RETRY_SECONDS):
            delay = timedelta(seconds=_RETRY_SECONDS[attempts - 1])
            values.update(status="pending", next_attempt_at=utcnow() + delay)
    except Exception:
        values.update(status="failed", error="QQ 消息发送异常，无法确认是否送达")
    if values["status"] == "sent":
        # 权限事件可能在网络请求期间到达，不能覆盖管理员刚刚关闭的权限。
        QQGroup.query.filter_by(id=group_id, openid=openid, can_send=None).update(
            {"can_send": True}, synchronize_session=False)
    QQDelivery.query.filter_by(id=key, status="sending").update(values, synchronize_session=False)
    db.session.commit()
    return True
