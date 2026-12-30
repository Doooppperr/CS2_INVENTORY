"""超级管理员的 QQ 群库存通知设置及已验签的群事件。"""
from __future__ import annotations

import hmac
import re
import secrets
from collections import defaultdict
from datetime import timedelta

from flask import Blueprint, abort, current_app, jsonify, request
from sqlalchemy import update
from werkzeug.exceptions import HTTPException

from . import qq_delivery, qq_transport
from .auth import require_csrf, super_admin_required
from .database import db
from .entitlements import aware_utc
from .models import SteamTarget, beijing_iso, utcnow
from .qq_models import QQBot, QQDelivery, QQGroup, QQSubscription

qq_admin_bp = Blueprint("qq_admin", __name__, url_prefix="/api/admin/qq")
GROUP_SWITCHES = ("enabled", "notify_added", "notify_removed", "notify_protected")


@qq_admin_bp.before_request
@super_admin_required
def _authorize(_user):
    if request.method in {"POST", "PUT", "DELETE"}:
        require_csrf()


@qq_admin_bp.errorhandler(400)
@qq_admin_bp.errorhandler(HTTPException)
def _error(error):
    db.session.rollback()
    return jsonify(error=error.description), error.code


def _body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400, description="请提交有效的设置")
    return data


def _locked_bot():
    # 与平台账号写入一样，先取得 SQLite 写锁，再读取并消费一次性绑定状态。
    db.session.execute(update(QQBot).where(QQBot.id == 1).values(updated_at=QQBot.updated_at))
    return db.session.get(QQBot, 1, populate_existing=True)


def _clear_binding(bot):
    bot.bind_digest = bot.bind_expires_at = None
    bot.pending_openid = bot.pending_name = None


def _binding_active(bot):
    return bool(bot and bot.bind_expires_at and aware_utc(bot.bind_expires_at) > utcnow())


def _digest(code):
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode()
    return hmac.digest(key, f"qq-binding:{code}".encode(), "sha256").hex()


def _binding_id(bot):
    # “验证码摘要:本次绑定标识”。认领后只保留冒号和标识，不能再用原码认领。
    binding_id = (bot.bind_digest or "").partition(":")[2]
    # 兼容更新前已发码或待确认的绑定。
    return binding_id or _digest(f"legacy:{bot.app_id}:{aware_utc(bot.bind_expires_at)}")


@qq_admin_bp.get("")
def settings():
    bot = db.session.get(QQBot, 1)
    active = _binding_active(bot)
    binding = dict(binding_id=_binding_id(bot) if active else None,
                   pending_name=bot.pending_name if active else None,
                   expires_at=beijing_iso(bot.bind_expires_at) if active else None)
    subscriptions = defaultdict(list)
    for row in QQSubscription.query.order_by(QQSubscription.target_id):
        subscriptions[row.group_id].append(row.target_id)
    groups = []
    for g in QQGroup.query.order_by(QQGroup.id):
        if active and g.openid == bot.pending_openid:
            binding.update(already_bound=True, pending_name=None)
        groups.append(dict(id=g.id, name=g.name, enabled=g.enabled, can_send=g.can_send,
                           notify_added=g.notify_added, notify_removed=g.notify_removed,
                           notify_protected=g.notify_protected, target_ids=subscriptions[g.id]))
    targets = db.session.query(SteamTarget.id, SteamTarget.persona_name, SteamTarget.steamid)
    return jsonify(
        bot=dict(app_id=bot.app_id if bot else "", configured=bool(bot and bot.get_secret()),
                 callback_url=f"https://{request.host}{request.script_root}/api/qq/webhook",
                 callback_at=beijing_iso(bot.callback_at) if bot else None),
        binding=binding,
        groups=groups,
        targets=[dict(id=t.id, name=(t.persona_name or "").strip() or t.steamid, steamid=t.steamid)
                 for t in targets.order_by(SteamTarget.id.desc())],
    )


@qq_admin_bp.post("/bot")
def save_bot():
    data = _body()
    app_id, secret = data.get("app_id"), data.get("secret", "")
    if not isinstance(app_id, str) or not re.fullmatch(r"\S{1,64}", app_id.strip()):
        abort(400, description="请填写机器人 AppID")
    app_id = app_id.strip()
    if not isinstance(secret, str):
        abort(400, description="请填写机器人密钥")
    secret = secret.strip()
    current = db.session.get(QQBot, 1)
    if not secret and current and current.app_id == app_id:
        secret = current.get_secret()
    if not secret:
        abort(400, description="请填写机器人密钥")
    try:
        qq_transport.check_credentials(app_id, secret)
    except qq_transport.QQError as exc:
        abort(503 if exc.retryable else 400, description=str(exc))

    # 凭据校验期间不占用写锁。保存时再检查群绑定，避免与确认绑定交错。
    bot = _locked_bot()
    if not bot:
        bot = QQBot(id=1, app_id=app_id)
        db.session.add(bot)
    elif bot.app_id != app_id:
        if QQGroup.query.first():
            abort(409, description="请先解绑所有 QQ 群，再更换机器人 AppID")
        _clear_binding(bot)
        bot.callback_at = None
        bot.app_id = app_id
    # 原凭据重新验证时保持密文不变，已排队的通知仍属于同一个机器人。
    if bot.get_secret() != secret:
        bot.set_secret(secret)
    db.session.commit()
    return jsonify(ok=True)


@qq_admin_bp.post("/binding")
def start_binding():
    bot = _locked_bot()
    if not bot or not bot.get_secret():
        abort(400, description="请先配置 QQ 机器人")
    _clear_binding(bot)
    code = f"{secrets.randbelow(1_000_000):06d}"
    binding_id = secrets.token_hex(16)
    bot.bind_digest = f"{_digest(code)}:{binding_id}"
    expires = bot.bind_expires_at = utcnow() + timedelta(minutes=5)
    db.session.commit()
    return jsonify(code=code, binding_id=binding_id, expires_at=beijing_iso(expires))


def _group_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 128 or not name.strip().isprintable():
        abort(400, description="请填写 1 至 128 个字符的群名称")
    return name.strip()


@qq_admin_bp.post("/groups")
def confirm_binding():
    data = _body()
    name = _group_name(data.get("name"))
    bot = _locked_bot()
    if not _binding_active(bot) or not bot.pending_openid or data.get("binding_id") != _binding_id(bot):
        abort(409, description="本次绑定已失效")
    openid = bot.pending_openid
    _clear_binding(bot)
    if QQGroup.query.filter_by(openid=openid).first():
        db.session.commit()
        abort(409, description="该 QQ 群已绑定")
    group = QQGroup(openid=openid, name=name)
    db.session.add(group)
    db.session.commit()
    return jsonify(id=group.id)


def _group(group_id):
    group = db.session.get(QQGroup, group_id) if group_id < 2**63 else None
    if not group:
        abort(404, description="QQ 群不存在")
    return group


def _cancel_pending(group, *, removed=None, include_test=False):
    query = QQDelivery.query.filter_by(group_id=group.id, status="pending")
    if not include_test:
        query = query.filter_by(kind="change")
    if removed is not None:
        query = query.filter(QQDelivery.target_id.in_(removed))
    query.update({"status": "cancelled"}, synchronize_session=False)


def _set_targets(group, values):
    if not isinstance(values, list) or any(
        not isinstance(item, dict) or type(item.get("id")) is not int or not 0 < item["id"] < 2**63
        or not isinstance(item.get("steamid"), str) for item in values
    ):
        abort(400, description="请选择有效的监控仓库")
    # SQLite 可能把已删除仓库的编号分配给其他账号。在写锁内核对勾选时的 SteamID。
    selected = {(item["id"], item["steamid"]) for item in values}
    ids = {i for i, _ in selected}
    targets = db.session.query(SteamTarget.id, SteamTarget.steamid).filter(SteamTarget.id.in_(ids))
    if ids and set(targets) != selected:
        abort(409, description="所选仓库已删除或变更，请重新选择")
    query = QQSubscription.query.filter_by(group_id=group.id)
    current = {row.target_id for row in query}
    removed = current - ids
    if removed:
        query.filter(QQSubscription.target_id.in_(removed)).delete(synchronize_session=False)
        _cancel_pending(group, removed=removed)
    db.session.add_all(QQSubscription(group_id=group.id, target_id=i) for i in ids - current)


@qq_admin_bp.put("/groups/<int:group_id>")
def edit_group(group_id):
    data = _body()
    if "target_ids" in data:
        abort(400, description="请刷新页面后重新选择通知仓库")
    if data.keys() - {"name", "targets", *GROUP_SWITCHES}:
        abort(400, description="群通知设置无效")
    if any(key in data and type(data[key]) is not bool for key in GROUP_SWITCHES):
        abort(400, description="通知开关设置无效")
    name = _group_name(data["name"]) if "name" in data else None
    _locked_bot()
    group = _group(group_id)
    if "targets" in data:
        _set_targets(group, data["targets"])
    if name is not None:
        group.name = name
    for key in GROUP_SWITCHES:
        if key in data:
            setattr(group, key, data[key])
    if data.get("enabled") is False:
        _cancel_pending(group)
    db.session.commit()
    return jsonify(ok=True)


def _unbind(bot, openid):
    if bot and bot.pending_openid == openid:
        _clear_binding(bot)
    QQGroup.query.filter_by(openid=openid).delete()


@qq_admin_bp.delete("/groups/<int:group_id>")
def unbind_group(group_id):
    bot = _locked_bot()
    _unbind(bot, _group(group_id).openid)
    db.session.commit()
    return jsonify(ok=True)


@qq_admin_bp.post("/groups/<int:group_id>/test")
def test_group(group_id):
    bot = _locked_bot()
    group = _group(group_id)
    if not bot or not bot.get_secret():
        abort(400, description="请先配置 QQ 机器人")
    if group.can_send is False:
        abort(409, description="请在 QQ 群内开启机器人主动消息")
    delivery = qq_delivery.enqueue_test(group)
    db.session.commit()
    return jsonify(id=delivery.id)


@qq_admin_bp.get("/deliveries")
def deliveries():
    query = db.session.query(QQDelivery, QQGroup.name).join(QQGroup, QQGroup.id == QQDelivery.group_id)
    if "group_id" in request.args:
        group_id = request.args.get("group_id", type=int)
        if not group_id or not 0 < group_id < 2**63:
            abort(400, description="群编号无效")
        query = query.filter(QQDelivery.group_id == group_id)
    size = current_app.config["PAGE_SIZE"]
    total = query.count()
    page = max(1, min(request.args.get("page", 1, type=int), (total + size - 1) // size))
    rows = query.order_by(QQDelivery.id.desc()).offset((page - 1) * size).limit(size)
    return jsonify(items=[
        dict(id=row.id, group_id=row.group_id, group_name=name, kind=row.kind,
             status=row.status, content=row.content, error=row.error,
             created_at=beijing_iso(row.created_at), sent_at=beijing_iso(row.sent_at))
        for row, name in rows
    ], total=total, page=page, page_size=size)


def _claim_binding(bot, openid, data):
    content = data.get("content")
    digest = (bot.bind_digest or "").partition(":")[0]
    if not digest or not _binding_active(bot) or not isinstance(content, str):
        return
    match = re.fullmatch(r"/?绑定\s+([0-9]{6})", content.strip())
    if not match or not hmac.compare_digest(digest, _digest(match[1])):
        return
    # 群 @ 消息通常只提供群 OpenID。群名由超管确认，不使用发送人的昵称。
    bot.bind_digest = f":{_binding_id(bot)}"
    bot.pending_openid = openid
    name = data.get("group_name")
    bot.pending_name = (name.strip()[:128] if isinstance(name, str) else "") or "新 QQ 群"


def handle_qq_event(event_type: str, data: dict) -> None:
    bot = _locked_bot()
    if not bot:
        db.session.rollback()
        return
    now = utcnow()
    bot.callback_at = now
    openid = data.get("group_openid")
    if isinstance(openid, str) and 0 < len(openid) <= 128 and openid.strip():
        if event_type == "GROUP_AT_MESSAGE_CREATE":
            _claim_binding(bot, openid, data)
        elif event_type == "GROUP_DEL_ROBOT":
            _unbind(bot, openid)
        elif event_type == "GROUP_BOT_PROACTIVE_MSG_CHANGE":
            allowed = data.get("allow_proactive_msg")
            group = QQGroup.query.filter_by(openid=openid).first()
            if group and isinstance(allowed, bool):
                group.can_send = allowed
                # 即使时钟读数相同，重复授权也要推进时间，避免旧请求覆盖本次授权。
                group.updated_at = max(now, aware_utc(group.updated_at) + timedelta(microseconds=1))
                if not allowed:
                    _cancel_pending(group, include_test=True)
    db.session.commit()
